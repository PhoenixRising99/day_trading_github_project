# Paper trading system audit

**December 19, 2026** · Market data through Friday, December 18 · All session times Eastern

**Decision. Keep the strategy in paper trading at the same size.** The executed
record is marginally positive and sensitive to small costs. The existing
entry policy produced the highest total modeled P/L among four pre-existing
policies in both periods at five basis points per side. Neither a stricter
score nor mandatory volume confirmation earned a change to the entry rules.
The main opportunities were enforcing the dollar limit, improving order
reconciliation and measuring missed coverage.

## 1. What the paper account recorded

The [ledger at the audited revision](https://github.com/PhoenixRising99/day_trading_github_project/blob/ae62fdbcfba964a48a98b1d16a17b7f39a1b068c/data/logs/broker/alpaca_paper_exit_log.csv)
has 38 rows. The July 14 SPY record lacks confirmed fills and P/L. The
following results use the 37 filled trades from July 30 through December 18.
All 37 P/L entries matched shares times the difference between exit and entry
prices to the recorded precision. No duplicate signal dates or exit IDs appeared.
The manual observation journal is separate and contributes no trades here.

| Metric | Recorded paper result |
|---|---:|
| Realized P/L | +$0.285966 |
| Return on fixed $120 research allocation | +0.2383% |
| Winners / losers | 16 / 21 |
| Win rate | 43.24% |
| Gross wins / gross losses | +$2.230872 / −$1.944906 |
| Average winner / average loser | +$0.139430 / −$0.092615 |
| Average / median trade | +$0.007729 / −$0.024401 |
| Profit factor | 1.147 |
| Peak-to-trough drawdown on closed trades | $0.687653 |
| Longest losing streak | 6 |
| Total after excluding the largest winner | −$0.044448 |
| Most recent seven completed trades | +$0.055999 |
| December 14–18, three completed trades | +$0.051928 |

The 95% Student t interval for mean P/L is approximately −$0.0382 to
+$0.0537 per trade under independent, similarly distributed observations.
Market regimes and dependence make that assumption uncertain. The best trade
contributed $0.330414, more than the total profit. Neither the small gain
nor the result after dropping a winner establishes future profitability.
The drawdown omits intratrade swings. The $120 denominator is a research
budget and these figures do not describe total Alpaca account equity.

The [December 18 broker reconciliation](https://github.com/PhoenixRising99/day_trading_github_project/actions/runs/50422357390)
reported a closed SPY position, canceled protective stop, no remaining
strategy orders, no other positions and no concerns. All 22 available
reconciliation artifacts reported no concerns under the checks then in use.
These are archived snapshots. The audit used no trading credentials and
submitted or canceled no orders.

### Cost sensitivity

This stress test deducts an additional cost from **each side** of the
recorded fills. Total traded value was $1,775.41. About 1.61 additional
basis points per side would consume the entire recorded gain.

| Incremental cost per side | Adjusted total |
|---|---:|
| 0 basis points | +$0.285966 |
| 1 basis point | +$0.108425 |
| 2 basis points | −$0.069116 |
| 5 basis points | −$0.601739 |
| 10 basis points | −$1.489444 |

These are scenarios. The account did not necessarily incur those costs.
[Alpaca's paper trading documentation](https://docs.alpaca.markets/us/docs/paper-trading)
describes limitations including latency, market impact and regulatory fees.

### Where results came from

| Exit | Trades | Winners | Total |
|---|---:|---:|---:|
| Two closes below VWAP | 17 | 1 | −$1.443852 |
| EMA trend failure | 10 | 6 | +$0.409404 |
| Market close | 8 | 8 | +$1.253606 |
| Stop loss | 1 | 0 | −$0.263606 |
| Profit target | 1 | 1 | +$0.330414 |

The exit reason is known only after entry. Holding all trades to the close
would also hold trades that deteriorated earlier. The winning close group
alone cannot justify removing momentum exits. Similarly, QQQ contributed
+$0.291480 over eight trades, while the worst symbol, NVDA, contributed
−$0.113474 over three. The sample per symbol is too small to revise the watchlist.

## 2. Strategy and independent historical tests

The scanner is long only. It requires all eight core checks and a score of
at least 12 of 14. A strong score alone is insufficient. Volume, breakout
and candidate MACD positivity contribute to the score. Candidate MACD
positivity is not a mandatory veto despite its configuration name. MACD
improvement is disabled and currently awards a point automatically. SPY
has its own mandatory momentum filter. These semantics were preserved.
The rank is score, rounded volume ratio, then symbol alphabetically.

The configured 10:15–10:59 window applies to both decision time and candle
start. The 10:15 check sees the 10:10 candle and serves as a warmup under
these rules. Eight checks can enter, from 10:20 through 10:55. Four raw
candidates on three dates were outside the candle window. Counting them
as missed eligible trades would misrepresent the running strategy.

Every measured trade used the 1% minimum stop distance. A $24 position
therefore risked roughly $0.24 before slippage, about 0.2% of research
capital, with a nominal $0.324 target. The position cap bound sizing well
before the configured $1.20 risk allowance. The 2% daily loss setting is
not a separate realized-loss circuit breaker. With one entry per day it
cannot prevent a gap through the stop. No sizing or leverage increase is justified.

### Full entry and exit simulation

The [offline study](../policy_study.py) used Alpaca consolidated SIP
five-minute bars and the exchange calendar for all eight current symbols.
The local input included 158,544 regular-session candles from December
15, 2025 through December 18, 2026, including warmup. All 243 sessions
from January 2 to December 18, 2026 passed complete-grid checks. Each
decision used that day plus four previous sessions of indicator history.
Each policy independently ranked eligible candidates, allowed one long
trade per day and used the same $24 budget. The simulated fill is at the
next open with the specified cost. Stops use the worse of the stop and
a gap-through open. Time exits use the actual exchange close minus five
minutes. The retrospective split is the start of the measured paper
ledger. Both segments are exploratory. This is not an untouched future sample.

| Entry policy | Trades | Wins | 0 bp/side | 2 bp/side | 5 bp/side | Jan 2–Jul 29 at 5 bp | Jul 30–Dec 18 at 5 bp |
|---|---:|---:|---:|---:|---:|---:|---:|
| Current 12/14 | 100 | 46 | +$3.8777 | +$2.9307 | +$1.4015 | +$1.2129 | +$0.1886 |
| Mandatory volume | 21 | 7 | −$0.0012 | −$0.1980 | −$0.4580 | −$0.0356 | −$0.4224 |
| Minimum 13 | 40 | 18 | +$0.9974 | +$0.6453 | +$0.0763 | +$0.5108 | −$0.4345 |
| Minimum 14 | 4 | 1 | +$0.0973 | +$0.0589 | +$0.0013 | +$0.1765 | −$0.1752 |

Win counts use the 5 bp simulation. The control's modeled profit factor was
1.28 and closed-trade drawdown was $1.093. April contributed $1.289 of the
$1.401 annual result. January through July 29 contributed 86.5% of the
annual result. This concentration and the very different trade counts
warrant caution.

**Feed agreement is limited.** From July 30 the SIP control simulated 34
trades. It traded on 33 of the 37 paper trade dates and matched the symbol
on 27. Its additional October 28 entry is a difference between data sources.
There are no durable scanner events from that date to prove a missed order.
The current watchlist also predates its actual expansion in this simulation.
The simulation assumes immediate next-open access and continuous monitoring.
The archived paper workflow used yfinance, a settlement wait, remote runners
and actual Alpaca paper order responses. Those series cannot be combined.

### Matched exit comparison

A separate replay kept each of the 37 recorded entries, quantities and stop
distances fixed. It used 14 calendar days of SIP warmup and charged a modeled
5 bp **only on exit**. The independent rerun reproduced the totals of the
[weekly audit](https://github.com/PhoenixRising99/day_trading_github_project/actions/runs/50453780204).

| Rule | Modeled P/L | Change from baseline | Improved / worsened |
|---|---:|---:|---:|
| Current exits | −$0.601535 | — | — |
| Three closes below VWAP | −$0.445489 | +$0.156046 | 6 / 6 |
| Two EMA failures | −$0.581317 | +$0.020218 | 8 / 9 |

The baseline matched the exit reason in 28 cases, and both reason and
execution time within 15 minutes in only 24 of 37. A single trade accounted
for $0.146930 of the three-bar improvement. Retain both original exit rules.
The similar −$0.60 results in two tables arise from different calculations.

## 3. Scanner, monitoring and workflow evidence

- November 17 through December 18 covered 23 exchange sessions. There
  were 207 scheduled entry decisions, 169 actual scans up to the first
  trade and 38 subsequent daily-limit checks. All 169 scans had eight
  aligned symbols, for 1,352 candidate decisions. Sixteen sessions had
  complete no-signal coverage. Seven had a fill. Thirteen eligible candidates
  shared those seven slots. All seven selected the highest ranked candidate.
  No eligible signal went unfilled in the observed slots. Thanksgiving was
  excluded by the exchange calendar.
- Recomputing indicators from archived raw OHLCV reproduced all 968
  candidate scores and decisions across 121 available scans, the six
  selected entries and all 131 matched monitor decisions. These snapshots
  cover November 25 through December 18. They cannot verify earlier inputs.
  The seven recent trades all evaluated a pre-fill candle on the first
  monitor pass. No immediate erroneous exit was found in those records.
- The six archived entries filled 47.4–87.4 seconds after their signal
  candles closed, with a median of 49.0 seconds. This includes the deliberate
  45-second settlement wait. The paper broker submission-to-fill intervals
  were about 3–5 milliseconds. These times do not measure the spread.
- From July 30, 203 of 206 main-branch trading workflow runs succeeded.
  August 6 had a cancellation, November 11 had a startup failure and the
  [December 1 session](https://github.com/PhoenixRising99/day_trading_github_project/actions/runs/46673904996)
  stopped after a failed Git push. The META monitor log jumped from 12:33
  to 15:01, a 148.05-minute gap. A runner artifact retained a 12:38 check,
  reducing the gap between known checks to about 143 minutes. The position
  closed on the next published cycle. Nine watchdog failures corresponded
  to this incident. A separate watchdog startup failure occurred December 7.
  All 27 trading session runs from December 2 through December 18 succeeded.
- The [December 18 shadow report](https://github.com/PhoenixRising99/day_trading_github_project/actions/runs/50425703394)
  had 11 complete and seven incomplete sessions. Its original control
  sample consisted of two trades. The archive selection now favors a
  large session artifact for each date before extra runs from the same day.
  Missing data still exclude a comparison.

## 4. Changes applied

| Priority | Failure mode | New behavior |
|---|---|---|
| High | 12 entry fills exceeded $24, up to $24.028087 | Send a capped dollar buy and use the actual fill quantity through nine decimal places for protection and exits. |
| High | Exit authorization could be missing when buying or canceling a stop | Check the exit switch before entry and require exit authorization before removing protection. |
| High | A lost reply, terminal partial fill or replaced order could lead to an unsafe retry | Restrict retries to verified zero fills, follow deterministic successor IDs, bound network waits and disable implicit broker SDK submission retries. |
| High | Symbol-only recovery and parsing only the day of an ISO date | Require a recent complete strategy ID, dated buy, exact quantity, matching basis and no conflicting activity. Recovered trades follow normal exit checks. |
| High | A flat snapshot could book an unconfirmed sale | Require the matching filled sell and price. Write the ledger atomically before closing state and reject inconsistent duplicates. |
| High | A damaged state file could be treated as flat | Fail closed, preserve the prior file on failed writes and block new entries while state is unresolved. |
| High | Pre-fill extremes could trigger an exit | Ignore earlier candles and use only the post-fill close and momentum on a partly held candle. Time exits bypass market-data downloads. |
| Medium | Missing SPY data, partial scans or delayed preflight could leave an invalid ranking | Require all eight aligned, current inputs and check the broker clock and expiry at submission. |
| Medium | A gap ending in a close escaped detection | Recalculate gaps from timestamps, include closing cycles, anchor five-minute checks and retry degraded open-position cycles sooner. |
| Medium | Reconciliation could pass a canceled or wrong-size stop | Compare broker status, price, quantity, side, symbol, type, identity, duration and outstanding orders. |
| Medium | Research counted write times, vague data coverage and trigger-bar times | Track verified scan slots, actual execution timestamps, exchange closes, costs, drawdown, replay agreement and incomplete data. |
| Medium | Broad credential scope and direct shell interpolation in manual workflows | Scope broker credentials to the steps that use them, quote inputs and limit manual artifacts and test order size. |

The implementation follows Alpaca's [fractional order documentation](https://docs.alpaca.markets/us/v1.1/docs/fractional-trading)
and [order lifecycle](https://docs.alpaca.markets/us/reference/getorderbyorderid-1).
The adapter pins the tested Alpaca SDK because timeout and implicit retry
settings use SDK internals. Recheck the adapter tests before upgrading it.

## 5. Remaining risks and follow-up

1. **First normal paper fill after deployment.** Confirm the requested
   notional, actual fill quantity, accepted stop and matching exit quantity.
   Validate that no residual shares or orders remain. Tests used a simulated
   broker. No real or paper orders were placed to force this check.
2. **Ambiguous ownership or partial execution.** The trader raises an alert
   and preserves evidence for reconciliation. A terminal partial sell can
   leave residual shares. Confirm broker position, all fills and remaining
   stop coverage before resuming. A DAY stop expires, and gaps or outages
   can produce losses beyond the nominal risk.
3. **Scheduling and persistence.** External dispatch, GitHub runners,
   yfinance, broker access and optional alert delivery remain dependencies.
   The external cron configuration and secret values were not inspected.
   A failed push can leave newer information only in the session artifact.
   The watchdog cannot recover during a platform-wide interruption.
4. **Strategy selection.** Only seven executed trades have setup scores.
   Keep collecting fresh point-in-time data, compare each fixed challenger
   on the same completed sessions and report cost sensitivity, drawdown and
   decision agreement before any parameter change. Avoid selecting a winner
   using the same historical period again. Live capital remains unsupported.

The verification suite exercises the paper order lifecycle, late responses,
partial fills, disabled exits, corrupt state, missing candles, shortened
sessions, the monitoring gap and Git publication failure. Historical ledger
rows and diagnostics were left unchanged.
