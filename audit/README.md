# Strategy audit (read-only)

This directory is deliberately separate from the Alpaca trading workflow. Running
the audit **does not submit orders, cancel orders, or edit trading parameters**.

## Data and reproducibility

- Completed trades: data/logs/broker/alpaca_paper_exit_log.csv (actual fills).
- Replay market data: Alpaca's historical **SIP** 5-minute candles (not IEX-only).
- Original live strategy data: yfinance. Historical SIP bars can differ, so the
  replay's original-rule **fidelity must be reported before** judging alternatives.
- Historical warmup: 14 calendar days of regular-hours bars for EMA indicators.
- Historical entries: fixed to the recorded Alpaca entry fill price and timestamp.
- Effective stop and target: preserve original distances around actual entry fill.
- A partially held bar contributes its close and momentum only. Pre-fill extremes are ignored.
- Time exits use the exchange close minus five minutes. Other exits check the
  protective stop, target, two closes below VWAP and one EMA9<EMA20 failure.
- Exploratory alternatives: **one** or **three** closes below VWAP, or **two**
  consecutive EMA9<EMA20 failures. The other rules stay unchanged.
- Next-bar-open modeled exits after a completed signal, with a **hypothetical
  5 bps exit cost** (not a measured execution cost). Stops assume conservative
  gap-through pricing and stop-first priority if both stop/target are touched.
- The one-trade-per-day entry list is held fixed; this does NOT test alternative
  entry signals, missed entries, dynamic sizing, commissions, or broker order
  timing. It is *not* a full backtest of a new strategy.

## Run

Without API keys, for the actual-fill ledger assessment:

    python -m audit.replay --no-market --output audit_outputs

With ALPACA_API_KEY / ALPACA_SECRET_KEY provided:

    python -m audit.replay --output audit_outputs

The program writes summary.json and, when historical data are available,
replay_trades.json. It also prints a machine-readable AUDIT_SUMMARY_JSON line.
There is a separate manual or branch-triggered GitHub Actions workflow,
Strategy Audit (Read Only). It has no trade submission environment variables,
and has contents:read permission.

## Interpretation protocol

1. **Never compare alternative P/L directly to actual trade P/L.** Compare
   alternatives against the reconstructed baseline on **identical** bars and
   with identical execution-cost assumptions.
2. Compare reconstructed baseline exit **reason** and timing with live Alpaca
   trades. Divergences can reflect feed differences, missing monitoring periods,
   market movement, and execution latency. If fidelity is poor, the variant
   results are only exploratory and should not guide changes.
3. Inspect each changed trade for outliers and event-specific market conditions.
4. Do not optimize by choosing the largest in-sample P/L. Conduct separate
   walk-forward / out-of-sample tests with more market sessions and a
   non-overlapping validation window before recommending a parameter change.
5. Run an independent scanner-entry audit before proposing score filters.
   Historic accepted trades alone cannot tell whether an alternate score
   threshold would have replaced a trade with a different candidate.
6. Keep existing paper strategy and broker protection unchanged through audit.

## Known limitations

The default consolidated SIP bar history is an excellent diagnostic but not
a point-in-time snapshot of the original yfinance feed. Intrabar stop/target
ordering, spread, slippage, bid/ask depth, and schedule interruptions cannot be
recovered from 5-minute candles alone. Stop fills in the replay are modeled,
not actual Alpaca broker stop fills. Report missing/incomplete days as errors
rather than inventing data.

## New forward diagnostics and checks

Each regular entry evaluation now produces a single durable, credential-free
`entry` event and each position-monitor cycle produces a `monitor` event
at `data/logs/diagnostics/YYYY-MM-DD.jsonl`. Candidate records preserve
their score, passed/failed conditions, data timestamp and freshness status.
No-signal days are classified with:

    python -m audit.entry_coverage --output audit_outputs/entry_coverage.json

A day is counted as a *complete observed no-signal day* only when all expected
five-minute decision slots are represented, SPY context aligns, and candidates
are not missing or stale. Recorded qualified but unfilled signals are flagged
for review, not labeled automatically as missed trades. Before the deployment
of durable logging, coverage is unknown.

To inspect actual paper broker positions and orders **without modifying them**,
run the `Paper Broker Reconciliation` GitHub workflow manually, or read its
after-market artifacts. The job uses read endpoints and never sets submission
enable switches. It checks the latest tracked protective stop against its
actual Alpaca order status and flags unexpected resting strategy orders.

Independent GitHub cron watchdog checks for a stale monitor heartbeat while
the repository says a strategy position is open; it reports failures through
GitHub Actions and, optionally, the configured Discord webhook. It is not
guaranteed real-time protection if GitHub scheduling itself is delayed.

Historical trade score coverage is reported explicitly by `audit.replay`
rather than retroactively imputing values. The SIP replay additionally
reports reason/timing mismatches, paired wins/losses on variant outcomes, and
evaluated-candle-to-fill differences without labeling those differences
pure slippage. **These diagnostics do not authorize strategy tuning.**


## Chronological entry-policy comparison

The [December 19 audit](reports/2026-12-19-system-audit.md) describes the
fixed comparison and the difference between paper fills and modeled results.
Use a local directory containing the Alpaca calendar array in `calendar.json`
with `date`, `open`, and `close` fields. Put regular-session, headerless
five-minute CSV exports in the same directory. Column order is timestamp
(UTC or offset-aware), symbol, open, high, low, close, volume. Include at
least four completed exchange sessions before the first session tested.
The directory must contain only the intended CSV files. Do not commit
market-data exports or account credentials.

    python -m audit.policy_study --directory /path/to/bars --start 2026-01-02 --end 2026-12-18 --split 2026-07-30

The command reports independent scenarios of 0, 2 and 5 basis points per
side. The control and three challenger policies share the same market data.
All policies exclude a session when the panel or warmup is incomplete.
The output in `audit_outputs/chronological.json` contains the simulated
trades, no-signal sessions, excluded dates and period summaries. The command
does not download data or place orders.

## Intraday strategy trial

See the [745-session study and forward protocol](reports/2026-12-19-strategy-trial.md).
Use the regular-session CSV and calendar format above with **raw** prices,
four warmup sessions, and one copy of each bar. The offline run handles
the NVDA split across the relevant 2024 warmup. Check for additional splits
before using the offline raw-price mode outside the study dates.

    python -m audit.strategy_trial --directory /path/to/bars --start 2024-01-02 --end 2026-12-18

The read-only weekday workflow runs the following command with the existing
Alpaca market-data and calendar credentials.

    python -m audit.strategy_trial --forward

The first 60 completed exchange dates from December 21, 2026 are fixed.
The summary compares two versus one close below VWAP using the same entries.
The full artifact in `audit_outputs/strategy_trial.json` scores all six
alternatives and reports the separate signal observations from the paper
monitor. A missing observation is never counted as agreement. The weekly
ledger replay adds `vwap1` beside the original exit and the two other exit
variants. The strategy trial has no submission switches or promotion path.

## Opening-hour entries

The [results](reports/2026-12-19-opening-hour-results.md) cover both periods,
including annual results, costs, exclusions and the matched SPY comparison.
The [study protocol](reports/2026-12-19-opening-hour-protocol.md) fixes a
two-percentage-point overnight shortfall versus SPY before evaluating
2020–2023. The development period starts in 2024. All entries in this
study are simulations and have no path to submit orders.

    python -m audit.opening_hour_study --directory /path/to/bars

Use the calendar and headerless CSV format above. Supply December 17, 2019
through December 18, 2026, including ten prior sessions for the first decision.
Use raw five-minute SIP bars for the eight watchlist symbols, with historical
FB labeled META. Exclude premarket, postmarket and the bar labeled at the
exchange close. Provide one row per symbol per five-minute slot. Each
window adjusts earlier observations only for splits already effective on
the decision date. Do not supply already adjusted prices in this mode.

The report in `audit_outputs/opening_hour.json` includes session-level
selections, scenarios, the old strategy on the same eligible dates, the
fixed checks and summary statistics. Missing data exclude the whole date
and any affected warmups. The benchmark enters SPY only on signal dates.
The old strategy uses its own entries and four prior sessions for indicators.
The separate price comparison measures gross change to the planned closing
time, even when a simulated stop closed a position earlier. It cannot trigger
a trade. Keep the inputs and detailed output local, since they include market data.
