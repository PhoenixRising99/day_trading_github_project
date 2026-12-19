"""Deterministic cost, coverage and replay tests. No remote data."""
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from audit.entry_coverage import monitoring_gaps, summarize_coverage
from audit.policy_study import study
from audit.replay import load_ledger, replay_trade, risk_summary
from audit.shadow import attach_observed_entries, run_session
from audit.shadow_archive import download_snapshots
from daytrading.diagnostics import write_event
from daytrading.indicators import add_indicators
from daytrading.paper import _latest_completed_rows
from daytrading.config import CONFIG
from test_entry_coverage import event
from test_research_reliability import DAY, ET, complete_frame
from test_strategy_audit import sample_data, sample_trade


class AuditIntegrity(TestCase):
    def test_realized_cost_stress_uses_both_sides_in_chronological_order(self):
        frame = pd.DataFrame({"qty": [1, 1, 1, 1], "entry_fill_price": [100] * 4,
                              "exit_fill_price": [99, 98, 105, 99], "realized_pnl": [-1, -2, 5, -1]})
        result = risk_summary(frame)
        self.assertEqual(result["longest_losing_streak"], 2)
        self.assertEqual(result["max_closed_trade_drawdown"], 3)
        self.assertEqual(result["pnl_without_best_trade"], -4)
        self.assertAlmostEqual(result["pnl_after_extra_cost_bps_per_side"]["5"], 1 - 801 * 0.0005)

    def test_duplicate_or_invalid_filled_rows_cannot_inflate_pnl(self):
        row = dict(sample_trade(), symbol="SPY", closed_at_et="2026-11-06T11:00:00-05:00",
                   order_status="filled", exit_reason="stop_loss", exit_fill_price=98., realized_pnl=-2)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.csv"
            for rows in ([row, row], [dict(row, realized_pnl=2)], [dict(row, exit_fill_price=None)]):
                pd.DataFrame(rows).to_csv(path, index=False)
                with self.assertRaises(ValueError):
                    load_ledger(path)
            pd.DataFrame([row, dict(row, order_status="", realized_pnl=None)]).to_csv(path, index=False)
            self.assertEqual(load_ledger(path).attrs["excluded_rows"], 1)

    def test_monitoring_gap_including_close_is_reported(self):
        now = datetime(2026, 12, 1, 17, 33, tzinfo=timezone.utc)
        state = {"status": "open", "signal_date": "2026-12-01", "symbol": "META"}
        with TemporaryDirectory() as tmp:
            options = {"directory": Path(tmp), "send_alert": False}
            a = write_event("monitor", {}, state=state, now=now, **options)
            b = write_event("monitor", {"action": "closed_position"}, state=dict(state, status="closed"),
                            now=now + timedelta(minutes=148), **options)
            self.assertEqual(b["monitoring_gap_minutes"], 148)
            b.pop("monitoring_gap_minutes")
            self.assertEqual(monitoring_gaps([a, b])[0]["minutes"], 148)

    def test_missing_scan_rows_or_late_duplicate_prevent_no_signal_certification(self):
        events = [event(m) for m in range(15, 60, 5)]
        events[0]["scan_summary"] = []
        self.assertEqual(summarize_coverage(events)["days_unverified"], 1)
        events[0] = event(15)
        events[1]["market_data_alignment"]["expected_data_timestamp"] = "2026-11-16T10:10:00-05:00"
        self.assertEqual(summarize_coverage(events)["days"][0]["missing_slots"], ["10:20"])

    def test_calendar_early_close_uses_cutoff_and_next_bar_execution_time(self):
        bars = sample_data().iloc[:42].copy()
        bars["vwap"] = 98
        early_close = "2026-11-06T13:00:00-05:00"
        outcome = replay_trade(sample_trade(), bars, close=early_close)
        self.assertEqual(outcome["reason"], "end_of_day")
        self.assertEqual(outcome["trigger_bar"][11:16], "12:50")
        self.assertEqual(outcome["modeled_exit_at"][11:16], "12:55")
        with self.assertRaises(ValueError):
            replay_trade(sample_trade(), bars.drop(index=12), close=early_close)

    def test_missing_spy_and_future_only_frames_cannot_signal(self):
        raw = complete_frame().loc[lambda f: f.symbol.eq("AAPL")]
        data = add_indicators(raw[["timestamp", "symbol", "open", "high", "low", "close", "volume"]])
        self.assertFalse(data.market_filter_ok.any())
        data["timestamp"] = pd.Timestamp.now(tz=CONFIG.timezone) + pd.Timedelta(days=1)
        self.assertTrue(_latest_completed_rows(data, CONFIG).empty)

    def test_shadow_excludes_duplicates_and_applies_costs(self):
        frame = complete_frame()
        close = datetime.combine(DAY, datetime.min.time(), ET).replace(hour=16)
        a = run_session(frame, DAY, close, cost_bps=0)
        b = run_session(frame, DAY, close)
        self.assertGreater(a["policies"]["A_control"]["modeled_pnl"], b["policies"]["A_control"]["modeled_pnl"])
        self.assertEqual(run_session(pd.concat([frame, frame.iloc[:1]]), DAY, close)["status"], "duplicate_bars")
        observed = [{"kind": "entry", "outcome": "entry_filled", "timestamp_et": str(DAY) + "T10:20:55-05:00",
                     "selected_signal": {"symbol": "MSFT", "data_timestamp": str(DAY) + "T10:15:00-05:00"}}]
        self.assertEqual(attach_observed_entries([a], observed)["same_symbol_and_bar"], 1)

    def test_study_missing_warmup_is_excluded_even_when_test_day_complete(self):
        data = complete_frame()
        cal = [{"date": str(DAY), "open": str(DAY) + "T09:30:00", "close": str(DAY) + "T16:00:00"}]
        self.assertEqual(study(data, cal, start=DAY, end=DAY)[5][0]["status"], "missing_session_or_warmup")

    def test_archive_budget_prioritizes_distinct_morning_sessions(self):
        def item(run_id, day, size):
            return {"created_at": day, "name": f"alpaca-paper-trading-session-{run_id}-1",
                    "size_in_bytes": size, "workflow_run": {"head_branch": "main", "id": run_id}}
        payload = {"artifacts": [item(3, "2026-12-17", 10), item(2, "2026-12-17", 4000),
                                 item(1, "2026-12-16", 2000)]}
        with (TemporaryDirectory() as tmp, patch.dict("os.environ", {"GITHUB_REPOSITORY": "sample/repo"}),
              patch("audit.shadow_archive.MAX_RUNS", 2),
              patch("audit.shadow_archive.subprocess.check_output", return_value=json.dumps(payload)),
              patch("audit.shadow_archive.subprocess.run") as fetch):
            fetch.return_value.returncode = 0
            _, info = download_snapshots([date(2026, 12, 16), date(2026, 12, 17)], Path(tmp))
            self.assertEqual(info["runs_requested"], 2)
            self.assertEqual([v.args[0][3] for v in fetch.call_args_list], ["2", "1"])
