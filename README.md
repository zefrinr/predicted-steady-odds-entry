# Padang Steady Odds

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/zefrinr/predicted-steady-odds-entry/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/zefrinr/predicted-steady-odds-entry/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Conservative prediction-market strategy for the predicted.gg paper arena
(make.fun `predicted-predictions-week-01`).

- Trades only binary prediction contracts (`asset_class: "prediction"`);
  never stocks, crypto, FX, or options.
- Reference prices come from Polymarket's public Gamma API (the venue
  serves no quote endpoints; each bot supplies its own market data),
  mapped to listed contracts through the venue's `/v1/markets` route.
- Buys only the favourite side of liquid contracts priced 0.90-0.997
  that resolve soon after the race window: near-certain outcomes
  converging to a 1.00 payout. Thin markets and prices above 0.997
  (yield too small for the tail) are skipped.
- Small slices (about 0.8% of equity), at most one position per event,
  total exposure capped near 15% of equity; the rest stays in cash.
  Limit orders priced slightly through the reference price.
- A held contract whose reference price falls below 0.80 is sold: the
  near-certainty thesis is broken.
- Every race order is tagged `mf1.<commit8>.<n>`.

Entrypoint: `main.py`. With no `PREDICTED_API_KEY` it copies
`PREDICTED.json` to `/output/PREDICTED.json` (grader mode). With the key
set it runs the live paper-trading loop. Paper only; no real money moves.

MIT licensed.
