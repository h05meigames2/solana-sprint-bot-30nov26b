"""Solana sprint bot: disciplined early-momentum paper trading on pump.fun.

Strategy (original, written for the agent-fun/replay/v2 harness):

* Watch every new bonding curve from its CreateEvent. A coin becomes a
  candidate only once its tape shows genuine early momentum: price up at
  least 8% from its creation price, net SOL inflow of at least 0.5 SOL,
  at least 3 buy trades from at least 3 distinct wallets, price still
  near its high since creation, and real SOL reserves of at least 1 SOL
  (so the 1%-of-reserve size cap allows a meaningful buy). A buy is
  skipped when the curve's reserves are stale — older than the newest
  trade on the tape — so entry price and size are never computed from
  outdated reserves. Coins that already ran more than 60% are never chased.
* One entry per coin, fixed fractional sizing: at most 0.15 SOL
  (1.5% of the 10 SOL starting capital), never less than the 0.01 SOL
  minimum round trip, and never more than the harness size cap.
* Exits are mechanical: take profit at +60% on cost, stop loss at -30%,
  a trailing stop of 20% once a position is up 25%, an exit on a single
  large sell (>= 2 SOL dumped in one trade), and a time exit after
  ~36 minutes held unless the position is up 50% or more.
* Drawdown guard: portfolio equity (cash + marked positions) is tracked
  against its peak. New entries halt past a 15% drawdown; past 30% every
  open position is flattened and entries stay halted until equity
  recovers to within 15% of the peak. The harness disqualifies past 50%.
* Guardrail pacing: the run needs round trips on at least 20 distinct
  coins, so if entries lag the slot clock the momentum bar is relaxed in
  two deterministic steps (never by chasing, only by lowering the
  confirmation thresholds on already-liquid curves).

Deterministic by construction: no clock, no environment reads, no
unseeded randomness; iteration only over insertion-ordered dicts and the
batch event stream. Stdlib only, no network.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- sizing -----------------------------------------------------------------
STAKE_MAX_LAMPORTS = 150_000_000          # 0.15 SOL: 1.5% of starting capital
STAKE_MIN_LAMPORTS = 10_000_000           # 0.01 SOL: minimum qualifying round trip
MIN_REAL_QUOTE_LAMPORTS = 1_000_000_000   # 1 SOL of real reserves at entry

# --- entry filters -----------------------------------------------------------
MIN_PRICE_UP = 0.08        # price vs creation price
MAX_PRICE_UP = 0.60        # never chase a coin that already ran this far
MIN_NET_SOL = 500_000_000  # 0.5 SOL net inflow (buys minus sells) since creation
MIN_BUY_TRADES = 3
MIN_BUYERS = 3
NEAR_HIGH = 0.90           # price must sit within 10% of its high since creation
MAX_AGE_SLOTS = 6000       # early momentum only (~40 min of slots)

# --- exits -------------------------------------------------------------------
TAKE_PROFIT = 1.60         # sell whole position at +60% on cost
STOP_LOSS = 0.70           # sell whole position at -30% on cost
TRAIL_ARM = 1.25           # trailing stop arms once value reaches +25%
TRAIL_DROP = 0.80          # ... then sell if value falls 20% from its peak
BIG_SELL_LAMPORTS = 2_000_000_000  # one recorded sell this big dumps the position
MAX_HOLD_SLOTS = 5400     # ~36 min; waived while the position is up >= 50%
HOLD_IF_UP = 1.50

# --- drawdown guard ----------------------------------------------------------
HALT_DRAWDOWN = 0.15       # stop opening new positions past this drawdown
FLATTEN_DRAWDOWN = 0.30    # flatten everything past this (harness limit is 50%)

# --- guardrail pacing (relax the entry bar if coins lag the slot clock) ------
PACE_SLOTS_1 = 12000       # first relaxation step
PACE_SLOTS_2 = 30000       # second relaxation step
PACE_COINS_1 = 10
PACE_COINS_2 = 20

BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 1000


def _price(curve):
    """SOL per token from virtual reserves, as a float; 0 when unusable."""
    if curve is None:
        return 0.0
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    if vt <= 0 or vq <= 0:
        return 0.0
    return vq / vt


def _value_lamports(state, mint, holding):
    """Marked value of a holding in lamports (falls back to cost)."""
    price = _price(state.curves.get(mint))
    if price <= 0.0:
        return holding.cost_lamports
    return int(holding.token_amount * price)


class Tape:
    """Per-coin tape kept since its CreateEvent (insertion-ordered dict)."""

    __slots__ = (
        "base_price",
        "created_slot",
        "high_price",
        "buy_sol",
        "sell_sol",
        "buy_trades",
        "trades",
        "buyers",
        "big_sell",
        "last_trade_slot",
    )

    def __init__(self, base_price, created_slot):
        self.base_price = base_price
        self.created_slot = created_slot
        self.high_price = base_price
        self.buy_sol = 0
        self.sell_sol = 0
        self.buy_trades = 0
        self.trades = 0
        self.buyers = set()
        self.big_sell = False
        self.last_trade_slot = created_slot


class Position:
    """Bookkeeping for one open position, keyed off the harness account."""

    __slots__ = ("entry_slot", "peak_value")

    def __init__(self, entry_slot, value):
        self.entry_slot = entry_slot
        self.peak_value = value


# --- run state (module level; one run per process) ---------------------------
tapes = {}        # mint -> Tape, first-seen order
entered = set()   # mints with a filled buy (one entry per coin)
pending_buys = {}  # mint -> seq the buy was sent (fill lands a few batches later)
positions = {}    # mint -> Position, open positions only
peak_equity = 0
start_slot = None


def _equity(state):
    total = state.cash
    for mint, holding in state.positions.items():
        total += _value_lamports(state, mint, holding)
    return total


def _entry_bar(state):
    """Momentum thresholds in force now (relaxed deterministically if coins lag)."""
    coins = len(entered)
    elapsed = 0 if start_slot is None else state.slot - start_slot
    if coins < PACE_COINS_2 and elapsed > PACE_SLOTS_2:
        return 0.01, 100_000_000, 2, 2
    if coins < PACE_COINS_1 and elapsed > PACE_SLOTS_1:
        return 0.03, 200_000_000, 3, 2
    return MIN_PRICE_UP, MIN_NET_SOL, MIN_BUY_TRADES, MIN_BUYERS


def on_batch(state, batch):
    global peak_equity, start_slot

    if start_slot is None:
        start_slot = state.slot

    # --- 1. Fold this batch's events into the tapes. -------------------------
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in tapes:
                vq = e.get("virtual_quote_reserves") or e.get("virtual_sol_reserves")
                vt = e.get("virtual_token_reserves")
                base = 0.0
                if vq is not None and vt is not None and int(vt) > 0:
                    base = int(vq) / int(vt)
                tapes[mint] = Tape(base, e["slot"])
        elif kind == "TradeEvent":
            tape = tapes.get(mint)
            if tape is None:
                continue
            tape.trades += 1
            tape.last_trade_slot = e.get("slot", tape.last_trade_slot)
            sol = int(e.get("sol_amount", "0") or "0")
            if e.get("is_buy"):
                tape.buy_sol += sol
                tape.buy_trades += 1
                tape.buyers.add(e.get("user", ""))
            else:
                tape.sell_sol += sol
                if sol >= BIG_SELL_LAMPORTS:
                    tape.big_sell = True
            price = _price(state.curves.get(mint))
            if price > tape.high_price:
                tape.high_price = price
        elif kind == "CompleteEvent":
            tapes.pop(mint, None)

    # --- 2. Sync open positions with the harness account. --------------------
    for mint in list(positions):
        if mint not in state.positions or state.curves.get(mint) is None:
            positions.pop(mint, None)
        elif state.curves[mint].complete:
            positions.pop(mint, None)
    for mint, holding in state.positions.items():
        if mint not in positions:
            positions[mint] = Position(state.slot, _value_lamports(state, mint, holding))
    # A buy counts as entered only once its fill lands (the position shows
    # up); a buy with no position a few batches later is presumed rejected
    # and the coin becomes eligible again instead of being burnt.
    for mint in list(pending_buys):
        if mint in state.positions:
            entered.add(mint)
            pending_buys.pop(mint, None)
        elif state.seq - pending_buys[mint] > 5:
            pending_buys.pop(mint, None)

    # --- 3. Equity / drawdown guard. -----------------------------------------
    equity = _equity(state)
    if equity > peak_equity:
        peak_equity = equity
    drawdown = 0.0 if peak_equity <= 0 else (peak_equity - equity) / peak_equity
    flatten_all = drawdown >= FLATTEN_DRAWDOWN
    halt_entries = flatten_all or drawdown >= HALT_DRAWDOWN

    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots = caps["max_open_positions"] - state.committed_position_count()
    orders = []

    def _sell_all(mint, holding):
        orders.append(
            {
                "side": "sell",
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            }
        )

    # --- 4. Exits first: TP / SL / trailing / big-sell / time / flatten. -----
    for mint, holding in list(state.positions.items()):
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        pos = positions.get(mint)
        if pos is None:
            continue
        value = _value_lamports(state, mint, holding)
        if value > pos.peak_value:
            pos.peak_value = value
        cost = holding.cost_lamports
        if cost <= 0:
            continue
        ratio = value / cost
        tape = tapes.get(mint)
        big_sell = bool(tape and tape.big_sell)
        held = state.slot - pos.entry_slot
        time_up = held > MAX_HOLD_SLOTS and ratio < HOLD_IF_UP
        trailing = pos.peak_value >= cost * TRAIL_ARM and value <= pos.peak_value * TRAIL_DROP
        if flatten_all or ratio >= TAKE_PROFIT or ratio <= STOP_LOSS or trailing or big_sell or time_up:
            _sell_all(mint, holding)
            # Keep tracking: if the sell is rejected the position stays open
            # and the peak / hold clock must survive, not reset.
            if tape is not None:
                tape.big_sell = False

    # --- 5. Entries: early momentum with filters, in event order. ------------
    if not halt_entries:
        min_up, min_net, min_buys, min_buyers = _entry_bar(state)
        for e in batch["events"]:
            if len(orders) >= caps["max_orders_per_batch"] or slots <= 0:
                break
            mint = e["mint"]
            if mint in entered or mint in pending_buys or mint in state.positions:
                continue
            tape = tapes.get(mint)
            if tape is None or tape.base_price <= 0.0:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if state.slot - tape.created_slot > MAX_AGE_SLOTS:
                continue
            if curve.reserves_slot < tape.last_trade_slot:
                continue  # reserves stale: price and size cap would use old data
            if curve.real_quote_reserves < MIN_REAL_QUOTE_LAMPORTS:
                continue
            if tape.buy_trades < min_buys or len(tape.buyers) < min_buyers:
                continue
            if tape.buy_sol - tape.sell_sol < min_net:
                continue
            price = _price(curve)
            if price <= 0.0:
                continue
            rise = price / tape.base_price - 1.0
            if rise < min_up or rise > MAX_PRICE_UP:
                continue
            if price < tape.high_price * NEAR_HIGH:
                continue
            cap = state.max_buy_lamports(mint)
            amount = min(cap, STAKE_MAX_LAMPORTS)
            if amount < STAKE_MIN_LAMPORTS or free < amount + tx:
                continue
            orders.append(
                {
                    "side": "buy",
                    "mint": mint,
                    "quote_lamports": amount,
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                }
            )
            pending_buys[mint] = state.seq
            free -= amount + tx
            slots -= 1

    return orders


def on_done(state, done):
    sys.stderr.write(
        "done: batches=%d cash=%d positions=%d coins_entered=%d peak_equity=%d\n"
        % (
            getattr(state, "seq", -1),
            state.cash,
            len(state.positions),
            len(entered),
            peak_equity,
        )
    )


if __name__ == "__main__":
    makefun_bot.run(on_batch, on_done=on_done)
