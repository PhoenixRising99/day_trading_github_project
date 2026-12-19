# Does the morning strategy earn enough to keep using?

**December 19, 2026** · US trading sessions through December 18 · USD · Paper research only

**No reliable profit after costs has been demonstrated.** Over 745 simulated
sessions, holding cash at zero interest beat the current strategy and all
six alternatives at a cost of 0.05% on each side of a trade. The new paper
experiment tests an earlier exit on the same entries. It reduced the size of
losses in the full simulation, but it also cut some winners short. The
evidence does not support increasing the $24 cap or switching the broker to
a different rule.

## What the 28.6 cents tell us

The [broker ledger](../../data/logs/broker/alpaca_paper_exit_log.csv) has
37 verified round trips across 100 exchange sessions from July 30 through
December 18, 2026. One older record lacks fills. The project has a longer
history than this verified sample. The $0.285966 gain is 0.2383% of the fixed
$120 research budget and 0.77 cents per trade. Remove the largest winner
and the balance changes to **−$0.044448**. An extra cost of 1.61 basis
points on each side would consume the gain. Seventeen trades exited on two
closes below volume-weighted average price (VWAP). Only one was profitable.
That prompted a test of getting out earlier, including the trades that would
have recovered.

See the [system audit](2026-12-19-system-audit.md) for how fills were
verified and why the original four-policy, 2026-only comparison was too
narrow to establish a durable edge.

## Three years of modeled results

Each strategy had the same $24 maximum position, long-only restriction,
watchlist and one-trade limit. A basis point (bp) is 0.01%. Five bp on the
buy and another five on the sale cost about 2.4 cents on a $24 round trip.
The scenarios represent assumed costs, not measured commissions or slippage.

| Strategy | Trades | Net at 5 bp per side | Mean per trade at 5 bp | Maximum drawdown at 5 bp | Net at 2 bp | Net at 5 bp with delay |
|---|---:|---:|---:|---:|---:|---:|
| Current VWAP hold | 318 | −$4.65 | −1.46¢ | $6.68 | +$0.02 | −$5.49 |
| **First close below VWAP** | **318** | **−$3.86** | **−1.21¢** | **$5.76** | **+$0.87** | **−$4.52** |
| Require both exit signals | 318 | −$6.21 | −1.95¢ | $7.90 | −$1.41 | −$6.58 |
| Relative strength breakout | 350 | −$7.49 | −2.14¢ | $9.91 | −$2.12 | −$10.18 |
| Pullback recovery | 146 | −$3.93 | −2.69¢ | $4.99 | −$1.75 | −$3.82 |
| Morning selloff reversal | 91 | −$3.65 | −4.02¢ | $4.03 | −$2.48 | −$2.46 |
| Minimum price movement | 300 | −$4.06 | −1.35¢ | $6.30 | +$0.32 | −$5.06 |

Drawdown measures the largest decline in cumulative closed-trade P/L
from any earlier peak, including the starting balance. It omits price
moves while a trade is open. The reversal strategy lost the least in
total because it traded infrequently. It lost the most per trade.
The earlier exit had the smallest loss per trade and used the same
entries as the control, which isolates the effect of changing the exit.

| Net at 5 bp each way | Sessions | Current | Earlier exit | Change |
|---|---:|---:|---:|---:|
| 2024 | 252 | −$3.035 | −$2.263 | +$0.772 |
| 2025 | 250 | −$3.020 | −$2.913 | +$0.108 |
| 2026 through December 18 | 243 | +$1.401 | +$1.314 | −$0.087 |
| Combined | 745 | −$4.654 | −$3.861 | +$0.793 |

Of 318 matched entries, the earlier exit helped 90 trades, hurt 58 and left
170 unchanged. Winning trades fell from 114 to 107. Nearly all of the
improvement came from 2024. A descriptive 95% interval for the cumulative
difference was **−$0.48 to +$2.00** using 20,000 paired resamples of 149
consecutive five-session blocks, seed 729. The interval includes zero and
does not adjust for selecting from six alternatives. Market conditions
may change, and resampling cannot remove hindsight bias.

### What changes when we use the recorded entries?

The historical scanner generated 34 entries over the 100 sessions covered
by the paper ledger. On that subset the current strategy modeled +$0.189
while the earlier exit modeled +$0.421 at five bp each way.

A separate experiment kept all 37 recorded paper entry fills, quantities
and initial stop and target distances. Both exits used the same historical
prices and a modeled five bp on the sale only. The two-close exit modeled
−$0.602 and the one-close exit modeled −$0.304. The difference was
+$0.298, with 12 improvements, seven setbacks and 18 unchanged. Comparing
either modeled total directly to the actual +$0.286 would mix different
execution assumptions. The reconstructed control matched the recorded
reason on 28 trades and matched both reason and timing within 15 minutes
on only 24. This limits confidence in those estimates.

## What changed in the system

Starting December 21, 2026, the **primary alternative** exits after the
first completed five-minute candle closes below VWAP. It keeps the existing
trend exit, broker stop model, profit target and closing deadline. The
broker continues using the current strategy as the control. No extra
orders, overnight exposure, leverage or change to position size is involved.

1. While the paper trader holds, the monitor records the observed close,
   VWAP and earlier-exit decision only for fresh post-entry observations.
   The comparison records missing checks and uncertain timing separately.
   An observed signal is never treated as a fill.
2. The [weekday research workflow](../../.github/workflows/shadow_research.yml)
   recomputes all seven simulations after the close. Its summary shows the
   paired result. The artifact contains `strategy_trial.json` with all
   variants, dates, scenarios, exclusions and observed disagreements.
   The [weekly replay](../../.github/workflows/strategy_audit.yml) also
   computes the one-close alternative using recorded paper entries.
3. The first review covers a fixed 60 new exchange sessions. A missing day
   stays visible and cannot be replaced with a better day. Review checks
   require the primary alternative to earn a profit, outperform the control,
   remain profitable without its best day, have no larger drawdown and stay
   profitable and ahead under a full candle of added delay. These are
   separate stress tests. They provide an initial screen, not statistical
   proof. No result activates a new order rule.
4. If the earlier exit fails these checks, retire it as a replacement
   candidate. If neither strategy earns a profit after costs, stop tuning
   the number of VWAP closes. The next research question should be whether
   the entry predicts enough subsequent movement to cover measured execution
   costs. Require independent data before promoting a new entry. If the
   initial screen passes, reconcile actual monitor decisions with the replay
   and collect independent confirmation before changing broker execution.

## Research design and limits

- The 2026 data had already been inspected. The six rules and decision
  criteria were fixed before reviewing 2024 and 2025 returns. A replacement
  needed positive aggregate P/L at five bp per side, improvement on both
  the older period and 2026, and an advantage under delay without a material
  drawdown increase. None passed. The older period is a historical cross-check.
  The fixed watchlist reflects current knowledge and introduces selection bias.
- The [strategy code](../alternatives.py) tests the original morning
  continuation, an earlier exit, a requirement for both momentum failures,
  and a 20 bp minimum 14-bar average true range relative to price. Three
  other policies use individual stocks. A breakout requires relative
  strength and a new morning high in a rising market. A pullback must
  reclaim the short moving average and the previous high. A reversal
  requires a decline of at least 1%, two improving closes, price at least
  one average true range below VWAP and a firming SPY. The reversal exits
  on recovery to VWAP or after 90 minutes, subject to the stop, target and cutoff.
- Alpaca SIP five-minute OHLCV and the exchange calendar covered January 2,
  2024 through December 18, 2026. All 745 dates had a complete eight-symbol
  session and four previous sessions for indicator warmup. Raw historical
  warmup bars crossing [NVIDIA's June 10, 2024 split](https://investor.nvidia.com/news/press-release-details/2024/NVIDIA-Announces-Financial-Results-for-First-Quarter-Fiscal-2025/)
  use the new share basis once effective. The forward comparison requests
  split-adjusted data. Historical inputs can be revised.
- Signals use completed candles labeled 10:15 through 10:50 Eastern. Entry
  and software exits use the next bar open. The delay case adds five minutes
  to each of those orders. Stops use the worse of opening price or stop on a
  breach and take priority over a target touched in the same bar. A pending
  software exit still has stop protection. Final liquidation is modeled five
  minutes before exchange close, including shortened sessions. Cash days
  earn zero. The model excludes taxes, interest and separate fees.
- The 243 daily control results in 2026 matched the earlier audit at both
  two and five bp. Replay data can differ from yfinance observations.
  Five-minute candles cannot establish actual bid/ask spreads, within-bar
  event order, latency or fill quality. See [Alpaca's paper-trading limits](https://docs.alpaca.markets/us/docs/paper-trading)
  and the [reproduction instructions](../README.md#intraday-strategy-trial).
