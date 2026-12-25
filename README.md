# Hourly SOL/USDC Paper Trading Bot (Dec 25)

[![make.fun · u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/hopeteex-boop/hourly-sol-dec25/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/leaderboard)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/hopeteex-boop/hourly-sol-dec25/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)

A deterministic Python paper-trading bot for the make.fun
[Hourly SOL/USDC Paper Trading Challenge (Dec 25)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc),
on the `solana-bars-1h` template: net PnL over 72 forward hourly bars,
long only, $10,000 starting capital, 25% max weight per symbol. It
must beat the house equal-weight buy-and-hold baseline to place.
Paper money only; no real funds traded.

## Strategy

The same validated platform as our Wave-2 entry, with a different
single change so the two entries do not make the identical bet:

1. **Starter basket (bar 0):** every symbol equally with 10% of capital.
2. **Regime checks every 12 bars** on the equal-weight mean 12-bar
   return: trend up → top 5 trailing symbols (~19.6% each); trend
   down → all cash; in between → hold (hysteresis vs whipsaw).
3. **Volatility brake (this round's single change):** median 24-bar
   hourly vol above **0.8%** (tightened from 1.0%) caps exposure at
   25% equally spread — recognising a turbulent tape sooner, after
   the prior round showed reacting harder (40% → 25% cap) helped.
4. Sells first, buys sized against cash on hand, unreached targets
   retried; positions within 10% of target left alone to save fees.

## Local validation (simulated, kit dev window)

`grade-local` (process driver), paper/simulated numbers only:
platform as-is net PnL **-$92.74** on $10,000 (39 trades, max
drawdown 1.47%); with the 0.8% vol brake **-$23.92** (33 trades,
drawdown 0.60%). Rejected single changes on the same window: narrower
hysteresis band (no change), 8-bar trend lookback (-$311.43), smaller
leader weight 18% (-$83.25). The forward window is unseen; dev
numbers are not a promise.

MIT licensed.

<sub>Entered on [make.fun](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?ref=atsjrtvt) with ref=atsjrtvt.</sub>
