# Day-Trading Research / Alpaca Paper Execution

This repository runs a **paper-only** implementation of the frozen V9/V10/V11
morning VWAP-hold strategy. Alpaca paper trading is the canonical forward-test
execution record.

## Opening-hour research

The [historical comparison](audit/reports/2026-12-19-opening-hour-results.md)
covers the overnight recovery rule and three other first-hour entries.
The recovery rule failed two of four checks on separate history and
stays out of the paper trader. See the [offline instructions](audit/README.md#opening-hour-entries)
to reproduce the study.

## December 19 strategy review

The [745-session study and forward trial](audit/reports/2026-12-19-strategy-trial.md)
compare six alternatives with the current entry and exit rules. The primary
alternative exits on the first completed close below VWAP. The monitor logs
disagreements, the weekday research job scores the first 60 exchange sessions
from December 21, 2026, and the weekly replay compares exits on recorded
paper entries. Only the original strategy controls paper orders.

## December 19 system audit

See the [system audit and 243-session policy comparison](audit/reports/2026-12-19-system-audit.md).
The paper allocation, one-position and one-trade limits, watchlist and
signal thresholds remain unchanged. Orders now request at most $24 by
notional value. Protective and closing orders use actual fractional fills
through nine decimal places. A broker-confirmed exit is required before
recording a completed trade. The new checks also report monitoring gaps
when the next cycle closes a position.

## Safety boundary

- Alpaca is always initialized with `paper=True`.
- Live trading is intentionally unsupported.
- Entries and exits require explicit paper-order enable switches.
- Maximum research position value is derived from the $120 research account and
  20% position cap (currently $24).
- Maximum one strategy trade per day.
- Maximum one tracked open strategy position.
- The trader requests a fractional DAY stop after each fill and verifies protection during monitoring.
- Software logic still handles take-profit, VWAP/EMA exits, and end-of-day exits.
- Broker state is reconciled on every trading-session cycle.

Required GitHub secrets:

```text
ALPACA_API_KEY
ALPACA_SECRET_KEY
ALPACA_PAPER_ENTRY_SUBMISSION_ENABLED=true
ALPACA_PAPER_EXIT_SUBMISSION_ENABLED=true
```

The legacy `ALPACA_PAPER_ORDER_SUBMISSION_ENABLED` switch remains supported as
a fallback.

## Frozen strategy

Current research configuration:

- Watchlist: `SPY, QQQ, AAPL, MSFT, NVDA, AMZN, GOOGL, META`
- Candle interval: 5 minutes
- Entry window: 10:15-10:59 AM America/New_York
- Minimum setup score: 12/14
- Long-only VWAP-hold continuation
- One trade per day
- No shorting, options, or margin strategy logic
- Entry strategy parameters remain frozen while the forward sample accumulates

See `daytrading/config.py` and `daytrading/strategy.py` for the exact rules.

## Active execution architecture

### `.github/workflows/alpaca_paper_trading_session.yml`

The primary paper-execution workflow. Scheduling is externally dispatched by
cron-job.org with `session_mode=true` because GitHub's native scheduled starts
were too inconsistent for the entry window.

Each cycle:

1. Pulls current repository state.
2. Runs an entry check only during 10:15-10:59 AM ET.
3. Reconciles the tracked position against Alpaca.
4. Repairs broker-side stop protection if needed.
5. Evaluates exits using completed 5-minute candles only.
6. Uses Alpaca's market clock for the five-minutes-before-close flattening rule.
7. Commits broker state and the completed-trade ledger when either changes.

State persistence failures are fatal; the workflow no longer silently ignores a
failed push.

### `alpaca_paper_strategy_entry_job.py`

- Verifies that the full watchlist and SPY context have complete, aligned current-session bars.
- Retries temporarily stale yfinance snapshots.
- Checks repository state **and Alpaca order history** to enforce one trade/day.
- Waits for the entry market order result.
- Re-centers the strategy's stop/target distances around the actual fill.
- Submits a fractional Alpaca DAY stop order after the fill.
- Persists the filled position and protection metadata.

### `alpaca_paper_position_monitor.py`

- Reconciles local state against Alpaca every cycle.
- Detects a filled broker-side protective stop.
- Repairs missing/expired protective stops.
- Rejects stale completed-bar data for software exits.
- Cancels the protective stop before a discretionary market exit to avoid an
  accidental oversell.
- Re-protects residual shares after a partial exit.
- Detects stale overnight strategy positions.
- Uses Alpaca's exchange clock so early-close days do not rely on a hard-coded
  4:00 PM close.
- Will only auto-recover an orphaned broker position when a very recent
  `paper-entry-...` order proves that this strategy created it; unrelated
  manual paper positions are left alone.

## Canonical forward-test records

Current broker state:

```text
data/logs/broker/alpaca_open_position_state.json
```

Completed Alpaca paper trades:

```text
data/logs/broker/alpaca_paper_exit_log.csv
```

The exit log uses actual Alpaca fills and is the canonical completed-trade
ledger.

The old CSV simulator remains available only as a **manual diagnostic**:

```text
.github/workflows/paper_scan.yml
data/logs/paper_trading/paper_trade_journal.csv
```

It is intentionally no longer scheduled because an independently fetched
yfinance simulation can diverge from actual Alpaca execution and should not be
treated as a second source of truth.

## Market data

Strategy calculations use yfinance. It is free research data and can be stale,
incomplete, or rate-limited. Entry execution therefore requires exact
candidate/SPY timestamp alignment. Exit logic ignores stale completed-bar data;
the resting Alpaca stop remains the downside fail-safe while software data is
unavailable.

## Continuous checks

`.github/workflows/ci.yml` runs on main, pull requests, and ChatGPT hardening
branches. It:

- installs the pinned dependency ranges,
- compiles the Python sources,
- imports the critical execution modules,
- checks key frozen strategy invariants.

## Historical files

Files such as `PATCH_NOTES.md`, `COMPLETED_BAR_PATCH_NOTES.md`,
`APPLY_PATCH.md`, and `ALPACA_FRACTIONAL_BRACKET_FIX_NOTES.md` document
earlier migration stages. They are historical context; this README describes
the current architecture.

## Paper observability and independent health checks

Durable, **redacted** scanner and position-monitor decisions are stored in
`data/logs/diagnostics/YYYY-MM-DD.jsonl`. The main workflow commits new
records alongside trading state after each cycle. Each entry evaluation records
setup scores, passed/failed criteria, candidate alignment and explicit reasons
for no signal, blocked orders and unfilled orders. Every monitor cycle records
its action, protective-stop status and available candle/exit timestamps.

For recent trades, the canonical exit ledger additionally includes
`setup_score`, `setup_max_score`, `entry_features_json`,
`entry_alignment_json` and execution timestamps. **Older trades are not
backfilled or misclassified as having zero scores.**

Additional read-only workflows:

- `Paper Trading Health Watchdog`: best-effort UTC-cron heartbeat check while
  the repository tracks an open position; also watches unsuccessful broker and
  trading workflow completions, including startup failures.
- `Paper Broker Reconciliation`: after-close and manual inspection of actual
  Alpaca paper positions, open strategy orders and protective-stop final
  status, without submitting or canceling orders.
- `Strategy Audit (Read Only)`: weekly/manually recomputes executed trade
  metrics, SIP-bar historical replay and scanner-coverage diagnostics.
- `python -m audit.entry_coverage`: classifies zero-trade days as **verified**
  only when all nine expected five-minute evaluations are observed and aligned.
  Missing cycle data remain *unverified*, never reported as zero signals.

Warnings appear in Actions; configure the optional `DISCORD_WEBHOOK_URL`
GitHub secret to also receive alerts for gaps, blocked exits and failed runs.
GitHub's native scheduled workflows can be delayed, so these checks are
**best-effort diagnostics, not an exchange-grade real-time monitor**. The
broker-side protective stop remains the downside fallback and the existing
cron-job.org dispatch should remain as a backup until real-session handoff
is confirmed. The successor dispatch requires `actions: write` permission
on the trading workflow's GitHub token.

The observability layer does not read or output API credentials. Never commit
secrets to the diagnostics records.

## Current research goal

The initial 30-trade audit is documented in
`audit/reports/2026-11-16-initial-audit.md`. The original historical SIP
reconstruction was insufficiently faithful to select strategy variants, so
there is no change to V9/V10/V11 setup or exit parameters. Continue collecting
paper-only evidence with full setup scores, independent broker reconciliation,
and execution-latency diagnostics. Reconsider strategy changes only using a
separate, larger and non-overlapping validation sample.


## Reliability and shadow research (November 24, 2026)

- Broker reads retry transient connection, timeout, HTTP 429 and server
  errors a bounded number of times. An unavailable or potentially truncated
  order query raises an error; only a confirmed 404 on a client-order lookup
  means not found. Order submissions are not blindly retried.
- A failed cycle is reported and the next cycle attempts normal
  reconciliation. Transient publication failure retains the runner's local
  committed state and disables new entries; the monitor continues reconciling
  known positions. Publication retries use 5/15/30-second backoff. Conflicting
  remote trading-state changes or local persistence failures stop the session;
  no force-push is used. Unresolved sells and terminal partial fills require attention.
- Exit intent is stored before a sell submission, enabling reconciliation
  if the request was accepted but its response was lost.
- The weekly coverage audit uses Alpaca's exchange calendar starting
  November 17, 2026. Missing entire sessions are distinct from no-signal
  days; weekends, holidays and sessions not yet completed are not expected.
- The paper trading session archives compressed full indicator/OHLCV input
  frames (including warmup) for entry scans and open-position monitoring.
  These files are in the trading-session artifacts, retained for 90 days
  subject to repository limits; they are not committed to the Git history.
- Shadow Strategy Research (Read Only) runs after market close, comparing
  control, mandatory volume confirmation, minimum score 13, minimum score
  14. Each policy has an independent one-trade-per-day simulation with the
  same bars, ranking, exit rules, position sizing and modeled 5 bps each
  way. It starts its prospective evaluation window on November 24, 2026.
  It is a daily retrospective yfinance replay, not real-time shadow
  observation: later historical corrections and modeled fills may differ
  from the original snapshots. Incomplete sessions are excluded, not
  classified as no signals. No orders are placed. Reports are downloadable
  from the shadow research Actions artifacts (90 days); download/archive
  reports periodically, since yfinance intraday history is limited.

### External watchdog setup (requires cron-job.org account access)

Keep the existing morning and afternoon trading dispatches. Add a **separate**
cron-job.org HTTP POST job for:

    https://api.github.com/repos/PhoenixRising99/day_trading_github_project/actions/workflows/paper_health_watchdog.yml/dispatches

Use the same existing GitHub Actions dispatch authentication and JSON headers
as the trading dispatches; request body:

    {"ref":"main"}

Schedule every 15 minutes on weekdays during 09:30–16:00 America/New_York
(or use 09:00–16:59 to accommodate schedule granularity). Do not paste tokens
into GitHub files, chat or logs. Test once and check HTTP 204 and the new
Paper Trading Health Watchdog run in Actions. GitHub's native schedule remains
a fallback; external dispatch reduces cron delays but cannot guarantee
runner startup time. The watchdog does not submit orders.

No production strategy thresholds or position sizes were changed by these
research upgrades. The shadow comparison is exploratory; do not select
a policy solely from the in-sample result.

### December 1 monitoring incident repair

The watchdog checks for queued, requested, waiting, pending or running production trading jobs before dispatching a replacement with `recovery_mode=true` and `session_mode=true`. Recovery skips all entries and preserves paper-only execution guards. The serialized trading runner checks out current main. Repeated stale-heartbeat alerts are deduplicated by heartbeat and elapsed incident hour using a best-effort Actions cache marker; repeated incidents still emit warnings, and dispatch or cache failures remain visible. A clean run with a duplicate alert does **not** establish healthy monitoring. No protection rule or strategy threshold was changed. Keep the three existing cron-job.org schedules. If a repository conflict or a persistent platform outage prevents recovery, inspect broker orders and local session artifacts manually; no GitHub-hosted watchdog can guarantee continuity through a GitHub outage.

Shadow research can now supplement absent retrospective OHLCV bars with completed bars from archived production yfinance snapshots. It preserves existing valid historical bars, reports recovered and remaining incomplete sessions separately, caps downloads at 20 production runs, and does not use incomplete bars captured before their closing time. Supplemented results remain retrospective and cannot prove a live strategy edge.
