from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import pandas as pd

from daytrading.broker import AlpacaPaperBroker
from daytrading.broker.alpaca_paper import EXIT_CONFIRM_VALUE, AlpacaSafetyError
from daytrading.broker.validation import INACTIVE, TERMINAL, number, quantity, valid_stop
from daytrading.config import CONFIG, WATCHLIST
from daytrading.diagnostics import write_event
from daytrading.data_fetch import fetch_intraday_data
from daytrading.indicators import add_indicators
from daytrading.market_snapshots import capture_frame
from daytrading.position_state import atomic_write, load_open_position_state, save_open_position_state
from daytrading.strategy import momentum_exit_signal


def logs_dir() -> Path:
    path = Path(__file__).resolve().parent / "data" / "logs" / "broker"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _json_write(name: str, payload: dict[str, Any], timestamp_tag: str) -> Path:
    path = logs_dir() / f"{name}_{timestamp_tag}.json"
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return path


def _write_and_return(name: str, result: dict[str, Any], timestamp_tag: str) -> dict[str, Any]:
    path = _json_write(name, result, timestamp_tag)
    result["result_path"] = str(path)
    event = write_event("monitor", result)
    result["audit_event_id"] = event["id"]
    if "monitoring_gap_minutes" in event:
        result["monitoring_gap_minutes"] = event["monitoring_gap_minutes"]
    print(json.dumps(result, indent=2, default=str))
    return result


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except Exception:
        return 0.0


def _interval_timedelta() -> pd.Timedelta:
    value = str(CONFIG.interval).strip().lower()
    if value.endswith("m"):
        return pd.Timedelta(minutes=int(value[:-1]))
    if value.endswith("h"):
        return pd.Timedelta(hours=int(value[:-1]))
    raise ValueError(f"Unsupported intraday interval: {CONFIG.interval}")


def _interval_floor_frequency() -> str:
    delta = _interval_timedelta()
    seconds = int(delta.total_seconds())
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}min"
    return f"{seconds}s"


def _expected_completed_timestamp(now_et: pd.Timestamp) -> pd.Timestamp:
    return now_et.floor(_interval_floor_frequency()) - _interval_timedelta()


def _latest_completed_row(symbol_data: pd.DataFrame, now_et: pd.Timestamp) -> pd.Series | None:
    if symbol_data.empty:
        return None

    current_bar_start = now_et.floor(_interval_floor_frequency())
    candidates = symbol_data[symbol_data["timestamp"] < current_bar_start].copy()
    candidates = candidates[candidates["volume"] > 0]
    candidates = candidates[candidates["timestamp"].dt.date == now_et.date()]

    if candidates.empty:
        return None
    return candidates.sort_values("timestamp").iloc[-1]


def _append_exit_log(row: dict[str, Any]) -> Path:
    path = logs_dir() / "alpaca_paper_exit_log.csv"
    frame = pd.DataFrame([row])
    if path.exists():
        # Preserve historical text exactly, including previous prices and IDs.
        existing = pd.read_csv(path, dtype=str, keep_default_na=False)
        duplicate = existing.loc[existing["client_order_id"].eq(row["client_order_id"])]
        if not duplicate.empty:
            old = duplicate.iloc[0]
            if (len(duplicate) != 1 or any(old[k] != row[k] for k in ("symbol", "signal_date"))
                    or any(number(old[k]) != number(row[k]) for k in
                           ("qty", "entry_fill_price", "exit_fill_price", "realized_pnl"))):
                raise ValueError("Conflicting exit ledger record. Reconciliation required.")
            return path
        if existing["signal_date"].eq(row["signal_date"]).any():
            raise ValueError("An exit already exists for this signal date.")
        frame = pd.concat([existing, frame], ignore_index=True)
    return atomic_write(path, frame.to_csv(index=False))


def _bar_exit(latest, state: dict) -> str | None:
    """OHLC extremes before the actual fill cannot trigger a software exit.

    A partially held candle has a usable post-fill close and momentum reading.
    The broker-side stop is active independently throughout the holding period.
    """
    stamp = pd.Timestamp(latest["timestamp"])
    opened = pd.Timestamp(state.get("entry_filled_at") or state["opened_at_et"])
    if opened.tzinfo is None or stamp.tzinfo is None:
        raise ValueError("Expected timezone-aware fill and bar timestamps.")
    if stamp + _interval_timedelta() <= opened:
        return None
    high = latest["high"] if stamp >= opened else latest["close"]
    low = latest["low"] if stamp >= opened else latest["close"]
    stop = state.get("stop_loss") or state.get("stop_loss_preview")
    target = state.get("take_profit") or state.get("take_profit_preview")
    if stop and float(low) <= float(stop):
        return "stop_loss"
    if target and float(high) >= float(target):
        return "take_profit"
    exit_now, reason = momentum_exit_signal(latest)
    return reason if exit_now else None


def _exit_comparison(latest, state, *, stale):
    """Observe the one-close exit only on cycles where the paper trader holds."""
    if stale or latest is None:
        return None
    opened = pd.Timestamp(state.get("entry_filled_at") or state["opened_at_et"])
    if pd.Timestamp(latest["timestamp"]) + _interval_timedelta() <= opened:
        return None
    close, vwap = _safe_float(latest.get("close")), _safe_float(latest.get("vwap"))
    if not (0 < close < float("inf") and 0 < vwap < float("inf")):
        return None
    return {"close": close, "vwap": vwap, "first_vwap_loss": close < vwap}


def _market_cutoff_et(broker: AlpacaPaperBroker, now_et: pd.Timestamp) -> pd.Timestamp | None:
    """
    Use Alpaca's market clock rather than a hard-coded 15:55 cutoff.

    The strategy exits five minutes before the actual exchange close, including
    early-close sessions.
    """
    clock = broker.clock_snapshot()
    raw_close = clock.get("next_close")
    if not clock.get("is_open") or not raw_close:
        return None

    close_ts = pd.Timestamp(raw_close)
    if close_ts.tzinfo is None:
        close_ts = close_ts.tz_localize(CONFIG.timezone)
    else:
        close_ts = close_ts.tz_convert(CONFIG.timezone)

    if close_ts.date() != now_et.date():
        return None
    return close_ts - pd.Timedelta(minutes=5)


def _protective_snapshot(broker: AlpacaPaperBroker, state: dict[str, Any]) -> dict:
    order_id = state.get("protective_stop_order_id")
    client_id = state.get("protective_stop_client_order_id")
    if order_id:
        snap = broker.get_order_snapshot(order_id)
    elif client_id:
        snap = broker.get_order_by_client_order_id(client_id)
    else:
        return {}
    if (order_id and (not snap or snap.get("id") != order_id)) or (snap and (
            (snap.get("client_order_id") and not snap["client_order_id"].startswith("paper-protective-stop-"))
            or (client_id and snap.get("client_order_id") != client_id)
            or (snap.get("symbol") and snap["symbol"] != state.get("symbol"))
            or (snap.get("side") and snap["side"] != "sell")
            or (snap.get("order_type") and snap["order_type"] != "stop"))):
        raise AlpacaSafetyError("Cannot establish identity of the tracked stop.")
    return snap


def _save_protective_snapshot(state: dict[str, Any], snapshot: dict) -> None:
    """Persist the broker's latest stop state, not its original NEW snapshot."""
    status = str(snapshot.get("status", "")).lower()
    if not status:
        return
    state["protective_stop_status"] = status
    if snapshot.get("id"):
        state["protective_stop_order_id"] = snapshot["id"]
    recorded = state.get("protective_stop_order")
    if isinstance(recorded, dict):
        recorded["final_order"] = snapshot
    state.pop("protective_stop_error", None)
    save_open_position_state(state)


def _cancel_protective_stop(broker: AlpacaPaperBroker, state: dict[str, Any], *, confirm: str) -> dict:
    snap = _protective_snapshot(broker, state)
    if not snap:
        return {}

    status = str(snap.get("status", "")).lower()
    if status in {"filled", "canceled", "cancelled", "expired", "rejected"}:
        _save_protective_snapshot(state, snap)
        return snap

    expected = f"paper-protective-stop-{state.get('symbol')}-{state.get('signal_date')}"
    if (not snap.get("id") or snap.get("symbol") != state.get("symbol") or snap.get("side") != "sell"
            or snap.get("order_type") != "stop"
            or not re.fullmatch(re.escape(expected) + r"(?:-r\d+|-retry-\d+)?", snap.get("client_order_id") or "")):
        raise AlpacaSafetyError("Refusing to cancel an unidentified stop.")
    result = broker.cancel_order(str(snap["id"]), confirm=confirm)
    _save_protective_snapshot(state, result)
    return result


def _ensure_protective_stop(
    broker: AlpacaPaperBroker,
    state: dict[str, Any],
    *,
    qty: float,
    confirm: str,
) -> dict:
    stop_price = _safe_float(state.get("stop_loss") or state.get("stop_loss_preview"))
    if qty <= 0 or stop_price <= 0:
        return {}

    existing = _protective_snapshot(broker, state)
    existing_status = str(existing.get("status", "")).lower()
    if existing and existing_status not in INACTIVE:
        _save_protective_snapshot(state, existing)
        if existing_status == "filled" or valid_stop(existing, state, qty, pending=True):
            return existing
        raise AlpacaSafetyError("Existing stop is unverified or does not cover the position.")
    if existing and number(existing.get("filled_qty")) != 0:
        raise AlpacaSafetyError("Partial stop fill requires reconciliation.")
    base_client_id = f"paper-protective-stop-{state['symbol']}-{state['signal_date']}"
    result = broker.submit_protective_stop_sell(
        symbol=str(state.get("symbol", "")),
        qty=qty,
        stop_price=stop_price,
        confirm=confirm,
        client_order_id=base_client_id,
    )
    order = result.get("final_order", {})
    state["protective_stop_client_order_id"] = order.get("client_order_id") or base_client_id
    state["protective_stop_order_id"] = order.get("id", "")
    state["protective_stop_status"] = order.get("status", "")
    state["protective_stop_price"] = stop_price
    state["protective_stop_order"] = result
    state.pop("protective_stop_error", None)
    save_open_position_state(state)
    if order.get("status") != "filled" and not valid_stop(order, state, qty, pending=True):
        raise AlpacaSafetyError("Broker did not confirm matching stop protection.")
    return order


def _record_closed_state(
    state: dict[str, Any],
    *,
    reason: str,
    now_et: pd.Timestamp,
    client_order_id: str,
    filled_qty: float,
    exit_fill_price: float,
    order_status: str,
    order_result: dict[str, Any],
    evaluated_bar: str = "",
    evaluated_close: float | None = None,
) -> dict[str, Any]:
    final_order = order_result.get("final_order", {})
    entry_fill_price = float(number(state.get("entry_fill_price")))
    if (not client_order_id or order_status != "filled" or final_order.get("status") != "filled"
            or final_order.get("side") != "sell" or final_order.get("symbol") != state["symbol"]
            or final_order.get("client_order_id") != client_order_id
            or quantity(filled_qty) != quantity(state["qty"])
            or quantity(final_order.get("filled_qty")) != quantity(filled_qty)
            or number(final_order.get("filled_avg_price")) != number(exit_fill_price)
            or entry_fill_price <= 0 or exit_fill_price <= 0):
        raise AlpacaSafetyError("Unverified full exit. Preserve open state for reconciliation.")
    realized_pnl = round((exit_fill_price - entry_fill_price) * filled_qty, 6)
    decision = (state.get("exit_intent") or {}).get("decision_at") or now_et.isoformat()
    state["status"] = "closed"
    state["closed_reason"] = reason
    filled_at = final_order.get("filled_at")
    closed = pd.Timestamp(filled_at).tz_convert(CONFIG.timezone) if filled_at else now_et
    state["closed_at_et"] = closed.isoformat()
    state["exit_fill_price"] = exit_fill_price or None
    state["exit_filled_qty"] = filled_qty
    state["exit_filled_at"] = final_order.get("filled_at", "")
    state["exit_order_status"] = order_status
    state["realized_pnl"] = realized_pnl
    state["exit_order"] = order_result
    # Persist the idempotent ledger first. A crash here leaves an open
    # position for reconciliation, never an unlogged closed position.

    _append_exit_log(
        {
            "client_order_id": client_order_id,
            "symbol": state.get("symbol", ""),
            "signal_date": state.get("signal_date", ""),
            "opened_at_et": state.get("opened_at_et", ""),
            "closed_at_et": state["closed_at_et"],
            "qty": filled_qty,
            "entry_preview": state.get("entry_preview"),
            "entry_fill_price": entry_fill_price or None,
            "exit_fill_price": exit_fill_price or None,
            "realized_pnl": realized_pnl,
            "stop_loss_preview": state.get("stop_loss_preview"),
            "take_profit_preview": state.get("take_profit_preview"),
            "exit_reason": reason,
            "evaluated_bar": evaluated_bar,
            "evaluated_close": evaluated_close,
            "order_status": order_status,
            "setup_score": state.get("setup_score"),
            "setup_max_score": state.get("setup_max_score"),
            "entry_decision_id": state.get("entry_decision_id"),
            "entry_features_json": json.dumps(state.get("entry_features", {}), sort_keys=True, default=str),
            "entry_alignment_json": json.dumps(state.get("market_data_alignment", {}), sort_keys=True, default=str),
            "entry_order_filled_at": state.get("entry_filled_at"),
            "entry_order_submitted_at": (state.get("entry_order") or {}).get("final_order", {}).get("submitted_at"),
            "exit_order_submitted_at": final_order.get("submitted_at"),
            "exit_decision_at_et": decision,
            "exit_order_filled_at": final_order.get("filled_at", ""),
            "protective_stop_final_status": state.get("protective_stop_status"),
        }
    )
    save_open_position_state(state)
    return state


def _recover_orphaned_strategy_position(broker, *, open_positions, now_et, previous=None):
    """Reconstruct a provable orphan. Never trade based on symbol alone.

    Protect unrelated manual holdings, even after a previous strategy trade in
    the same name. Use the regular cancel/recheck/exit path for any recovery.
    """
    history, active = broker.all_orders(), broker.open_orders()
    candidates = []
    for symbol, position in open_positions.items():
        if symbol not in WATCHLIST or str(position.get("side", "")).lower().split(".")[-1] != "long":
            continue
        related = [o for o in history if o.get("symbol") == symbol and number(o.get("filled_qty")) > 0]
        if not related or any(not o.get("filled_at") for o in related):
            continue
        related.sort(key=lambda o: pd.Timestamp(o["filled_at"]), reverse=True)
        order = related[0]
        match = re.fullmatch(rf"paper-entry-{re.escape(symbol)}-(\d{{4}}-\d{{2}}-\d{{2}})(?:-retry-\d+)?",
                             str(order.get("client_order_id", "")))
        if not match or order.get("status") != "filled" or order.get("side") != "buy":
            continue
        filled = pd.Timestamp(order["filled_at"]).tz_convert(CONFIG.timezone)
        day = match.group(1)
        if (str(filled.date()) != day or filled > now_et or (now_et.date() - filled.date()).days > 4
                or (previous or {}).get("signal_date") == day
                or quantity(position["qty"]) != quantity(order["filled_qty"])
                or abs(number(position["avg_entry_price"]) - number(order["filled_avg_price"])) > number("0.005")):
            continue
        # Another same-day fill could indicate mixed ownership or a partial exit.
        if any(pd.Timestamp(o["filled_at"]).tz_convert(CONFIG.timezone).date() == filled.date()
               for o in related[1:]):
            continue
        working = [o for o in active if o.get("symbol") == symbol]
        if len(working) > 1:
            continue
        state = {
            "symbol": symbol, "status": "open", "signal_date": day, "recovery_only": True,
            "qty": float(position["qty"]), "entry_fill_price": float(order["filled_avg_price"]),
            "opened_at_et": filled.isoformat(), "entry_filled_at": filled.isoformat(),
            "entry_order": {"final_order": order}, "client_order_id": order["client_order_id"],
            "entry_decision_id": order["client_order_id"],
        }
        if working:
            stop = working[0]
            if not re.fullmatch(rf"paper-protective-stop-{re.escape(symbol)}-{day}(?:-r\d+)?",
                                str(stop.get("client_order_id"))):
                continue
            state.update(protective_stop_order_id=stop.get("id"),
                         protective_stop_client_order_id=stop["client_order_id"],
                         protective_stop_status=stop.get("status"), stop_loss=stop.get("stop_price"))
            if not valid_stop(stop, state, state["qty"], pending=True):
                continue
        candidates.append(state)
    return candidates[0] if len(candidates) == 1 else None


def run_position_monitor(*, period: str, confirm: str) -> dict[str, Any]:
    timestamp_tag = pd.Timestamp.now(tz=CONFIG.timezone).strftime("%Y%m%d_%H%M%S")
    now_et = pd.Timestamp.now(tz=CONFIG.timezone)
    broker = AlpacaPaperBroker.from_env()

    open_positions = {
        str(position.get("symbol", "")).upper(): position
        for position in broker.open_positions()
    }
    state = load_open_position_state()

    def report(action, reason, **extra):
        return _write_and_return("alpaca_paper_position_monitor", {
            "paper_only": True, "action": action, "reason": reason,
            "symbol": (state or {}).get("symbol"), "timestamp_et": now_et.isoformat(), **extra,
        }, timestamp_tag)

    if not state or state.get("status") != "open":
        if not open_positions:
            # A timed-out buy or an orphaned stop can exist while flat.
            if any(str(o.get("client_order_id", "")).startswith("paper-") for o in broker.open_orders()):
                return report("reconciliation_required", "open_strategy_order_without_position")
            return report("none", "no_open_position_tracked")
        recovered = _recover_orphaned_strategy_position(
            broker, open_positions=open_positions, now_et=now_et, previous=state,
        )
        if not recovered:
            return report("reconciliation_required", "broker_position_ownership_unverified",
                          open_position_count=len(open_positions))
        state = recovered
        save_open_position_state(state)

    symbol = str(state.get("symbol", "")).upper().strip()
    # Resolve a delayed partial entry before trusting the originally observed size.
    if state.get("entry_order_status") and state["entry_order_status"] not in TERMINAL:
        actual = broker.get_order_by_client_order_id(state["client_order_id"])
        if (actual.get("status") not in TERMINAL or actual.get("symbol") != symbol
                or actual.get("side") != "buy" or quantity(actual["filled_qty"]) != quantity(state["qty"])):
            return report("reconciliation_required", "entry_unresolved_or_size_changed")
        state["entry_order_status"] = actual["status"]
        save_open_position_state(state)
    # Reconcile a potentially accepted exit before attempting new protection or
    # submitting another sell. A timeout is not proof that the broker rejected it.
    intent = state.get("exit_intent") or {}
    # After an unpublished exit, the fresh runner may lack the saved intent.
    # Check the deterministic exit ID before treating an absent position as flat.
    if not intent.get("client_order_id"):
        recovered_id = f"paper-exit-{symbol}-{state.get('signal_date', '')}"
        candidate = broker.get_order_by_client_order_id(recovered_id)
        if candidate and candidate.get("status") in INACTIVE and number(candidate.get("filled_qty")) == 0:
            recovered_id, candidate = broker.resolve_order_id(recovered_id, retry_zero=True)
        if candidate:
            if (str(candidate.get("symbol", "")).upper() != symbol
                    or str(candidate.get("side", "")).lower() != "sell"):
                raise RuntimeError("Deterministic exit ID does not match the tracked paper position.")
            if (str(candidate.get("status", "")).lower() == "filled"
                    and quantity(candidate.get("filled_qty")) != quantity(state.get("qty"))):
                return _write_and_return("alpaca_paper_position_monitor", {
                    "paper_only": True, "action": "exit_pending_or_partial",
                    "reason": "recovered_exit_quantity_mismatch",
                    "symbol": symbol, "timestamp_et": now_et.isoformat(),
                }, timestamp_tag)
            intent = {"client_order_id": recovered_id, "reason": "recovered_unpublished_exit"}
    if intent.get("client_order_id"):
        prior = broker.get_order_by_client_order_id(intent["client_order_id"])
        if prior and prior.get("status") in INACTIVE and number(prior.get("filled_qty")) == 0:
            next_id, prior = broker.resolve_order_id(
                f"paper-exit-{symbol}-{state['signal_date']}", retry_zero=True)
            if prior:
                intent["client_order_id"] = next_id
        prior_status = str(prior.get("status", "")).lower()
        if prior_status == "filled":
            if symbol in open_positions:
                return _write_and_return("alpaca_paper_position_monitor", {
                    "paper_only": True, "action": "awaiting_broker_position_reconciliation",
                    "reason": "exit_filled_position_snapshot_still_visible",
                    "symbol": symbol, "timestamp_et": now_et.isoformat(),
                }, timestamp_tag)
            if (prior.get("side") != "sell" or prior.get("symbol") != symbol
                    or quantity(prior["filled_qty"]) != quantity(state["qty"])):
                return report("reconciliation_required", "mismatched_previous_exit")
            # A resting stop must be confirmed terminal before closing state.
            stop = _protective_snapshot(broker, state)
            if state.get("protective_stop_order_id") or state.get("protective_stop_client_order_id"):
                if str(stop.get("status", "")).lower() not in {"canceled", "cancelled", "expired", "rejected", "filled"}:
                    stop = _cancel_protective_stop(broker, state, confirm=confirm)
                if str(stop.get("status", "")).lower() not in {"canceled", "cancelled", "expired", "rejected", "filled"}:
                    return _write_and_return("alpaca_paper_position_monitor", {
                        "paper_only": True, "action": "reconciliation_blocked_unconfirmed_stop",
                        "symbol": symbol, "timestamp_et": now_et.isoformat(),
                    }, timestamp_tag)
                if stop.get("status") == "filled" or number(stop.get("filled_qty", 0)) > 0:
                    return report("reconciliation_required", "multiple_exit_fills_detected")
                _save_protective_snapshot(state, stop)
            _record_closed_state(
                state, reason=intent["reason"], now_et=now_et,
                client_order_id=intent["client_order_id"],
                filled_qty=_safe_float(prior.get("filled_qty")),
                exit_fill_price=_safe_float(prior.get("filled_avg_price")),
                order_status=prior_status, order_result={"final_order": prior},
                evaluated_bar=intent.get("evaluated_bar") or "",
                evaluated_close=intent.get("evaluated_close"),
            )
            return _write_and_return("alpaca_paper_position_monitor", {
                "paper_only": True, "action": "reconciled_closed_position",
                "reason": "previous_exit_filled", "symbol": symbol,
                "timestamp_et": now_et.isoformat(),
            }, timestamp_tag)
        if prior and prior_status not in {"canceled", "cancelled", "expired", "rejected"}:
            return _write_and_return("alpaca_paper_position_monitor", {
                "paper_only": True, "action": "exit_pending_or_partial",
                "reason": "previous_exit_not_terminal", "symbol": symbol,
                "timestamp_et": now_et.isoformat(),
            }, timestamp_tag)
        if prior and _safe_float(prior.get("filled_qty")) > 0:
            return _write_and_return("alpaca_paper_position_monitor", {
                "paper_only": True, "action": "exit_pending_or_partial",
                "reason": "terminal_partial_exit_requires_reconciliation",
                "symbol": symbol, "timestamp_et": now_et.isoformat(),
            }, timestamp_tag)
    # A different active sell (including a retry ID or an untracked stop)
    # must be reconciled before another order can be placed.
    conflicting = [
        o for o in broker.open_orders()
        if str(o.get("symbol", "")).upper() == symbol
        and str(o.get("side", "")).lower() == "sell"
        and not ((state.get("protective_stop_order_id") and o.get("id") == state["protective_stop_order_id"])
                 or (state.get("protective_stop_client_order_id")
                     and o.get("client_order_id") == state["protective_stop_client_order_id"]))
    ]
    if conflicting:
        return _write_and_return("alpaca_paper_position_monitor", {
            "paper_only": True, "action": "exit_blocked_untracked_sell_orders",
            "reason": "unresolved_sell_order", "symbol": symbol,
            "timestamp_et": now_et.isoformat(),
        }, timestamp_tag)
    protective = _protective_snapshot(broker, state)

    if symbol not in open_positions:
        protective_status = str(protective.get("status", "")).lower()
        if protective_status == "filled":
            _save_protective_snapshot(state, protective)
            filled_qty = _safe_float(protective.get("filled_qty"))
            exit_fill_price = _safe_float(protective.get("filled_avg_price"))
            client_id = str(protective.get("client_order_id", "")) or str(
                state.get("protective_stop_client_order_id", "")
            )
            result = {
                "paper_only": True,
                "order_kind": "protective_stop_sell",
                "final_order": protective,
            }
            _record_closed_state(
                state,
                reason="stop_loss_broker",
                now_et=now_et,
                client_order_id=client_id,
                filled_qty=filled_qty,
                exit_fill_price=exit_fill_price,
                order_status=protective_status,
                order_result=result,
            )
            return _write_and_return(
                "alpaca_paper_position_monitor",
                {
                    "paper_only": True,
                    "action": "reconciled_closed_position",
                    "reason": "protective_stop_filled",
                    "symbol": symbol,
                    "exit_fill_price": exit_fill_price,
                    "realized_pnl": state.get("realized_pnl"),
                    "timestamp_et": now_et.isoformat(),
                },
                timestamp_tag,
            )

        # An orphaned resting stop is not safe merely because the position
        # disappeared. Confirm its cancellation before marking reconciliation
        # complete; otherwise it could sell after the position is gone.
        if state.get("protective_stop_order_id") or state.get("protective_stop_client_order_id"):
            if protective_status not in {"canceled", "cancelled", "expired", "rejected"}:
                protective = _cancel_protective_stop(broker, state, confirm=confirm)
                protective_status = str(protective.get("status", "")).lower()
            if protective_status not in {"canceled", "cancelled", "expired", "rejected"}:
                state["protective_stop_error"] = "stop cancellation unconfirmed during reconciliation"
                save_open_position_state(state)
                return _write_and_return(
                    "alpaca_paper_position_monitor",
                    {
                        "paper_only": True,
                        "action": "reconciliation_blocked_unconfirmed_stop",
                        "symbol": symbol,
                        "protective_order": protective,
                        "timestamp_et": now_et.isoformat(),
                    },
                    timestamp_tag,
                )
            _save_protective_snapshot(state, protective)

        # A missing position alone is not proof of a fill. Retain the
        # record and block new entries while the broker history is ambiguous.
        return report("reconciliation_required", "broker_flat_without_confirmed_exit")

    broker_qty = float(quantity(open_positions[symbol].get("qty")))
    if protective.get("status") == "filled":
        return report("awaiting_broker_position_reconciliation", "stop_filled_position_still_visible")
    if quantity(broker_qty) != quantity(state["qty"]):
        return report("reconciliation_required", "broker_quantity_differs_from_entry")

    # Never carry a strategy position into a later trading date.
    signal_date = str(state.get("signal_date", ""))
    stale_overnight = bool(signal_date and signal_date != str(now_et.date()))

    try:
        protective = _ensure_protective_stop(
            broker,
            state,
            qty=broker_qty,
            confirm=confirm,
        )
    except Exception as exc:  # noqa: BLE001
        state["protective_stop_status"] = "repair_failed"
        state["protective_stop_error"] = type(exc).__name__
        save_open_position_state(state)
        protective = {}

    if protective.get("status") == "filled":
        return report("awaiting_broker_position_reconciliation", "stop_filled_during_repair")
    cutoff = _market_cutoff_et(broker, now_et)
    if cutoff is None:
        return report("reconciliation_required", "market_closed_or_cutoff_unknown")
    eod_due = now_et >= cutoff

    latest = None
    data_stale = False
    data_error = ""
    # A discretionary data fetch must never delay a time-critical flatten.
    if not (stale_overnight or eod_due or state.get("recovery_only")):
        try:
            data = fetch_intraday_data(
                [symbol],
                period=period,
                interval=CONFIG.interval,
                timezone=CONFIG.timezone,
            )
            data = add_indicators(data)
            capture_frame(data, "monitor")
            symbol_data = data[data["symbol"] == symbol].sort_values("timestamp")
            latest = _latest_completed_row(symbol_data, now_et)
            data_stale = latest is None
            if latest is not None:
                expected = _expected_completed_timestamp(now_et).floor("min")
                actual = pd.Timestamp(latest["timestamp"])
                data_stale = actual != expected
        except Exception as exc:  # noqa: BLE001
            data_error = type(exc).__name__
            data_stale = True

    stop_loss = _safe_float(state.get("stop_loss") or state.get("stop_loss_preview"))
    take_profit = _safe_float(state.get("take_profit") or state.get("take_profit_preview"))

    exit_reason = None
    if state.get("recovery_only"):
        exit_reason = "orphaned_strategy_position_without_state"
    elif stale_overnight:
        exit_reason = "stale_overnight_position"
    elif eod_due:
        exit_reason = "end_of_day"
    elif latest is not None and not data_stale:
        exit_reason = _bar_exit(latest, state)

    if protective.get("status") == "pending_new" and not exit_reason:
        return report("reconciliation_required", "protective_stop_pending_acceptance")
    if not protective and not exit_reason:
        return report("reconciliation_required", "protective_stop_not_verified")
    if exit_reason is None:
        return _write_and_return(
            "alpaca_paper_position_monitor",
            {
                "paper_only": True,
                "action": "none",
                "reason": "stale_market_data" if data_stale else "no_exit_condition_met",
                "symbol": symbol,
                "evaluated_bar": str(latest["timestamp"]) if latest is not None else None,
                "expected_bar": str(_expected_completed_timestamp(now_et)),
                "last_close": float(latest["close"]) if latest is not None else None,
                "exit_comparison": _exit_comparison(latest, state, stale=data_stale),
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "protective_stop_status": protective.get("status"),
                "market_cutoff_et": cutoff.isoformat() if cutoff is not None else None,
                "data_error_type": "market_data_fetch_error" if data_error else None,
                "data_error": data_error or None,
                "timestamp_et": now_et.isoformat(),
            },
            timestamp_tag,
        )

    # Cancel the resting protective stop before a discretionary market exit to
    # avoid a later oversell. If it filled during cancellation, reconciliation
    # below will observe no remaining broker position.
    if confirm != EXIT_CONFIRM_VALUE or not broker.exit_submission_enabled():
        return report("exit_blocked_unauthorized", "exit_disabled_protection_preserved")
    decision_at = pd.Timestamp.now(tz=CONFIG.timezone).isoformat()
    broker.assert_account_can_trade()
    protective_cancel = _cancel_protective_stop(broker, state, confirm=confirm)
    cancel_status = str(protective_cancel.get("status", "")).lower()

    # A cancel request is not a confirmed cancellation. If Alpaca times out
    # or still has the stop pending, placing a second SELL risks an oversell.
    if state.get("protective_stop_order_id") or state.get("protective_stop_client_order_id"):
        if cancel_status not in {"canceled", "cancelled", "expired", "rejected", "filled"}:
            state["protective_stop_error"] = "protective cancellation not confirmed"
            save_open_position_state(state)
            return _write_and_return(
                "alpaca_paper_position_monitor",
                {
                    "paper_only": True,
                    "action": "exit_blocked_unconfirmed_protective_cancel",
                    "symbol": symbol,
                    "exit_reason": exit_reason,
                    "protective_cancel": protective_cancel,
                    "timestamp_et": now_et.isoformat(),
                },
                timestamp_tag,
            )
    else:
        # A missing local stop ID does not prove that no stop is working.
        open_sell_orders = [
            order for order in broker.open_orders()
            if str(order.get("symbol", "")).upper() == symbol
            and str(order.get("side", "")).lower() == "sell"
        ]
        if open_sell_orders:
            return _write_and_return(
                "alpaca_paper_position_monitor",
                {
                    "paper_only": True,
                    "action": "exit_blocked_untracked_sell_orders",
                    "symbol": symbol,
                    "open_sell_count": len(open_sell_orders),
                    "timestamp_et": now_et.isoformat(),
                },
                timestamp_tag,
            )

    if number(protective_cancel.get("filled_qty", 0)) > 0 and cancel_status != "filled":
        return report("reconciliation_required", "partial_protective_fill")
    if any(o.get("symbol") == symbol and o.get("side") == "sell" for o in broker.open_orders()):
        return report("exit_blocked_untracked_sell_orders", "remaining_sell_order_after_cancel")
    remaining_before_exit = {
        str(position.get("symbol", "")).upper(): position
        for position in broker.open_positions()
    }
    qty = float(quantity(remaining_before_exit[symbol]["qty"])) if symbol in remaining_before_exit else 0

    if qty <= 0:
        protective_after = _protective_snapshot(broker, state)
        if str(protective_after.get("status", "")).lower() != "filled":
            return report("reconciliation_required", "position_disappeared_without_stop_fill")
        filled_qty = _safe_float(protective_after.get("filled_qty"))
        exit_fill_price = _safe_float(protective_after.get("filled_avg_price"))
        client_id = str(protective_after.get("client_order_id", ""))
        result = {
            "paper_only": True,
            "order_kind": "protective_stop_sell",
            "final_order": protective_after,
        }
        _record_closed_state(
            state,
            reason="stop_loss_broker",
            now_et=now_et,
            client_order_id=client_id,
            filled_qty=filled_qty,
            exit_fill_price=exit_fill_price,
            order_status="filled",
            order_result=result,
            evaluated_bar=str(latest["timestamp"]) if latest is not None else "",
            evaluated_close=float(latest["close"]) if latest is not None else None,
        )
        return _write_and_return(
            "alpaca_paper_position_monitor",
            {
                "paper_only": True,
                "action": "reconciled_closed_position",
                "reason": "position_closed_during_protective_cancel",
                "symbol": symbol,
                "protective_cancel": protective_cancel,
                "timestamp_et": now_et.isoformat(),
            },
            timestamp_tag,
        )

    # A filled protective stop is itself the exit. Broker position snapshots
    # may lag the fill briefly; never add a market SELL in that interval.
    if cancel_status == "filled":
        return _write_and_return(
            "alpaca_paper_position_monitor",
            {
                "paper_only": True,
                "action": "awaiting_broker_position_reconciliation",
                "reason": "protective_stop_filled_but_broker_position_still_visible",
                "symbol": symbol,
                "protective_order": protective_cancel,
                "timestamp_et": now_et.isoformat(),
            },
            timestamp_tag,
        )

    if quantity(qty) != quantity(state["qty"]):
        return report("reconciliation_required", "position_changed_during_cancel")
    client_order_id = f"paper-exit-{symbol}-{state.get('signal_date', '')}"
    state["exit_intent"] = {
        "client_order_id": client_order_id, "reason": exit_reason,
        "evaluated_bar": str(latest["timestamp"]) if latest is not None else "",
        "evaluated_close": float(latest["close"]) if latest is not None else None,
        "decision_at": decision_at,
    }
    save_open_position_state(state)
    order_result = broker.submit_market_sell(
        symbol=symbol,
        qty=qty,
        confirm=confirm,
        client_order_id=client_order_id,
    )
    final_order = order_result.get("final_order", {})
    final_status = str(final_order.get("status", "")).lower()
    if final_order.get("client_order_id"):
        state["exit_intent"]["client_order_id"] = client_order_id = final_order["client_order_id"]
        save_open_position_state(state)
    filled_qty = _safe_float(final_order.get("filled_qty"))
    exit_fill_price = _safe_float(final_order.get("filled_avg_price"))

    remaining_positions = {
        str(position.get("symbol", "")).upper(): position
        for position in broker.open_positions()
    }
    remaining_qty = float(quantity(remaining_positions[symbol]["qty"])) if symbol in remaining_positions else 0

    if remaining_qty > 0:
        state["last_exit_attempt"] = {
            "reason": exit_reason,
            "timestamp_et": now_et.isoformat(),
            "order": order_result,
            "filled_qty": filled_qty,
            "remaining_qty": remaining_qty,
        }
        save_open_position_state(state)

        # Do not place a competing stop while an accepted market sell can
        # still execute. A terminal partial fill needs explicit accounting.
        if (final_status in INACTIVE and number(final_order.get("filled_qty")) >= 0
                and number(remaining_qty) + number(filled_qty) == quantity(state["qty"])):
            try:
                _ensure_protective_stop(broker, state, qty=remaining_qty, confirm=confirm)
            except Exception as exc:
                state["protective_stop_status"] = "repair_failed_after_partial_exit"
                state["protective_stop_error"] = type(exc).__name__
                save_open_position_state(state)

        return _write_and_return(
            "alpaca_paper_position_monitor",
            {
                "paper_only": True,
                "action": "exit_pending_or_partial",
                "reason": exit_reason,
                "symbol": symbol,
                "order_status": final_status,
                "filled_qty": filled_qty,
                "remaining_qty": remaining_qty,
                "order_result": order_result,
                "timestamp_et": now_et.isoformat(),
            },
            timestamp_tag,
        )

    if final_status != "filled" or filled_qty != qty or exit_fill_price <= 0:
        return report("exit_pending_or_partial", "flat_snapshot_without_full_exit_fill")
    _record_closed_state(
        state,
        reason=exit_reason,
        now_et=now_et,
        client_order_id=client_order_id,
        filled_qty=filled_qty,
        exit_fill_price=exit_fill_price,
        order_status=final_status,
        order_result=order_result,
        evaluated_bar=str(latest["timestamp"]) if latest is not None else "",
        evaluated_close=float(latest["close"]) if latest is not None else None,
    )

    return _write_and_return(
        "alpaca_paper_position_monitor",
        {
            "paper_only": True,
            "action": "closed_position",
            "reason": exit_reason,
            "symbol": symbol,
            "qty": filled_qty,
            "entry_fill_price": state.get("entry_fill_price"),
            "realized_pnl": state.get("realized_pnl"),
            "evaluated_bar": str(latest["timestamp"]) if latest is not None else None,
            "evaluated_close": float(latest["close"]) if latest is not None else None,
            "exit_fill_price": exit_fill_price or None,
            "exit_order_submitted_at": order_result.get("submitted_order", {}).get("submitted_at"),
            "exit_order_filled_at": final_order.get("filled_at"),
            "protective_cancel": protective_cancel,
            "order_result": order_result,
            "timestamp_et": now_et.isoformat(),
        },
        timestamp_tag,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Alpaca paper position monitor. Paper only. No live trading."
    )
    parser.add_argument("--period", default=CONFIG.period)
    parser.add_argument("--confirm", default="")
    args = parser.parse_args()

    result = run_position_monitor(period=args.period, confirm=args.confirm)
    from daytrading.diagnostics import ALERT_ACTIONS
    return int(result.get("action") in ALERT_ACTIONS)


if __name__ == "__main__":
    raise SystemExit(main())
