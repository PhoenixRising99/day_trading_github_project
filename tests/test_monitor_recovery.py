import unittest
from unittest.mock import MagicMock, patch
import alpaca_paper_position_monitor as monitor
from daytrading.health_watchdog import should_recover, incident_key
from audit.entry_coverage import summarize_coverage


class MonitorRecoveryTests(unittest.TestCase):
    def test_recovery_blocked_when_any_active_session(self):
        for status in ("queued", "in_progress", "waiting", "requested", "pending"):
            self.assertFalse(should_recover([{"status": status}]))
        self.assertTrue(should_recover([{"status": "completed"}]))

    def test_incident_key_deduplicates_until_hour_or_new_heartbeat(self):
        state = {"symbol": "META", "signal_date": "2026-12-01"}
        beat = {"id": "previous"}
        self.assertEqual(incident_key(state, beat, 27), incident_key(state, beat, 57))
        self.assertNotEqual(incident_key(state, beat, 27), incident_key(state, beat, 87))
        self.assertNotEqual(incident_key(state, beat, 27), incident_key(state, {"id":"new"}, 27))

    def test_filled_exit_with_lost_intent_reconciles_without_another_sell(self):
        broker = MagicMock()
        state = {"status": "open", "symbol": "META", "signal_date": "2026-12-01",
                 "qty": 0.036962, "protective_stop_order_id": "stop"}
        broker.open_positions.return_value = []
        broker.get_order_by_client_order_id.return_value = {
            "symbol": "META", "side": "sell", "status": "filled",
            "filled_qty": "0.036962", "filled_avg_price": "650"}
        broker.get_order_snapshot.return_value = {"id": "stop", "status": "canceled"}
        with (
            patch.object(monitor.AlpacaPaperBroker, "from_env", return_value=broker),
            patch.object(monitor, "load_open_position_state", return_value=state),
            patch.object(monitor, "save_open_position_state"),
            patch.object(monitor, "_record_closed_state") as close,
            patch.object(monitor, "_write_and_return", side_effect=lambda _n, value, _t: value),
        ):
            result = monitor.run_position_monitor(period="5d", confirm="test")
        self.assertEqual(result["reason"], "previous_exit_filled")
        self.assertEqual(close.call_args.kwargs["reason"], "recovered_unpublished_exit")
        broker.submit_market_sell.assert_not_called()

    def test_calendar_omits_holiday_and_incomplete_current_session(self):
        events = [{"kind":"entry", "timestamp_et":"2026-11-26T10:15:00-05:00",
                   "outcome":"no_active_signal"}]
        result = summarize_coverage(events, ["2026-11-27"])
        self.assertEqual(result["records_outside_completed_calendar_sessions"], ["2026-11-26"])
        self.assertEqual(result["missing_entire_sessions"], ["2026-11-27"])
        self.assertEqual(result["days_with_entry_records"], 0)


if __name__ == "__main__":
    unittest.main()
