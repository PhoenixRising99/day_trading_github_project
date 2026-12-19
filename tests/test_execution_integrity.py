"""Network-free broker lifecycle and persistence regressions."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd

import alpaca_paper_position_monitor as monitor
import alpaca_paper_strategy_entry_job as entry
from audit.broker_reconcile import reconcile
from daytrading import position_state
from daytrading.broker.alpaca_paper import (
    AlpacaPaperBroker, AlpacaSafetyError, ENTRY_CONFIRM_VALUE, EXIT_CONFIRM_VALUE, _format_qty,
)
from daytrading.broker.validation import valid_stop
from daytrading.config import WATCHLIST

NOW = pd.Timestamp("2026-12-18 12:00", tz="America/New_York")
SYMBOL = "SPY"
QTY = "0.033123456"
ENTRY = "paper-entry-SPY-2026-12-18"
EXIT = "paper-exit-SPY-2026-12-18"
STOP = "paper-protective-stop-SPY-2026-12-18"


def position():
    return {"symbol": SYMBOL, "side": "long", "qty": QTY, "avg_entry_price": "720"}


def state():
    return {"symbol": SYMBOL, "status": "open", "qty": float(QTY), "signal_date": "2026-12-18",
            "entry_fill_price": 720., "entry_filled_at": "2026-12-18T15:20:49Z",
            "opened_at_et": "2026-12-18T10:20:49-05:00", "stop_loss": 712.80, "take_profit": 729.72,
            "protective_stop_order_id": "s-1", "protective_stop_client_order_id": STOP}


def stop(status="new"):
    return {"symbol": SYMBOL, "side": "sell", "qty": QTY, "order_type": "stop",
            "stop_price": "712.80", "time_in_force": "day", "client_order_id": STOP,
            "id": "s-1", "status": status, "filled_qty": "0"}


def exit_fill():
    return {"symbol": SYMBOL, "side": "sell", "status": "filled", "filled_qty": QTY,
            "filled_avg_price": "721", "client_order_id": EXIT, "id": "exit"}


class BrokerSafety(unittest.TestCase):
    def setUp(self):
        self.broker = AlpacaPaperBroker("testing-key", "testing-secret")
        self.client = MagicMock()
        self.client.get_account.return_value = {"status": "ACTIVE"}
        self.client.get_clock.return_value = {"is_open": True}
        self.client.get_order_by_client_id.return_value = None
        self.client.submit_order.return_value = {"id": "buy", "status": "new"}
        self.client.get_order_by_id.return_value = {"id": "buy", "status": "filled", "filled_qty": QTY}
        self.env = self.enterContext(patch.dict(os.environ, {"ALPACA_PAPER_ENTRY_SUBMISSION_ENABLED": "true",
                                                           "ALPACA_PAPER_EXIT_SUBMISSION_ENABLED": "true"}))

    def buy(self, amount=24, seconds=60):
        with patch.object(AlpacaPaperBroker, "client", return_value=self.client), \
             patch.object(AlpacaPaperBroker, "get_order_by_client_order_id", return_value={}):
            return self.broker.submit_market_buy(
                symbol=SYMBOL, notional=amount, confirm=ENTRY_CONFIRM_VALUE, client_order_id=ENTRY,
                valid_until=datetime.now(timezone.utc) + timedelta(seconds=seconds))

    def test_budget_is_a_dollar_order_and_exits_keep_precision(self):
        self.buy()
        fields = self.client.submit_order.call_args.kwargs["order_data"].to_request_fields()
        self.assertEqual(fields["notional"], 24)
        self.assertNotIn("qty", fields)
        self.assertEqual(_format_qty(float(QTY)), QTY)
        for invalid in (float("nan"), float("inf"), 0, -1, 0.0000000001):
            with self.assertRaises(ValueError):
                _format_qty(invalid)

    def test_no_oversize_or_stale_market_buys(self):
        for amount in (24.001, 0, -2, float("nan"), float("inf")):
            with self.assertRaises((AlpacaSafetyError, ValueError)):
                self.buy(amount)
        with self.assertRaises(AlpacaSafetyError):
            self.buy(seconds=-1)
        self.client.get_clock.return_value = {"is_open": False}
        with self.assertRaises(AlpacaSafetyError):
            self.buy()
        self.client.submit_order.assert_not_called()

    def test_disabled_exits_block_buys_and_cancel(self):
        self.env["ALPACA_PAPER_EXIT_SUBMISSION_ENABLED"] = "false"
        with self.assertRaises(AlpacaSafetyError):
            self.buy()
        with self.assertRaises(AlpacaSafetyError):
            self.broker.cancel_order("s-1", confirm=EXIT_CONFIRM_VALUE)
        self.client.submit_order.assert_not_called()

    def test_no_cancel_without_confirmation(self):
        with self.assertRaises(AlpacaSafetyError):
            self.broker.cancel_order("s-1", confirm="")

    def test_paper_only_no_implicit_sdk_retries_or_secret_repr(self):
        client = self.broker.client()
        self.assertIn("paper-api", client._base_url.value)
        self.assertEqual(client._retry, 0)
        self.assertEqual(client._session.request.keywords["timeout"], (5, 10))
        self.assertNotIn("testing-", repr(self.broker))

    def test_deterministic_successor_reuses_lost_response(self):
        original = {"status": "canceled", "filled_qty": "0", "client_order_id": STOP}
        retry = {"status": "new", "client_order_id": STOP + "-r1"}
        with patch.object(AlpacaPaperBroker, "get_order_by_client_order_id",
                          side_effect=[original, {}, original, retry]):
            self.assertEqual(self.broker.resolve_order_id(STOP, retry_zero=True), (STOP + "-r1", {}))
            self.assertEqual(self.broker.resolve_order_id(STOP, retry_zero=True), (STOP + "-r1", retry))

    def test_partial_cancel_or_nonterminal_order_cannot_authorize_retry(self):
        for status in ("canceled", "replaced", "suspended", "stopped", "pending_cancel", "partially_filled"):
            prior = {"status": status, "client_order_id": EXIT, "filled_qty": ".01" if status == "canceled" else "0"}
            with patch.object(AlpacaPaperBroker, "get_order_by_client_order_id", return_value=prior):
                self.assertEqual(self.broker.resolve_order_id(EXIT, retry_zero=True), (EXIT, prior))

    def test_stop_must_match_exact_position_order_and_level(self):
        self.assertTrue(valid_stop(stop(), state(), QTY))
        for key, value in (("status", "pending_cancel"), ("symbol", "AAPL"), ("side", "buy"),
                           ("order_type", "market"), ("time_in_force", "gtc"), ("stop_price", "710"),
                           ("qty", "0.033123455"), ("id", "manual"), ("filled_qty", "0.002")):
            self.assertFalse(valid_stop({**stop(), key: value}, state(), QTY), key)

    def test_auditor_catches_inactive_stop_and_flat_state_with_position(self):
        broker = MagicMock()
        broker.open_positions.return_value = [position()]
        broker.open_orders.return_value = [stop()]
        broker.get_order_snapshot.return_value = stop()
        self.assertTrue(reconcile(broker, state())["reconciled"])
        broker.get_order_snapshot.return_value = stop("canceled")
        self.assertFalse(reconcile(broker, state())["reconciled"])
        broker.open_orders.return_value = []
        self.assertFalse(reconcile(broker, dict(state(), status="closed"))["reconciled"])

    def test_old_open_state_cannot_be_overwritten(self):
        with patch.object(entry, "is_entry_window_now", return_value=True), \
             patch.object(entry, "_today_str", return_value="2026-12-21"), \
             patch.object(entry, "load_open_position_state", return_value=state()), \
             patch.object(entry, "_write_and_return", side_effect=lambda _n, r, _t: r), \
             patch.object(AlpacaPaperBroker, "from_env") as broker:
            result = entry.run_single_strategy_attempt(period="5d", confirm=ENTRY_CONFIRM_VALUE,
                                                       allow_outside_entry_window=False)
            self.assertEqual(result["reason"], "blocked_unreconciled_open_state")
            broker.assert_not_called()

    def test_only_precise_timestamp_and_complete_universe_align(self):
        scan = pd.DataFrame([{"symbol": s, "data_timestamp": NOW, "input_complete": True} for s in WATCHLIST])
        scan.loc[scan.symbol == "SPY", "data_timestamp"] = NOW + pd.Timedelta(seconds=10)
        scan.loc[scan.symbol == "META", "input_complete"] = False
        _, detail = entry._alignment_details(scan, NOW)
        self.assertFalse(detail["market_context_aligned"])
        self.assertEqual(detail["missing_or_stale_symbols"], ["META", "SPY"])


class MonitorSafety(unittest.TestCase):
    def setUp(self):
        self.broker = MagicMock(spec=AlpacaPaperBroker)
        self.broker.get_order_by_client_order_id.return_value = {}
        self.broker.open_orders.return_value = []
        self.broker.open_positions.return_value = [position()]
        self.broker.get_order_snapshot.return_value = stop()
        self.broker.cancel_order.return_value = stop("canceled")
        self.broker.submit_market_sell.return_value = {"final_order": exit_fill()}
        self.broker.exit_submission_enabled.return_value = True
        self.state = state()
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(monitor, "logs_dir", return_value=self.tmp))
        self.enterContext(patch.object(position_state, "state_path", return_value=self.tmp / "state.json"))
        self.enterContext(patch.object(AlpacaPaperBroker, "from_env", return_value=self.broker))
        self.enterContext(patch.object(monitor, "_write_and_return", side_effect=lambda _n, r, _t: r))
        self.enterContext(patch.object(monitor, "_market_cutoff_et", return_value=NOW - pd.Timedelta(days=365)))
        self.market = self.enterContext(patch.object(monitor, "fetch_intraday_data", side_effect=AssertionError()))
        position_state.save_open_position_state(self.state)

    def cycle(self, confirm=EXIT_CONFIRM_VALUE):
        return monitor.run_position_monitor(period="5d", confirm=confirm)

    def test_pre_entry_bar_and_pre_fill_extremes_are_ignored(self):
        bar = {"timestamp": NOW.replace(hour=10, minute=15), "low": 700, "high": 730, "close": 720,
               "vwap": 721, "ema_9": 1, "ema_20": 2}
        self.assertIsNone(monitor._bar_exit(bar, self.state))
        bar.update(timestamp=NOW.replace(hour=10, minute=20), ema_9=3)
        self.assertIsNone(monitor._bar_exit(bar, self.state))
        self.assertEqual(monitor._bar_exit(dict(bar, close=730), self.state), "take_profit")
        self.assertEqual(monitor._bar_exit(dict(bar, timestamp=NOW), self.state), "stop_loss")

    def test_time_exit_does_not_wait_for_quotes_and_records_real_fill_once(self):
        self.broker.open_positions.side_effect = [[position()], [position()], []]
        self.assertEqual(self.cycle()["action"], "closed_position")
        self.market.assert_not_called()
        self.broker.submit_market_sell.assert_called_once()
        self.assertEqual(self.broker.submit_market_sell.call_args.kwargs["qty"], float(QTY))
        self.assertEqual(position_state.load_open_position_state()["status"], "closed")
        df = pd.read_csv(self.tmp / "alpaca_paper_exit_log.csv")
        self.assertEqual(df["realized_pnl"].tolist(), [0.033123])

    def test_disabled_or_unconfirmed_exit_never_removes_stop(self):
        for confirm, enabled in (("", True), (EXIT_CONFIRM_VALUE, False)):
            self.broker.exit_submission_enabled.return_value = enabled
            self.assertEqual(self.cycle(confirm)["action"], "exit_blocked_unauthorized")
        self.broker.cancel_order.assert_not_called()
        self.broker.submit_market_sell.assert_not_called()

    def test_flat_snapshot_with_pending_fill_preserves_state_then_reconciles(self):
        self.broker.open_positions.side_effect = [[position()], [position()], [], []]
        self.broker.submit_market_sell.return_value = {"final_order": dict(exit_fill(), status="pending_new",
                                                                          filled_qty="0", filled_avg_price=None)}
        self.assertEqual(self.cycle()["action"], "exit_pending_or_partial")
        self.assertFalse((self.tmp / "alpaca_paper_exit_log.csv").exists())
        self.assertEqual(position_state.load_open_position_state()["status"], "open")
        self.broker.get_order_by_client_order_id.return_value = exit_fill()
        self.broker.get_order_snapshot.return_value = stop("canceled")
        self.assertEqual(self.cycle()["action"], "reconciled_closed_position")
        self.broker.submit_market_sell.assert_called_once()

    def test_mismatched_position_is_never_sold(self):
        self.broker.open_positions.return_value = [dict(position(), qty="0.033123457")]
        self.assertEqual(self.cycle()["action"], "reconciliation_required")
        self.broker.cancel_order.assert_not_called()
        self.broker.submit_market_sell.assert_not_called()

    def test_orphaned_resting_sell_and_manual_holdings_block_recovery(self):
        order = {"symbol": SYMBOL, "side": "buy", "client_order_id": ENTRY,
                 "filled_qty": QTY, "filled_at": "2026-12-18T15:20:49Z", "status": "filled",
                 "filled_avg_price": "720"}
        self.broker.all_orders.return_value = [order]
        def recovery(**kwargs):
            return monitor._recover_orphaned_strategy_position(
                self.broker, open_positions={SYMBOL: position()}, now_et=NOW, **kwargs)
        self.assertEqual(recovery()["signal_date"], "2026-12-18")
        self.assertIsNone(recovery(previous=dict(state(), status="closed")))
        self.broker.open_orders.return_value = [stop()]
        self.assertEqual(recovery()["protective_stop_order_id"], "s-1")
        self.broker.open_orders.return_value = [dict(stop(), client_order_id="manual")]
        self.assertIsNone(recovery())
        self.broker.open_orders.return_value = []
        for change in ({"side": "sell"}, {"filled_qty": "0.1"}, {"filled_avg_price": "718"},
                       {"client_order_id": "paper-entry-SPY-2026-12-17"}, {"client_order_id": "manual"}):
            self.broker.all_orders.return_value = [dict(order, **change)]
            self.assertIsNone(recovery())
        self.broker.submit_market_sell.assert_not_called()

    def test_no_fabricated_close_on_broker_disappearance(self):
        self.broker.open_positions.return_value = []
        self.broker.get_order_snapshot.return_value = stop("canceled")
        self.assertEqual(self.cycle()["action"], "reconciliation_required")
        self.assertEqual(position_state.load_open_position_state()["status"], "open")

    def test_reconciled_stop_does_not_place_second_sell(self):
        self.broker.open_positions.return_value = []
        self.broker.get_order_snapshot.return_value = dict(stop("filled"), filled_qty=QTY, filled_avg_price="712.6")
        self.assertEqual(self.cycle()["reason"], "protective_stop_filled")
        self.broker.submit_market_sell.assert_not_called()
        self.assertEqual(position_state.load_open_position_state()["status"], "closed")

    def test_ledger_write_failure_leaves_open_state(self):
        self.broker.open_positions.side_effect = [[position()], [position()], []]
        with patch.object(monitor, "_append_exit_log", side_effect=OSError("storage")):
            with self.assertRaises(OSError):
                self.cycle()
        self.assertEqual(position_state.load_open_position_state()["status"], "open")

    def test_corrupt_state_fails_closed_and_interrupted_write_preserves_file(self):
        path = position_state.state_path()
        with patch.object(Path, "replace", side_effect=OSError("storage")):
            with self.assertRaises(OSError):
                position_state.save_open_position_state(dict(state(), status="closed"))
        self.assertEqual(position_state.load_open_position_state()["status"], "open")
        for bad in ("{", "null", "{}", json.dumps({"status": "open"})):
            path.write_text(bad)
            with self.assertRaises(ValueError):
                position_state.load_open_position_state()


class EntryThroughExit(unittest.TestCase):
    """Run both actual jobs against one scripted paper broker and local files."""

    def test_end_to_end_dollar_sizing_and_full_reconciliation(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(position_state, "state_path", return_value=tmp / "state.json"))
        self.enterContext(patch.object(monitor, "logs_dir", return_value=tmp))
        self.enterContext(patch.object(entry, "logs_dir", return_value=tmp))
        for module in (entry, monitor):
            self.enterContext(patch.object(module, "write_event", return_value={"id": "fixture"}))
        self.enterContext(patch("builtins.print"))
        self.enterContext(patch.object(entry, "is_entry_window_now", return_value=True))
        self.enterContext(patch.object(entry, "_today_str", return_value="2026-12-18"))
        self.enterContext(patch.object(entry, "_expected_completed_timestamp",
                                       return_value=NOW.replace(hour=10, minute=15)))
        signal = {"symbol": SYMBOL, "signal": True, "signal_date": "2026-12-18",
                  "data_timestamp": "2026-12-18T10:15:00-05:00", "setup_score": 12,
                  "setup_max_score": 14, "volume_ratio": 0.33, "shares_preview": 0.033333,
                  "position_value_preview": 24., "entry_preview": 720.,
                  "stop_loss_preview": 712.8, "take_profit_preview": 729.72}
        frame = pd.DataFrame([signal])
        alignment = {"market_context_aligned": True, "missing_or_stale_symbols": [],
                     "expected_data_timestamp": signal["data_timestamp"], "aligned_symbols": WATCHLIST}
        self.enterContext(patch.object(entry, "_run_aligned_scan",
                                       return_value=(frame, frame, tmp / "scan", alignment, 1)))
        broker = MagicMock(spec=AlpacaPaperBroker)
        self.enterContext(patch.object(AlpacaPaperBroker, "from_env", return_value=broker))
        broker.clock_snapshot.return_value = {"is_open": True}
        broker.strategy_entry_submitted_for_date.return_value = False
        broker.open_positions.side_effect = [[], [], [position()], [position()], []]
        broker.open_orders.return_value = []
        broker.get_order_by_client_order_id.return_value = {}
        broker.submit_market_buy.return_value = {
            "final_order": {"symbol": SYMBOL, "side": "buy", "client_order_id": ENTRY,
                            "filled_qty": QTY, "filled_avg_price": "720", "status": "filled",
                            "filled_at": "2026-12-18T15:20:49.241910Z", "submitted_at": "2026-12-18T15:20:49Z"}}
        broker.submit_protective_stop_sell.return_value = {"final_order": stop()}
        broker.get_order_snapshot.return_value = stop()
        broker.cancel_order.return_value = stop("canceled")
        broker.submit_market_sell.return_value = {"final_order": dict(
            exit_fill(), submitted_at="2026-12-18T20:55:00Z", filled_at="2026-12-18T20:55:01Z")}
        entry.run_single_strategy_attempt(period="5d", confirm=ENTRY_CONFIRM_VALUE,
                                          allow_outside_entry_window=False)
        self.assertEqual(broker.submit_market_buy.call_args.kwargs["notional"], 24)
        self.assertEqual(broker.submit_protective_stop_sell.call_args.kwargs["qty"], float(QTY))
        self.assertEqual(position_state.load_open_position_state()["status"], "open")
        with patch.object(monitor, "_market_cutoff_et", return_value=NOW - pd.Timedelta(days=365)):
            result = monitor.run_position_monitor(period="5d", confirm=EXIT_CONFIRM_VALUE)
        self.assertEqual(result["action"], "closed_position")
        self.assertEqual(broker.submit_market_sell.call_args.kwargs["qty"], float(QTY))
        saved = position_state.load_open_position_state()
        self.assertEqual(saved["closed_at_et"], "2026-12-18T15:55:01-05:00")
        from audit.replay import load_ledger, latency_summary
        ledger = load_ledger(tmp / "alpaca_paper_exit_log.csv")
        self.assertEqual(len(ledger), 1)
        self.assertAlmostEqual(latency_summary(ledger)["entry_submit_to_fill"]["median_seconds"], 0.24191)
        self.assertEqual(latency_summary(ledger)["exit_submit_to_fill"]["max_seconds"], 1)
