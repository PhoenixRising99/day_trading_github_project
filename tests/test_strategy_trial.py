"""Network-free checks for the forward strategy study and monitor observations."""
import json
import unittest
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd

from alpaca_paper_position_monitor import _bar_exit, _exit_comparison
from audit.alternatives import (BREAKOUT, CONFIRMED, CONTROL, FAST, NAMES, PULLBACK, RANGE, REVERSAL,
                                TRIAL_START, _simulate, compare_day, select_entries, simulate, summarize)
from audit.replay import evaluate, summarize_replay
from audit.strategy_trial import fetch_panel, forward, headline, observation, report
from daytrading.diagnostics import write_event
from test_research_reliability import DAY, ET, complete_frame
from test_strategy_audit import sample_data, sample_trade

CLOSE = datetime.combine(DAY, time(16), ET)


class StrategyComparison(unittest.TestCase):
    def setUp(self):
        self.frame = complete_frame()
        self.bars = self.frame.loc[self.frame.symbol == "MSFT"].to_dict("records")

    def test_common_entry_fills_and_slippage(self):
        day = compare_day(self.frame, DAY, CLOSE)
        self.assertEqual(day["status"], "complete")
        base = day["scenarios"]["5bp_delay0"]
        self.assertEqual(set(base), set(NAMES))
        for name in (FAST, CONFIRMED, RANGE):
            for field in ("symbol", "bar", "entry_time", "entry_price", "qty"):
                self.assertEqual(base[CONTROL][field], base[name][field])
        trade = base[CONTROL]
        self.assertEqual(trade["symbol"], "MSFT")
        self.assertEqual(trade["bar"][11:16], "10:15")
        self.assertEqual(trade["entry_time"][11:16], "10:20")
        self.assertAlmostEqual(trade["entry_price"] * trade["qty"], 24, places=6)
        self.assertAlmostEqual(trade["pnl"], (99.95 - 100.05) * trade["qty"], places=6)
        self.assertLess(trade["pnl"], day["scenarios"]["2bp_delay0"][CONTROL]["pnl"])
        self.assertEqual(day["scenarios"]["5bp_delay1"][FAST]["entry_time"][11:16], "10:25")

    def test_only_one_close_needed_and_exit_uses_following_open(self):
        self.bars[11].update(close=99.5)
        self.bars[12].update(close=99.4, open=99.6, below_vwap_2bar=True)
        self.bars[13].update(open=99.3)
        fast = _simulate(self.bars, 9, FAST, 0)
        self.assertEqual(fast["exit_reason"], "lost_vwap_1bar")
        self.assertEqual(fast["exit_price"], 99.6)
        self.assertEqual(_simulate(self.bars, 9, CONTROL, 0)["exit_price"], 99.3)
        self.assertEqual(_simulate(self.bars, 9, FAST, 0, 1)["exit_price"], 99.3)
        self.assertEqual(_simulate(self.bars, 9, CONFIRMED, 0)["exit_reason"], "end_of_day")
        self.bars[12].update(ema_9=98)
        self.assertEqual(_simulate(self.bars, 9, CONFIRMED, 0)["exit_reason"], "vwap_and_ema_failure")

    def test_protection_remains_active_during_delayed_exit(self):
        self.bars[11].update(close=99.5)
        self.bars[12].update(open=98., low=97., high=105.)
        stop = _simulate(self.bars, 9, FAST, 0, 1)
        self.assertEqual(stop["exit_reason"], "protective_stop")
        self.assertEqual(stop["exit_price"], 98.)

    def test_new_entries_use_prior_data_and_no_late_signals(self):
        early = self.frame[self.frame.timestamp.dt.time <= time(10, 15)].copy()
        ix = early.symbol.eq("MSFT")
        early.loc[ix & early.timestamp.dt.time.eq(time(10, 15)), "close"] = 101.
        early.loc[ix & early.timestamp.dt.time.eq(time(10, 10)), "close"] = 100.
        first = select_entries(early)
        self.assertEqual(first[BREAKOUT], ("MSFT", 9))
        self.assertEqual(first[PULLBACK], ("MSFT", 9))
        late = self.frame[self.frame.timestamp.dt.time > time(10, 15)].copy()
        late.loc[:, "volume_ratio"] = 100.
        self.assertEqual(select_entries(pd.concat([early, late]))[BREAKOUT], first[BREAKOUT])
        late_only = self.frame.copy()
        late_only.loc[late_only.timestamp.dt.time < time(10, 55), "market_filter_ok"] = False
        self.assertNotIn(CONTROL, select_entries(late_only))
        early["atr_14"] = .1
        self.assertNotIn(RANGE, select_entries(early))
        early.loc[early.symbol.eq("SPY") & early.timestamp.dt.time.eq(time(10, 15)), "close"] = 100.5
        for minute, price in ((5, 98.), (10, 98.2), (15, 98.4)):
            early.loc[ix & early.timestamp.dt.time.eq(time(10, minute)), ["close", "vwap_distance_atr"]] = [price, -2.]
        self.assertEqual(select_entries(early)[REVERSAL], ("MSFT", 9))
        self.assertEqual(_simulate(self.bars, 9, REVERSAL, 0)["exit_reason"], "vwap_recovered")

    def test_missing_duplicate_invalid_and_short_days(self):
        for frame in (self.frame.iloc[1:], pd.concat([self.frame, self.frame.iloc[:1]]),
                      self.frame.assign(volume=0), self.frame.assign(low=101)):
            self.assertEqual(compare_day(frame, DAY, CLOSE)["status"], "incomplete_market_data")
        subset = self.frame.loc[self.frame.timestamp.dt.hour < 13].copy()
        subset["timestamp"] = subset.timestamp.dt.tz_convert("UTC")
        outcome = compare_day(subset, DAY, CLOSE.replace(hour=13))
        self.assertEqual(outcome["scenarios"]["5bp_delay0"][CONTROL]["exit_time"][11:16], "12:55")

    def test_window_excludes_a_missing_warmup_and_never_auto_promotes(self):
        calendar = [{"date": str(DAY), "open": str(DAY) + "T09:30:00", "close": CLOSE.isoformat()}]
        excluded = simulate(self.frame, calendar, DAY, DAY, raw_prices=True)
        self.assertEqual(report(excluded, [], prospective=True)["status"], "incomplete_market_data")
        complete = compare_day(self.frame, DAY, CLOSE)
        days = [dict(complete, date=str(DAY + timedelta(days=i))) for i in range(60)]
        result = report(days, [], prospective=True)
        self.assertEqual(result["status"], "review_due")
        self.assertFalse(result["automatic_promotion"])
        self.assertFalse(result["review_checks"]["net_positive"])
        self.assertIn("Failed checks", headline(result))
        self.assertIn("60 of 60", headline(result))
        self.assertEqual(summarize(days)["scenarios"]["5bp_delay0"][FAST]["paired_delta_block_interval_95"], [0, 0])
        json.dumps(result, allow_nan=False)

    def test_read_only_sip_request_excludes_extended_hours_and_other_dates(self):
        client = MagicMock()
        client.get_stock_bars.return_value = SimpleNamespace(df=self.frame.set_index(["symbol", "timestamp"]))
        calendar = [{"date": str(DAY), "open": CLOSE.replace(hour=9, minute=30).isoformat(),
                     "close": CLOSE.replace(hour=13).isoformat()}]
        data = fetch_panel(client, calendar)
        self.assertEqual(data.timestamp.max().time(), time(12, 55))
        request = client.get_stock_bars.call_args.args[0]
        self.assertEqual(request.feed.value, "sip")
        self.assertEqual(request.adjustment.value, "split")
        self.assertEqual(client.method_calls[0][0], "get_stock_bars")

    def test_forward_fixed_dates_with_no_lookahead(self):
        with patch("audit.strategy_trial.completed_sessions") as cal:
            self.assertEqual(forward(TRIAL_START - timedelta(days=1)), ([], []))
            cal.assert_not_called()
            cal.return_value = {}
            self.assertEqual(forward(TRIAL_START), ([], []))

    def test_matched_ledger_replay_shares_the_entry_and_exit_cost(self):
        trade = dict(sample_trade(), symbol="AAPL", closed_at_et="2026-11-06T10:50:01-05:00",
                     realized_pnl=0., exit_reason="lost_vwap_2bar")
        with patch("audit.replay.fetch_session_bars", return_value=sample_data()) as read:
            rows, errors = evaluate(pd.DataFrame([trade]), None, None)
        read.assert_called_once()
        self.assertFalse(errors)
        self.assertEqual(rows[0]["vwap1"]["trigger_bar"][11:16], "10:40")
        self.assertEqual(rows[0]["baseline"]["trigger_bar"][11:16], "10:45")
        self.assertIn("one_bar_vwap", summarize_replay(rows, errors)["counterfactual_impact"])


class MonitorObservations(unittest.TestCase):
    def setUp(self):
        self.trade = dict(signal_date=str(DAY), symbol="MSFT", entry_order_filled_at="2026-11-23T15:20:30Z",
                          exit_decision_at_et="2026-11-23T10:35:40-05:00", exit_reason="lost_vwap_2bar",
                          evaluated_bar="2026-11-23T10:30:00-05:00")
        self.state = dict(status="open", signal_date=str(DAY), symbol="MSFT",
                          entry_filled_at=self.trade["entry_order_filled_at"])
        self.bar = dict(timestamp=pd.Timestamp("2026-11-23T10:20:00-05:00"),
                        low=99., high=101., close=99.5, vwap=100., ema_9=101., ema_20=100.)

    def sample(self, minute, lost):
        bar = dict(self.bar, timestamp=self.bar["timestamp"].replace(minute=minute),
                   close=99.5 if lost else 100.5)
        item = _exit_comparison(bar, self.state, stale=False)
        payload = {"evaluated_bar": str(bar["timestamp"]), "expected_bar": str(bar["timestamp"]),
                   "reason": "no_exit_condition_met", "exit_comparison": dict(item, extra="omit")}
        with TemporaryDirectory() as tmp:
            return write_event("monitor", payload, directory=Path(tmp), send_alert=False, state=self.state,
                               now=bar["timestamp"].to_pydatetime() + timedelta(minutes=5, seconds=30))

    def test_earlier_exit_never_changes_order_signal_or_uses_partial_future_close(self):
        self.assertIsNone(_bar_exit(self.bar, self.state))
        self.assertTrue(_exit_comparison(self.bar, self.state, stale=False)["first_vwap_loss"])
        self.assertIsNone(_exit_comparison(self.bar, self.state, stale=True))
        for change in ({"timestamp": self.bar["timestamp"] - timedelta(minutes=5)},
                       {"vwap": float("nan")}, {"close": 0}):
            self.assertIsNone(_exit_comparison(dict(self.bar, **change), self.state, stale=False))

    def test_first_valid_observed_crossing_only(self):
        a, b = self.sample(20, False), self.sample(25, True)
        self.assertNotIn("extra", a["exit_comparison"])
        result = observation(self.trade, [b, b, a])
        self.assertEqual(result["status"], "earlier_exit")
        self.assertEqual(result["first_observed"]["trigger_bar"][11:16], "10:25")
        self.assertEqual(observation(self.trade, [a, self.sample(25, False)])["status"], "same_decision")
        self.assertEqual(observation(self.trade, [b])["status"], "incomplete")
        self.assertEqual(observation(self.trade, [dict(a, symbol="SPY"), b])["status"], "incomplete")
        self.assertEqual(observation(self.trade, [dict(a, expected_bar=None), b])["status"], "incomplete")
        self.assertEqual(observation(dict(self.trade, exit_reason="stop_loss_broker"), [b])["status"],
                         "unverified_timing_or_stop")
