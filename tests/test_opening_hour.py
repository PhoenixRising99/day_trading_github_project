"""Offline tests for the predeclared opening-hour study."""
import json
import unittest

import numpy as np
import pandas as pd

from audit.opening_hour import (DOWN, GAP, RECOVERY, SCENARIOS, STOCKS, UP, VOLUME,
                                choose, execute, metrics, study)
from audit.opening_hour_study import (concentration, daily_returns, intervals, paired_days, period,
                                      price_diagnostic, report)
from audit.policy_study import SPLITS, adjust_raw_window
from daytrading.config import CONFIG, WATCHLIST


def panel():
    """Ten synthetic prior sessions and one short session, in shuffled order."""
    calendar, rows = [], []
    dates = pd.bdate_range(end="2020-08-31", periods=11, tz=CONFIG.timezone)
    for d in dates:
        start = d.replace(hour=9, minute=30)
        close = d.replace(hour=13 if d == dates[-1] else 16)
        calendar.append({"date": str(d.date()), "open": start.isoformat(), "close": close.isoformat()})
        for i, t in enumerate(pd.date_range(start, close, freq="5min", inclusive="left")):
            for s in WATCHLIST:
                price, volume = 100., 100
                if s == "AAPL":
                    if d != dates[-1]:  # 4:1 split effective on the test date
                        price, volume = 400., 25
                    else:
                        price = 97. if i == 0 else 98. if i < 12 else 99.
                rows.append((t, s, price, price + .1, price - .1, price, volume))
    frame = pd.DataFrame(rows, columns="timestamp symbol open high low close volume".split())
    return frame.sample(frac=1, random_state=71), calendar, dates[-1].date()


def feature_set():
    return {name: dict(hour_return=0., overnight=0., since_prior=0.,
                       relative_volume=1., above_first_15=False) for name in WATCHLIST}


class Selection(unittest.TestCase):
    def test_gap_relative_to_spy_and_ties(self):
        f = feature_set()
        f["SPY"]["overnight"] = -.01
        for s in ("AAPL", "AMZN"):
            f[s].update(hour_return=.005, overnight=-.03, since_prior=-.025)
        self.assertEqual(choose(f)[GAP], "AAPL")
        f["SPY"]["overnight"] = -.011
        self.assertNotIn(RECOVERY, choose(f))
        self.assertEqual(choose(f)["gap_recovery_150bp"], "AAPL")
        f["AMZN"]["overnight"] = -.034
        self.assertEqual(choose(f)[RECOVERY], "AMZN")
        self.assertNotIn("gap_recovery_250bp", choose(f))
        f["AMZN"]["since_prior"] = 0.
        self.assertNotIn(RECOVERY, choose(f))

    def test_requires_positive_hour_strictly_beating_spy(self):
        f = feature_set()
        f["NVDA"].update(overnight=-.02, since_prior=-.02)
        f["SPY"]["hour_return"] = -.01
        self.assertNotIn(RECOVERY, choose(f))
        f["SPY"]["hour_return"] = f["NVDA"]["hour_return"] = .01
        self.assertNotIn(RECOVERY, choose(f))
        f["NVDA"]["hour_return"] = .011
        self.assertEqual(choose(f)[RECOVERY], "NVDA")

    def test_independent_breakout_and_breadth_rules(self):
        f = feature_set()
        for name in ("SPY", "QQQ", *STOCKS[:5]):
            f[name].update(hour_return=.005, since_prior=.01)
        f["MSFT"].update(hour_return=.01, relative_volume=1.5, above_first_15=True)
        self.assertEqual(choose(f), {VOLUME: "MSFT", UP: "QQQ"})
        for name in f:
            f[name]["since_prior"] = -.01
        f["MSFT"]["relative_volume"] = 1.49
        self.assertEqual(choose(f), {DOWN: "QQQ"})


class Simulation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frame, cls.calendar, cls.day = panel()

    def test_split_and_short_session_and_no_lookahead(self):
        result, = paired_days(self.frame, self.calendar, self.day, self.day)
        self.assertEqual(result["selected"][RECOVERY], "AAPL")
        self.assertAlmostEqual(result["features"]["AAPL"]["overnight"], -.03)
        self.assertEqual(result["features"]["AAPL"]["relative_volume"], 1.)
        fill = result["scenarios"]["standard"][RECOVERY]
        self.assertEqual(fill["entry_at"][11:16], "10:35")
        self.assertEqual(fill["exit_bar"][11:16], "12:55")
        self.assertAlmostEqual(fill["entry_price"], 99 * 1.0005)
        self.assertAlmostEqual(fill["exit_price"], 99 * .9995)
        self.assertLessEqual(fill["qty"] * fill["entry_price"], 24.)
        self.assertAlmostEqual(fill["qty"] * fill["entry_price"], 24., places=6)
        self.assertEqual(result["scenarios"]["delayed"][RECOVERY]["entry_at"][11:16], "10:40")
        self.assertEqual(result["scenarios"]["no_cost"][RECOVERY]["pnl"], 0)
        self.assertIn("control", result)
        altered = self.frame.copy()
        later = altered.timestamp >= pd.Timestamp(self.day, tz=CONFIG.timezone).replace(hour=10, minute=30)
        altered.loc[later, ["open", "high", "low", "close", "volume"]] *= 2
        again, = study(altered, self.calendar, self.day, self.day, raw_prices=True)
        self.assertEqual(again["features"], result["features"])
        self.assertEqual(again["selected"], result["selected"])
        self.assertNotEqual(again["scenarios"]["standard"][RECOVERY]["entry_price"], fill["entry_price"])

    def test_price_comparison_uses_the_same_clock_even_after_stopping_out(self):
        frame = self.frame.copy()
        aapl = frame.symbol.eq("AAPL") & frame.timestamp.dt.date.eq(self.day)
        frame.loc[aapl & frame.timestamp.dt.hour.eq(11), "low"] = 90.
        frame.loc[aapl & frame.timestamp.eq(frame.timestamp.max()), ["open", "high"]] = [99.99, 100.]
        days = study(frame, self.calendar, self.day, self.day, raw_prices=True)
        self.assertEqual(days[0]["scenarios"]["standard"][RECOVERY]["reason"], "protective_stop")
        result = price_diagnostic(frame, self.calendar, days)
        self.assertEqual(result["mean_stock_bp"], 100.)
        self.assertEqual(result["mean_spy_bp"], 0.)
        self.assertEqual(result["stock_beats_spy"], 1)
        self.assertIsNone(price_diagnostic(frame, self.calendar, []))

    def test_bad_warmup_or_duplicate_excludes_both_portfolios(self):
        bad = self.frame.copy()
        bad.loc[bad.timestamp.eq(bad.timestamp.min()), "volume"] = 0
        for data in (bad, self.frame.iloc[1:], pd.concat([self.frame, self.frame.iloc[:1]])):
            result, = paired_days(data, self.calendar, self.day, self.day)
            self.assertEqual(result["status"], "missing_session_or_warmup")
            self.assertNotIn("control", result)
            self.assertIsNone(period([result], full=True)["screen"])

    def test_all_raw_split_crossings_preserve_dollar_volume(self):
        for symbol, ex, ratio in SPLITS:
            ts = pd.Timestamp(ex, tz=CONFIG.timezone)
            rows = pd.DataFrame({"timestamp": [ts - pd.Timedelta(days=3), ts], "symbol": symbol,
                                 "volume": [1, ratio], **{k: [100 * ratio, 100]
                                                         for k in ("open", "high", "low", "close")}})
            adjusted = adjust_raw_window(rows, ex)
            self.assertEqual(adjusted.open.tolist(), [100, 100])
            self.assertEqual(adjusted.volume.tolist(), [ratio, ratio])
            self.assertEqual(rows.open.iloc[0], 100 * ratio)

    def test_stop_only_after_fill_and_worse_gap_price(self):
        times = pd.date_range("2025-01-02 09:30", periods=78, freq="5min", tz=CONFIG.timezone)
        bars = np.tile([100., 101., 100., 100., 10.], (78, 1))
        bars[12, 2] = 90.
        bars[14, 2] = 98.5
        fill = execute("AAPL", bars, times, bps=0, wait=1)
        self.assertEqual(fill["reason"], "protective_stop")
        self.assertEqual(fill["exit_price"], 99.)
        self.assertEqual(fill["exit_bar"][11:16], "10:40")
        bars[14, [0, 2]] = [97., 96.]
        self.assertEqual(execute("AAPL", bars, times, bps=5, wait=1)["exit_price"], 97 * .9995)
        for cost, wait in [(-1, 1), (5, 0), (5, 3)]:
            with self.assertRaises(ValueError):
                execute("AAPL", bars, times, bps=cost, wait=wait)


class Scoring(unittest.TestCase):
    def test_cash_and_matched_benchmark_are_different(self):
        def row(pnl, spy, incumbent):
            trades = {"SPY": {"pnl": spy}}
            if pnl is not None:
                trades[RECOVERY] = {"pnl": pnl, "reason": "end_of_day"}
            return {"status": "complete", "scenarios": {"standard": trades},
                    "control": {"pnl": incumbent}}
        days = [row(.5, -.05, -.1), row(None, 10., .3), row(-.2, .15, .1)]
        data = metrics(days, RECOVERY, "standard")
        self.assertEqual(data["trades"], 2)
        self.assertEqual(data["without_best"], -.2)
        self.assertEqual(data["closed_drawdown"], .2)
        self.assertEqual(data["matched_spy"], .1)
        self.assertEqual(data["excess_vs_spy"], .2)
        np.testing.assert_allclose(daily_returns(days).sum(axis=0), [.3, .1, .3])

    def test_block_resampling_keeps_cash_pairing_and_partial_tail(self):
        same = np.tile([.25, .25, 0.], (13, 1))
        self.assertEqual(intervals(same, draws=501),
                         {"net": [3.25, 3.25], "vs_matched_spy": [0., 0.], "vs_control": [3.25, 3.25]})
        same[:, :2] *= np.arange(13)[:, None]
        self.assertEqual(intervals(same, draws=50)["vs_matched_spy"], [0., 0.])
        self.assertEqual(intervals(same, draws=50), intervals(same, draws=50))
        self.assertIsNone(intervals(same[:2]))

    def test_pair_exclusion_uses_the_stock_winner_date_even_when_spy_peaks_later(self):
        def day(stamp, stock, spy):
            return {"date": stamp, "scenarios": {"standard": {
                RECOVERY: {"symbol": "AAPL", "pnl": stock}, "SPY": {"pnl": spy}}}}
        result = concentration([day("2020-01-02", 1., -.2), day("2020-01-03", -.1, .9)])
        self.assertEqual(result["stock_beats_spy"], 1)
        self.assertEqual(result["best_date"], "2020-01-02")
        self.assertEqual(result["spy_excluding_stock_best_date"], .9)
        self.assertIsNone(concentration([]))

    def test_positive_total_can_fail_predeclared_screen(self):
        days = []
        for stamp, amount in (("2020-01-02", .5), ("2020-01-03", -.2)):
            scenarios = {name: {"SPY": {"pnl": 0.}, RECOVERY: {
                "symbol": "AAPL", "pnl": amount if name != "delayed" else -.1, "reason": "end_of_day"}}
                         for name in SCENARIOS}
            days.append({"date": stamp, "status": "complete", "scenarios": scenarios,
                         "control": {"status": "no_signal", "pnl": 0.}})
        results = period(days, full=True)
        self.assertEqual(results["screen"], {"net_positive": True, "positive_without_best": False,
                                             "positive_delayed": False, "beats_matched_spy": True})
        json.dumps(results, allow_nan=False)

    def test_calendar_cannot_silently_drop_a_year(self):
        with self.assertRaisesRegex(ValueError, "exchange sessions"):
            report([{"date": "2020-01-02"}, {"date": "2026-12-18"}])
