# Should the paper trader buy overnight recoveries?

December 19, 2026 · Simulations in USD · $24 maximum per position

**Keep this rule out of the paper trader.** The revised recovery rule
earned
$0.33 over 44 trades in the 2020–2023 historical check. One NVIDIA trade
contributed $1.73. The remaining 43 trades lost $1.40. Buying SPY on the
same 44 dates earned $0.89. The selected stock beat SPY just 15 times.

The 2024–2026 development sample earned $2.77. Yet 2026 alone
earned $3.50, while all six previous years combined lost $0.40 over 73
trades. This concentration in one year makes the result difficult to
rely on. The 95% range for the earlier four-year total includes losses
and gains.

The [paper ledger](../../data/logs/broker/alpaca_paper_exit_log.csv) remains at +$0.285966
on 37 verified trades through December 18. The simulations below are
separate from those broker fills. The existing strategy, $120 allocation,
$24 position cap, protective orders and forward exit comparison are unchanged.

## Decision

The [protocol](2026-12-19-opening-hour-protocol.md) and the
[entry and exit code](https://github.com/PhoenixRising99/day_trading_github_project/commit/35037ef5a5fabca181de066e3769bef08462b133)
were fixed before the historical check. A stock had to open at least two
percentage points behind SPY relative to the prior regular close, gain ground
in the first hour, outperform SPY during that hour and still trade below
the prior close. The largest qualifying shortfall won, with alphabetical ties.

| Required check on 2020–2023 | Result | Verdict |
|---|---:|---|
| Earn a profit after 0.05% each way | +$0.329 | Pass |
| Stay profitable without the best trade | −$1.400 | Fail |
| Stay profitable with entry delayed to 10:40 Eastern | +$0.304 | Pass |
| Beat SPY on the same dates | −$0.563 relative to SPY | Fail |

On October 13, 2022 the simulated NVDA position gained $1.729 and SPY
gained $0.955. Removing that date from both leaves SPY at **−$0.062**.
This comparison gives little reason to trade SPY on the signal either.
With 17 winners in 44 trades, the candidate averaged **0.75 cents**
per trade. The stop triggered 26 times. The largest peak-to-trough
decline in closed-trade P/L was $2.31.

The old strategy lost $3.90 in 405 modeled trades on the same 977 eligible
sessions. The $4.23 difference includes the effect of spending more time
in cash and using different exits. Holding cash at zero interest beat
the old strategy by $3.90 on its own.

## Results by period

The 2024–2026 data informed the design. Only the earlier years test
the revised rule on separate history. The last session was December 18,
2026. Drawdown measures the largest decline from a previous peak in
closed positions, including the initial balance. Each row starts fresh.

| Period | Eligible dates | Trades | Wins | Net | Without best | Drawdown | Matched SPY | Old strategy |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 2020 | 235 / 253 | 14 | 4 | −$0.817 | −$1.444 | $1.01 | −$0.416 | −$1.700 |
| 2021 | 241 / 252 | 5 | 2 | −$0.211 | −$0.540 | $0.29 | −$0.226 | −$1.328 |
| 2022 | 251 / 251 | 16 | 5 | +$1.043 | −$0.686 | $1.09 | +$1.631 | −$2.207 |
| 2023 | 250 / 250 | 9 | 6 | +$0.315 | +$0.037 | $0.40 | −$0.096 | +$1.331 |
| **Historical check** | 977 / 1006 | 44 | 17 | +$0.329 | −$1.400 | $2.31 | +$0.893 | −$3.903 |
| 2024 | 252 / 252 | 14 | 6 | +$0.121 | −$0.554 | $0.68 | −$0.122 | −$3.035 |
| 2025 | 250 / 250 | 15 | 4 | −$0.851 | −$1.673 | $1.45 | −$0.863 | −$3.020 |
| 2026 | 243 / 243 | 22 | 12 | +$3.501 | +$2.051 | $0.76 | +$0.459 | +$1.401 |
| **Development** | 745 / 745 | 51 | 22 | +$2.771 | +$1.321 | $1.53 | −$0.526 | −$4.654 |

## Cost and timing sensitivity

A basis point (bp) is 0.01%. The first four columns of results assume
a 10:35 Eastern entry. The last uses 10:40 at 5 bp on each side.

| Period | 0 bp | 2 bp | 5 bp | 10 bp | Delayed |
|---|---:|---:|---:|---:|---:|
| 2020–2023 | +$1.372 | +$1.068 | +$0.329 | −$0.629 | +$0.304 |
| 2024–2026 | +$3.808 | +$3.427 | +$2.771 | +$0.769 | +$4.352 |

## Other rules tested

Each rule uses its own simulated position and cash balance. The
1.5- and 2.5-point gaps test sensitivity only. Choosing a new cutoff
from the earlier results would undermine the historical check.

| Entry | 2020–2023 trades | Net | Without best | 2024–2026 trades | Net | Without best |
|---|---:|---:|---:|---:|---:|---:|
| Volume breakout | 169 | −$1.937 | −$2.929 | 136 | −$3.008 | −$4.458 |
| Broad advance | 202 | +$0.297 | −$0.385 | 141 | −$2.432 | −$2.769 |
| Broad decline | 123 | −$5.205 | −$6.270 | 73 | −$0.951 | −$1.746 |
| 1-point gap | 124 | −$1.939 | −$3.668 | 121 | +$0.282 | −$1.168 |
| 1.5-point gap | 65 | −$0.100 | −$1.830 | 76 | +$3.774 | +$2.324 |
| **2-point gap** | 44 | +$0.329 | −$1.400 | 51 | +$2.771 | +$1.321 |
| 2.5-point gap | 33 | +$0.847 | −$0.882 | 40 | +$2.838 | +$1.388 |

## Did the entry itself predict a recovery?

A separate diagnostic measured the price change from the 10:35 open to
the open five minutes before the exchange close for each signal. It compares
the same interval even if the simulation hit its stop sooner. The figures
are average price changes, before costs. They do not model a change to stop
protection.

| Period | Stock | SPY | Difference | Stock beat SPY |
|---|---:|---:|---:|---:|
| 2020–2023 | −0.027% | +0.156% | −0.184 points | 19 of 44 |
| 2024–2026 | +0.526% | +0.078% | +0.448 points | 29 of 51 |

Differences use unrounded returns. The average stock return beat
SPY in development and fell short in the historical check. For the next entry idea, measure the subsequent price move
against SPY before tuning exits. Reserve fresh data for the final
decision. Both periods in this report have now been examined.

## Uncertainty

The following descriptive 95% ranges come from 20,000 paired
resamples of five consecutive eligible sessions, wrapping at the end
and retaining a shorter final block where needed. Cash days stay in
the sample. The random seed is 729. These ranges cannot resolve bias
from choosing a rule or a watchlist after seeing historical data.

| Period | Net | Difference vs. matched SPY | Difference vs. old strategy |
|---|---:|---:|---:|
| 2020–2023 | −$4.23 to +$5.66 | −$4.46 to +$3.18 | −$3.87 to +$12.40 |
| 2024–2026 | −$2.78 to +$9.17 | −$1.66 to +$9.04 | +$0.62 to +$14.71 |

## Reproduction checks

The [development replay](https://github.com/PhoenixRising99/day_trading_github_project/actions/runs/50519885125)
reproduced the original one-point gap result of +$0.282 on 121 trades,
including a $1.45 META winner. It also reproduced the prior VWAP
simulation of −$4.654 over 318 trades. All 745 development sessions were
eligible. The revised rule traded on 6.8% of those days and 4.5% of
eligible days in the earlier check.

A second calculation from the raw prices independently matched all 977
eligible dates, all 44 selections and the 440 stock and SPY outcomes
across five scenarios for 2020–2023. The 2024 yearly summary matched
across both data access methods. Each period uses the same SIP source,
so the checks cannot establish what an executable quote would have been.

## Data and limits

- The exchange calendar supplied 1,006 dates in 2020–2023. The study
  excluded 29, counting each date once even when gaps overlap. All eight
  symbols lacked two bars on each of [four March 2020 market-wide halt
  dates](https://www.nyse.com/article/assessing-nyse-model-performance).
  GOOGL lacked the June 3, 2021 bar at 1:55 p.m. Eastern. Requiring ten
  prior complete days excludes March 9 through April 1, 2020 and June 3
  through June 17, 2021, inclusive. This removes unusually volatile days
  and limits what can be inferred about similar conditions.
- Input was [Alpaca SIP five-minute history](https://docs.alpaca.markets/us/reference/stockbars)
  for SPY, QQQ, AAPL, AMZN, GOOGL, META, MSFT and NVDA. Raw prices and
  volumes crossing the five stock splits were converted to each decision
  date's share basis. Historical Facebook bars use META. The current
  watchlist was chosen with hindsight. Prices can be revised.
- Only candles completed by 10:30 Eastern inform the opening-hour rules.
  Each independent simulation allows one long position, at most $24,
  beginning at the 10:35 open. A 1% stop uses the worse of the stop and
  the bar's opening price. Otherwise the sale uses the open five minutes
  before the exchange close. SPY follows identical rules on signal dates.
  The original VWAP strategy keeps its own entry, exit and four-session
  warmup rules. Both comparisons include the same eligible dates.
- Fees and slippage are represented by an assumed cost on each side.
  Five-minute data cannot reconstruct spreads, exact stops or fill quality.
  Each scenario recomputes the fill and stop, so changing costs can change
  the exit. Returns omit taxes and interest. See [Alpaca's paper trading
  limitations](https://docs.alpaca.markets/us/docs/paper-trading).
- Reproduce with the [offline study command](../README.md#opening-hour-entries).
  No raw market data or account credentials are included in this report.
