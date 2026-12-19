"""Read-only shadow policy comparison. No broker order calls.

Daily prospective research protocol: reconstruct the just-completed session
from yfinance OHLCV (same source as production, not the original snapshots).
All four policies evaluate identical completed bars and use identical modeled
fills. This is a daily retrospective simulation, NOT actual execution or
point-in-time observation; live decision snapshots are captured separately.
"""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from audit.exchange_calendar import completed_sessions
from daytrading.config import CONFIG, STRATEGY_PARAMS, WATCHLIST
from daytrading.data_fetch import fetch_intraday_data
from daytrading.indicators import add_indicators
from daytrading.strategy import (
    calculate_position_size, calculate_stop_and_target, evaluate_long_setup,
    is_entry_window, momentum_exit_signal,
)

ET = ZoneInfo(CONFIG.timezone)
POLICIES = {
    "A_control": (12, False),
    "B_volume_confirmation": (12, True),
    "C_min_score_13": (13, False),
    "D_min_score_14": (14, False),
}


def run_session(frame: pd.DataFrame, session_date: date, close: datetime, *,
                cost_bps: float = 5.0) -> dict:
    """One independent simulated trade per policy, same bar data and friction."""
    if not np.isfinite(cost_bps) or not 0 <= cost_bps < 10000:
        raise ValueError("Invalid modeled cost.")
    cost = cost_bps / 10000
    cutoff = pd.Timestamp(close).tz_convert(ET) - pd.Timedelta(minutes=5)
    session = frame[frame["timestamp"].dt.date.eq(session_date)].copy()
    session = session.sort_values(["timestamp", "symbol"])
    if session.duplicated(["timestamp", "symbol"]).any():
        return {"date": session_date.isoformat(), "status": "duplicate_bars", "policies": {}}
    prices = session[["open", "high", "low", "close", "volume"]]
    valid = (np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1)
             & prices["low"].le(prices[["open", "close"]].min(axis=1))
             & prices["high"].ge(prices[["open", "close"]].max(axis=1)))
    session = session.loc[valid]
    # Match actual scheduler: wall-clock scans at 10:15–10:55 ET see the
    # preceding 5-minute bar. The original strategy rejects 10:10 as outside
    # its candle-time entry window. Do not silently extend the control window.
    stamps = pd.date_range(
        pd.Timestamp(datetime.combine(session_date, time(10, 10), ET)),
        pd.Timestamp(datetime.combine(session_date, time(10, 50), ET)),
        freq="5min",
    )
    rows = {ts: group for ts, group in session.groupby("timestamp")}
    # Refuse to label incomplete data a no-signal day.
    required = pd.date_range(
        pd.Timestamp(datetime.combine(session_date, time(9, 30), ET)),
        min(cutoff, stamps[-1]), freq="5min",
    )
    missing = []
    for ts in required:
        group = rows.get(ts)
        available = set() if group is None else set(group.loc[group["volume"] > 0, "symbol"])
        absent = sorted(set(WATCHLIST) - available)
        if absent:
            missing.append({"bar": ts.isoformat(), "symbols": absent})
    if missing:
        return {"date": session_date.isoformat(), "status": "incomplete_market_data",
                "missing_bars": missing, "policies": {}}
    # Calculate each decision once so all policies see identical scored
    # candidates. This also makes longer chronological replays cheaper.
    ranked = {}
    for ts in stamps:
        if not is_entry_window(ts):
            continue
        candidates = []
        for _, row in rows[ts].iterrows():
            if row["symbol"] not in WATCHLIST:
                continue
            setup = evaluate_long_setup(row, STRATEGY_PARAMS)
            if setup["raw_signal"]:
                candidates.append((row, setup))
        ranked[ts] = sorted(candidates, key=lambda item: (
            -item[1]["score"], -round(float(item[0]["volume_ratio"]), 2), str(item[0]["symbol"])))
    results = {}
    for name, (min_score, require_volume) in POLICIES.items():
        selected = None
        for ts, ranked_rows in ranked.items():
            candidates = [(row, setup) for row, setup in ranked_rows
                          if setup["score"] >= min_score
                          and (not require_volume or "volume_confirmation" in setup["passed"])]
            if not candidates:
                continue
            row, setup = candidates[0]
            symbol = str(row["symbol"])
            execution_time = ts + pd.Timedelta(minutes=5)
            execution = rows.get(execution_time)
            if execution is None or symbol not in set(execution["symbol"]):
                return {"date": session_date.isoformat(), "status": "incomplete_entry_data",
                        "symbol": symbol, "missing_bar": execution_time.isoformat(), "policies": {}}
            execution = execution.loc[execution["symbol"].eq(symbol)].iloc[0]
            # Signal bar is complete. The next open plus modeled costs sets the
            # entry, with the original preview stop/target distances preserved.
            preview = float(row["close"]) * (1 + CONFIG.slippage_pct)
            stop_preview, target_preview = calculate_stop_and_target(row, preview, CONFIG)
            qty = calculate_position_size(CONFIG.account_size, preview, stop_preview, CONFIG)
            if qty <= 0:
                continue
            entry = float(execution["open"]) * (1 + cost)
            # Match the paper order budget, including opening price movement.
            notional = min(round(qty * preview, 2), CONFIG.account_size * CONFIG.max_position_size_pct)
            qty = round(notional / entry, 9)
            stop = entry - (preview - stop_preview)
            target = entry + (target_preview - preview)
            selected = {"symbol": symbol, "setup_score": setup["score"],
                        "volume_confirmed": "volume_confirmation" in setup["passed"],
                        "signal_bar": ts.isoformat(), "entry_at": execution_time.isoformat(),
                        "entry_price": entry, "qty": qty, "stop": stop, "target": target}
            break
        if selected is None:
            results[name] = {"status": "no_signal", "modeled_pnl": 0.0}
            continue

        symbol = selected["symbol"]
        entry_time = pd.Timestamp(selected["entry_at"]).tz_convert(ET)
        exit_price, reason, exit_time = None, None, None
        bars = session.loc[session["symbol"].eq(symbol)].sort_values("timestamp")
        for ts in pd.date_range(entry_time, cutoff, freq="5min"):
            matching = bars.loc[bars["timestamp"].eq(ts) & bars["volume"].gt(0)]
            if len(matching) != 1:
                return {"date": session_date.isoformat(), "status": "incomplete_exit_data",
                        "missing_bar": ts.isoformat(), "symbol": symbol, "policy": name,
                        "policies": {}}
            candle = matching.iloc[0]
            if ts >= cutoff:
                # At the actual strategy's cutoff, execute at that bar's open.
                reason, exit_price, exit_time = "end_of_day", float(candle["open"]), ts
                break
            if float(candle["low"]) <= selected["stop"]:
                reason, exit_price, exit_time = (
                    "modeled_protective_stop", min(float(candle["open"]), selected["stop"]), ts
                )
                break
            if ts + pd.Timedelta(minutes=5) == cutoff:
                continue  # The cutoff takes priority over discretionary exits.
            if float(candle["high"]) >= selected["target"]:
                reason = "take_profit"
            else:
                exit_now, exit_reason = momentum_exit_signal(candle)
                reason = exit_reason if exit_now else None
            if reason:
                following = bars.loc[bars["timestamp"].eq(ts + pd.Timedelta(minutes=5))
                                     & bars["volume"].gt(0)]
                if following.empty:
                    return {"date": session_date.isoformat(), "status": "incomplete_exit_data",
                            "policies": {}}
                exit_price = float(following.iloc[0]["open"])
                exit_time = following.iloc[0]["timestamp"]
                break
        if exit_price is None:
            return {"date": session_date.isoformat(), "status": "incomplete_exit_data", "policies": {}}
        exit_price *= 1 - cost
        results[name] = {"status": "simulated_trade", **selected,
                         "exit_reason": reason, "exit_at": exit_time.isoformat(),
                         "exit_price": round(exit_price, 5),
                         "modeled_pnl": round((exit_price - selected["entry_price"])
                                              * selected["qty"], 6)}
    return {"date": session_date.isoformat(), "status": "complete", "policies": results}


def summarize(days: list[dict], *, cost_bps=5, source="retrospective yfinance") -> dict:
    complete = [d for d in days if d["status"] == "complete"]
    summaries = {}
    for name in POLICIES:
        trades = [d["policies"][name] for d in complete]
        summaries[name] = {
            "simulated_trades": sum(t["status"] == "simulated_trade" for t in trades),
            "wins": sum(t["modeled_pnl"] > 0 for t in trades),
            "losses": sum(t["modeled_pnl"] < 0 for t in trades),
            "no_signal_days": sum(t["status"] == "no_signal" for t in trades),
            "modeled_pnl": round(sum(t["modeled_pnl"] for t in trades), 6),
        }
    return {"complete_sessions": len(complete), "incomplete_sessions": len(days)-len(complete),
            "policies": summaries, "model": f"{source} five-minute bars, "
            f"{cost_bps} bps each way, up to one trade per policy per day, no orders",
            "strategy_selection_authorized": False}


def attach_observed_entries(days, events):
    """Explain divergence without treating retrospective fills as executions."""
    actual = {}
    for event in events:
        if event.get("kind") == "entry" and event.get("outcome") == "entry_filled":
            signal = event.get("selected_signal") or {}
            actual[event["timestamp_et"][:10]] = (signal.get("symbol"), signal.get("data_timestamp"))
    matching = 0
    comparable = 0
    for day in days:
        date_key = day["date"]
        if date_key not in actual:
            continue
        symbol, signal_bar = actual[date_key]
        control = day.get("policies", {}).get("A_control")
        match = None
        if control and symbol and signal_bar:
            comparable += 1
            match = bool(control.get("symbol") == symbol
                         and pd.Timestamp(control.get("signal_bar")) == pd.Timestamp(signal_bar))
            matching += int(match)
        day["observed_entry"] = {"symbol": symbol, "signal_bar": signal_bar, "control_matches": match}
    return {"observed": sum("observed_entry" in d for d in days), "comparable": comparable,
            "same_symbol_and_bar": matching}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 11, 24))
    parser.add_argument("--end", type=date.fromisoformat, default=datetime.now(ET).date())
    parser.add_argument("--output", type=Path, default=Path("audit_outputs/shadow.json"))
    parser.add_argument("--recover-snapshots", action="store_true",
                        help="Supplement absent historical bars from bounded archived production frames.")
    args = parser.parse_args()
    # Keep the comparison window fixed and recover recently missed scheduled
    # runs. yfinance's intraday history is limited; never claim missing dates
    # were evaluated. The workflow runs weekly as well as daily.
    sessions = completed_sessions(args.start, args.end)
    days = []
    recovery = {"enabled": args.recover_snapshots, "bars_added": 0}
    def evaluate(raw):
        results = []
        available_days = sorted(raw["timestamp"].dt.date.unique())
        for day, close in sessions.items():
            d = date.fromisoformat(day)
            warmup = [x for x in available_days if x <= d][-5:]
            if len(warmup) < 5 or d not in warmup:
                results.append({"date": day, "status": "missing_warmup_or_session", "policies": {}})
                continue
            frame = add_indicators(raw[raw["timestamp"].dt.date.isin(warmup)].copy())
            results.append(run_session(frame, d, datetime.fromisoformat(close)))
        return results
    if sessions:
        raw = fetch_intraday_data(WATCHLIST, period="60d", interval=CONFIG.interval,
                                  timezone=CONFIG.timezone)
        days = evaluate(raw)
        if args.recover_snapshots:
            incomplete = [date.fromisoformat(d["date"]) for d in days if d["status"] != "complete"]
            recovery["original_complete_sessions"] = len(days) - len(incomplete)
            if incomplete:
                from tempfile import TemporaryDirectory
                from audit.shadow_archive import download_snapshots, supplement
                # Include nearby later session snapshots that carry prior-day
                # warmup bars; downloads are capped and failures are explicit.
                all_dates = [date.fromisoformat(d) for d in sessions]
                requested = [d for d in all_dates
                             if any(0 <= (d - missing).days <= 7 for missing in incomplete)]
                with TemporaryDirectory() as tmp:
                    paths, download = download_snapshots(requested, Path(tmp))
                    repaired, details = supplement(
                        raw, paths, timezone_name=CONFIG.timezone,
                        relevant_dates=incomplete,
                    )
                    recovery.update(download)
                    recovery.update(details)
                    # Preserve already-complete primary results, only re-evaluate
                    # dates previously excluded for data gaps.
                    if details["bars_added"]:
                        rerun = {d["date"]: d for d in evaluate(repaired)}
                        days = [
                            ({**rerun[d["date"]], "data_source": "yfinance_plus_archived_bars"}
                             if d["status"] != "complete" else {**d, "data_source": "yfinance"})
                            for d in days
                        ]
            recovery["recovered_complete_sessions"] = (
                sum(d["status"] == "complete" for d in days)
                - recovery["original_complete_sessions"]
            )
    from audit.entry_coverage import load_events
    agreement = attach_observed_entries(days, load_events())
    report = {"summary": summarize(days), "entry_agreement": agreement, "sessions": days, "snapshot_recovery": recovery}
    print("SHADOW_SNAPSHOT_RECOVERY=" + json.dumps(recovery), flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print("SHADOW_RESEARCH=" + json.dumps(report["summary"]), flush=True)
    if any(d["status"] != "complete" for d in days):
        print("::warning::Some shadow sessions lack complete data; excluded from comparison.")


if __name__ == "__main__":
    main()
