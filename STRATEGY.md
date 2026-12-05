# STRATEGY.md — Slow-trend ledger bot

## Goal

Score = final BTC × (1 − worst drawdown). So the bot must do two things at
once: ride ETH, SOL and RAY while they climb against BTC, and get out before
a slide carves a deep drawdown into the equity curve.

## Signal

Per asset, two exponential averages of its closes (quoted in pBTC):

- **Fast average:** 20 candles (5 hours)
- **Slow average:** 80 candles (20 hours)

After an 80-candle warm-up, the bot buys when the fast average crosses above
the slow one — the asset has turned up against BTC on a horizon longer than a
day. It sells the whole position when the fast average crosses back below the
slow one, or when the close falls 5% under the highest close seen since that
position opened (trailing stop). Otherwise it holds.

## Sizing and risk

- Each buy spends **25% of total holdings** (cash + positions at latest
  close). At most **3 positions** open at once, so at least a quarter of the
  book stays in BTC.
- A buy is only sent when the bot's own tracked cash covers it with a 5%
  reserve left over, so the replay never rejects it for lack of BTC.
- Exits always close the whole position (sell 100%).

## Why slow

On the practice window the alts drift up against BTC for days at a time, so
the edge is staying in the drift and not churning: every fill costs 0.3%, and
fast signals on 15-minute candles mostly buy noise. The slow cross only fires
when the drift has really turned, the trailing stop is the only fast exit, and
the warm-up keeps the averages from firing on their own first wobbles.

## Bookkeeping

The bot tracks its own BTC cash and each position's quantity with exact
integer math (same floors as the replay: fee 9970/10000, quantity =
fee-adjusted spend × 10¹² / open). A pending order settles at the open of the
asset's next candle; if the next line for that asset comes later than one
step, the order never filled and is forgotten.

## Practice result (grade-local, kit dataset 1–4 Dec 2026)

- Score **1,019,840,982,146 pBTC** (~1.0198 BTC), final **1.0391 BTC**,
  worst drawdown **1.86%**, **13 trades**
- Baseline momentum bot: score 620,892,344,722 pBTC, final 0.7880 BTC,
  drawdown 21.20%, 440 trades
- Hold (no trades): score 1,000,000,000,000 pBTC — but a hold-only entry
  takes no prize, so the bot trades.

Deterministic, standard library only, no network, no randomness.
