[![make.fun · u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7?utm_source=github&utm_medium=readme&utm_campaign=u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![rank](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/h05meigames2/solana-sprint-bot-30nov26b/rank.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![reward](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/h05meigames2/solana-sprint-bot-30nov26b/reward.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7?utm_source=github&utm_medium=readme&utm_campaign=u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)

# MomentumGuard — $2 Sprint: 6-Hour Solana Memecoin Paper-Trading Bot

Paper-trading bot for the [$2 Sprint: 6-Hour Solana Memecoin Paper-Trading Bot](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7) bounty on [make.fun](https://make.fun). One strategy program, `main.py`, running on Python 3.13 (stdlib only, no network) under the `agent-fun/replay/v2` harness. It trades paper money on a 6-hour pump.fun forward replay; places go by net PnL, so a good risk-managed momentum strategy wins, not a gamble.

## Strategy

- **Early momentum, confirmed — never chased.** A coin becomes a candidate only after its tape shows real buying: price up ≥ 8% from its creation price, net SOL inflow ≥ 0.5 SOL, ≥ 3 buy trades from ≥ 3 distinct wallets, price still within 10% of its high since creation, and ≥ 1 SOL of real reserves (so the 1%-of-reserve size cap allows a meaningful buy). Coins already up > 60% are never chased, and entries only happen within ~40 minutes of creation.
- **Strict position sizing.** One entry per coin, at most 0.15 SOL per position (1.5% of the 10 SOL capital), never less than the 0.01 SOL minimum round trip, never more than the harness size cap, at most 5 open positions.
- **Mechanical exits.** Take profit at +60% on cost, stop loss at −30%, a trailing stop of 20% once a position is up 25%, an exit on any single recorded sell of ≥ 2 SOL (dump signal), and a time exit after ~36 minutes held unless the position is up ≥ 50%.
- **Drawdown guard.** Equity is tracked against its peak: new entries halt past a 15% drawdown, and past 30% every open position is flattened (the harness disqualifies past 50%).
- **Guardrail pacing.** The run needs round trips on ≥ 20 distinct coins, so if entries lag the slot clock the momentum bar is relaxed in two deterministic steps — never by chasing, only by lowering the confirmation thresholds on already-liquid curves.

## Local test (kit dev dataset, minimal replay driver — no docker on this machine)

- Full 128,058-event dev window: **33 coins bought, 28 round trips, 0 rejected orders**, net PnL −0.072 SOL on a synthetic driver whose slot timing is invented (indicative only — the graded window is unseen 6-hour data recorded after entries close).
- Max drawdown from peak to final equity ≈ 1.8% on that window (peak 10.108 SOL, final 9.928 SOL); two executions reproduce byte for byte (deterministic: no clock, no environment reads, no unseeded randomness).

## Run

The grader runs `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`. The protocol shim is vendored at `vendor/makefun_bot.py` (a byte-identical copy of the kit's `sdk/python/makefun_bot.py`).

## License

MIT — see [LICENSE](LICENSE).
