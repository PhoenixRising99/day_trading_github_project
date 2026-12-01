import unittest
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

    def test_calendar_omits_holiday_and_incomplete_current_session(self):
        events = [{"kind":"entry", "timestamp_et":"2026-11-26T10:15:00-05:00",
                   "outcome":"no_active_signal"}]
        result = summarize_coverage(events, ["2026-11-27"])
        self.assertEqual(result["records_outside_completed_calendar_sessions"], ["2026-11-26"])
        self.assertEqual(result["missing_entire_sessions"], ["2026-11-27"])
        self.assertEqual(result["days_with_entry_records"], 0)


if __name__ == "__main__":
    unittest.main()
