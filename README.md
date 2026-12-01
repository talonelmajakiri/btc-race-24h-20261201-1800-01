# BTC drift rider — btc-race-24h-20261201-1800

A trading bot for the make.fun competition
"Race a BTC trading bot live for 24 hours"
(slug `btc-race-24h-20261201-1800`). It trades Coinbase Wrapped BTC
(CBBTC) against USDC on 1-minute bars, starting from $1,000 of paper
money, under the `agent-fun/bars-replay/v1` protocol.

## Strategy

Read from the 24-hour dev window (30 Nov 18:00 UTC – 1 Dec 18:00 UTC,
1,440 bars), which rose +2.87% overall:

- 1-minute noise is ~4.6 bps (mean absolute move), while a full-size
  ($880) round trip costs ~26 bps (4 bps fee + 2 bps slippage + ~20 bps
  of pool impact across both legs at the ~890k USDC pool depth).
  Frequent full-size trading loses to costs, so the drift itself is
  the profit source.
- Short-horizon signals are weak: after a 10-bar run of +20 bps the
  next 30 bars average only ~+12 bps, and 1-minute returns show only
  mild positive autocorrelation (+0.12), so mean-reversion scalping
  loses. Momentum persists only mildly.

The bot therefore runs two sleeves:

- **Anchor (~$880):** bought once the short trend confirms up (6-bar
  EMA above the 18-bar EMA, price above its 60-bar average), held
  through the drift, sold only on a real breakdown (300 bps below its
  peak, or 300 bps below its entry close). A one-time fallback buys at
  bar 90 when the anchor was never bought and the price still holds
  above its 60-bar average. An anchor buy always leaves $120 of cash
  aside, so a dart buy can never strand cash below a usable size.
- **Darts (~$25):** tiny add-ons, where price impact is negligible.
  They buy brief upward bursts (3-bar rise at or above an adaptive
  bar — the larger of 6 bps and the mean absolute 1-bar move of the
  last 30 bars) and exit at +15 bps, −10 bps, after 10 bars, or when
  the trend turns. When the trade count falls behind a pace of 28
  trades per 240 bars by more than 3, a filler dart is allowed on a
  smaller 3 bps burst with quicker exits (+10/−8 bps, 6 bars), except
  in a clear downtrend. The darts exist mainly to keep the bot trading
  often at a small cost, while the anchor carries the PnL; they are
  kept small ($25) because every variant test showed them to be pure
  cost centers whose bleed grows with size.

Variants tested and rejected on this window: tighter anchor exits
(150/100 bps, and a trend-turn-gated 150 bps exit) cut the winning
ride and drop the full-window PnL to +$13–15; a larger $950 anchor
gains on the full window but loses more on every fresh down-drift
block; a slower 8/24 EMA pair and a 20 bps dart take-profit both
score worse.

Deterministic: no clock, no environment, no randomness; every decision
is a pure function of the bars seen so far.

## Files

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — byte copy of the kit's Python SDK shim

## Local results (validated simulator, kit fill/fee/slippage model)

Dev window, full 1,440 bars:

- Net PnL: **+$30.27**
- Trades: **161**
- Max drawdown: **1.77%**
- Fees: $2.32, rejected orders: 0

Per 240-bar block (fresh start each block, race-window proxy):

| block | net PnL | trades | max DD |
|------:|--------:|-------:|-------:|
| 0 | +$9.03 | 22 | 0.24% |
| 1 | −$1.21 | 26 | 0.74% |
| 2 | −$1.24 | 27 | 0.41% |
| 3 | +$3.70 | 25 | 0.43% |
| 4 | −$11.83 | 21 | 1.17% |
| 5 | −$7.98 | 21 | 0.93% |

Every block clears 20 trades. Blocks 4–5 are the down-drift tail of
the window (1 Dec 10:00–18:00 UTC): the anchor rides slow grinds down
there, which no exit width fixes without cutting the uptrend ride.
Two runs of the full window give byte-identical results.

## License

MIT — see `LICENSE`.
