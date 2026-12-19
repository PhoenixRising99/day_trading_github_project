"""Read-only report of broker scanner coverage and accepted setup quality.

Uses only persisted per-cycle diagnostics. Missing data are classified as
unobserved, NEVER as confirmation of zero signals.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from daytrading.diagnostics import DIAGNOSTICS_DIR, GAP_THRESHOLD_MINUTES
from daytrading.config import WATCHLIST

ET = ZoneInfo("America/New_York")
SLOTS = [f"10:{m:02d}" for m in range(15, 60, 5)]


def load_events(directory: Path = DIAGNOSTICS_DIR) -> list[dict]:
    events = []
    if not directory.is_dir():
        return events
    for path in sorted(directory.glob("*.jsonl")):
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Corrupt audit row at {path}:{i}: {exc}") from exc
    return events


def monitoring_gaps(events):
    """Recalculate from timestamps, including gaps that ended with an exit."""
    previous = None
    gaps = []
    for event in sorted((e for e in events if e.get("kind") == "monitor"),
                        key=lambda e: e["timestamp_utc"]):
        if (previous and previous.get("state_open_after")
                and previous.get("state_signal_date") == event.get("state_signal_date")
                and previous.get("symbol") == event.get("symbol")):
            age = (datetime.fromisoformat(event["timestamp_utc"]) -
                   datetime.fromisoformat(previous["timestamp_utc"])).total_seconds() / 60
            if age >= GAP_THRESHOLD_MINUTES:
                gaps.append({"symbol": event["symbol"], "from": previous["timestamp_et"],
                             "to": event["timestamp_et"], "minutes": round(age, 2)})
        previous = event
    return gaps


def complete_scan(e):
    rows = e.get("scan_summary") or []
    context = e.get("market_data_alignment") or {}
    expected = context.get("expected_data_timestamp")
    if expected and (context.get("spy_context_timestamp") != expected
                     or any(r.get("data_timestamp") != expected for r in rows)):
        return False
    return (len(rows) == len(WATCHLIST) and {r.get("symbol") for r in rows} == set(WATCHLIST)
            and context.get("market_context_aligned") and not context.get("missing_or_stale_symbols")
            and all(r.get("aligned_to_expected_bar") and r.get("input_complete", True)
                    and r.get("reason") != "missing_indicator" for r in rows))


def _scan_slot(event):
    # A slow scan can finish after the next boundary. Attribute it to
    # the candle actually examined, never to the later write timestamp.
    expected = (event.get("market_data_alignment") or {}).get("expected_data_timestamp")
    if expected:
        return (datetime.fromisoformat(expected).astimezone(ET) + timedelta(minutes=5)).strftime("%H:%M")
    stamp = datetime.fromisoformat(event["timestamp_et"]).astimezone(ET)
    return f"{stamp.hour:02d}:{stamp.minute // 5 * 5:02d}"


def summarize_coverage(events: list[dict], expected_sessions=None) -> dict:
    by_day = defaultdict(list)
    for event in events:
        if event.get("kind") != "entry":
            continue
        timestamp = event.get("timestamp_et")
        if not timestamp:
            continue
        stamp = datetime.fromisoformat(timestamp).astimezone(ET)
        by_day[stamp.date().isoformat()].append(event)
    noncalendar_dates = []
    if expected_sessions is not None:
        allowed = set(expected_sessions)
        noncalendar_dates = sorted(set(by_day) - allowed)
        by_day = defaultdict(list, {d: rows for d, rows in by_day.items() if d in allowed})
    days = []
    for day in expected_sessions or []:
        by_day.setdefault(day, [])
    for day, entries in sorted(by_day.items()):
        entries.sort(key=lambda e: e.get("timestamp_et", ""))
        scans = [e for e in entries if e.get("scan_summary") is not None]
        filled = [e for e in entries if e.get("outcome") == "entry_filled"]
        blocked = [e for e in entries if str(e.get("outcome", "")).startswith(
            ("blocked_", "market_context_stale", "entry_not_filled")
        )]
        # The scanner stops once a trade was placed: later slots are not expected.
        stop_slot = _scan_slot(filled[0]) if filled else None
        expected = [slot for slot in SLOTS if not stop_slot or slot <= stop_slot]
        seen = {_scan_slot(e) for e in scans}
        complete = {_scan_slot(e) for e in scans if complete_scan(e)}
        unverified = [slot for slot in expected if slot not in complete]
        missed = [slot for slot in expected if slot not in seen]
        eligible_without_fill = []
        for e in scans:
            if e.get("outcome") == "entry_filled":
                continue
            for c in e.get("scan_summary") or []:
                if c.get("signal") is True and c.get("aligned_to_expected_bar"):
                    eligible_without_fill.append({
                        "timestamp_et": e.get("timestamp_et"),
                        "symbol": c.get("symbol"),
                        "reason": e.get("outcome"),
                    })
        unavailable = sum(bool((e.get("market_data_alignment") or {}).get(
            "missing_or_stale_symbols")) for e in scans)
        missing_context = sum(not (e.get("market_data_alignment") or {}).get(
            "market_context_aligned", False) for e in scans)
        coverage = (
            "missing_entire_session" if not entries else
            "complete_observed_no_signal" if not filled and not missed and not blocked
            and len(scans) >= len(expected) and all(e.get("outcome") == "no_active_signal" for e in entries)
            and not unavailable and not missing_context and not unverified and not eligible_without_fill
            else "trade_recorded" if filled else "incomplete_or_unverified"
        )
        days.append({
            "date": day,
            "entry_decisions": len(entries),
            "candidate_scans": len(scans),
            "order_filled": bool(filled),
            "expected_slots_until_first_trade": expected,
            "observed_slots": sorted(seen.intersection(SLOTS)),
            "missing_slots": missed,
            "unverified_scan_slots": unverified,
            "verified_scan_slots": len(expected) - len(unverified),
            "blocked_or_unfilled_evaluations": len(blocked),
            "scans_with_missing_or_stale_symbols": unavailable,
            "scans_with_unaligned_market_context": missing_context,
            "eligible_unfilled_candidates": eligible_without_fill,
            "coverage_classification": coverage,
            "outcomes": dict(Counter(e.get("outcome", "") for e in entries)),
        })
    return {
        "monitoring_gaps": monitoring_gaps(events),
        "scans_expected_through_fill": sum(len(d["expected_slots_until_first_trade"]) for d in days),
        "scans_verified_through_fill": sum(d["verified_scan_slots"] for d in days),
        "days_with_entry_records": sum(d["entry_decisions"] > 0 for d in days),
        "days_without_trades": sum(d["entry_decisions"] > 0 and not d["order_filled"] for d in days),
        "calendar_sessions_checked": len(expected_sessions) if expected_sessions is not None else None,
        "records_outside_completed_calendar_sessions": noncalendar_dates,
        "missing_entire_sessions": [d["date"] for d in days if d["coverage_classification"] == "missing_entire_session"],
        "fully_observed_no_signal_days": sum(
            d["coverage_classification"] == "complete_observed_no_signal" for d in days
        ),
        "days_unverified": sum(
            d["coverage_classification"] in {"incomplete_or_unverified", "missing_entire_session"} for d in days
        ),
        "eligible_unfilled_candidate_count": sum(
            len(d["eligible_unfilled_candidates"]) for d in days
        ),
        "historical_days_before_durable_logging": "not assessed; absence of events is unknown coverage",
        "days": days,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only paper scanner coverage report")
    parser.add_argument("--directory", type=Path, default=DIAGNOSTICS_DIR)
    parser.add_argument("--output", type=Path, default=Path("audit_outputs/entry_coverage.json"))
    parser.add_argument("--exchange-calendar", action="store_true",
                        help="Check every completed exchange session since durable logging began.")
    args = parser.parse_args()
    expected = None
    if args.exchange_calendar:
        from audit.exchange_calendar import completed_sessions, LOGGING_START
        expected = completed_sessions(LOGGING_START, datetime.now(ET).date())
    result = summarize_coverage(load_events(args.directory), expected)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("ENTRY_COVERAGE_JSON=" + json.dumps({
        key: val for key, val in result.items() if key != "days"
    }, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
