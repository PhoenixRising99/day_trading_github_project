"""Offline, chronological comparison of pre-existing shadow policies.

Accepts a local export of regular-session 5-minute OHLCV and the corresponding
Alpaca exchange calendar. There are no credentials or order calls. Each test
day starts with exactly four earlier sessions, matching the 5d scanner.
"""
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from audit.shadow import ET, run_session, summarize
from audit.shadow_archive import COLS
from daytrading.config import WATCHLIST
from daytrading.indicators import add_indicators


def _et(value):
    ts = pd.Timestamp(value)
    return ts.tz_localize(ET) if ts.tzinfo is None else ts.tz_convert(ET)


def session_windows(raw, calendar, *, start, end, length=5):
    """Yield a complete trailing window ending on each date, or a missing window."""
    if length < 1:
        raise ValueError("Expected a positive session count.")
    if len(calendar) != len({r["date"] for r in calendar}):
        raise ValueError("Duplicate exchange dates.")
    raw = raw.loc[raw["symbol"].isin(WATCHLIST), COLS].copy()
    raw["timestamp"] = pd.to_datetime(raw.timestamp, utc=True).dt.tz_convert(ET)
    by_day = dict(tuple(raw.groupby(raw.timestamp.dt.date)))
    history = []
    for session in sorted(calendar, key=lambda r: r["date"]):
        day = date.fromisoformat(session["date"])
        if day > end:
            break
        opening, closing = _et(session["open"]), _et(session["close"])
        expected = pd.MultiIndex.from_product(
            [pd.date_range(opening, closing, freq="5min", inclusive="left"), WATCHLIST])
        data = by_day.get(day)
        if (data is None or len(data) != len(expected)
                or len(expected.difference(pd.MultiIndex.from_frame(data[["timestamp", "symbol"]])))
                or not np.isfinite(data[COLS[2:]]).all().all()
                or not data[COLS[2:]].gt(0).all().all()
                or not data["low"].le(data[["open", "close"]].min(axis=1)).all()
                or not data["high"].ge(data[["open", "close"]].max(axis=1)).all()):
            data = None
        history = (history + [data])[-length:]
        if day < start:
            continue
        complete = len(history) == length and all(frame is not None for frame in history)
        yield day, closing, pd.concat(history, ignore_index=True) if complete else None


# Alpaca forward-split announcements for the fixed watchlist, November 2019
# through December 18, 2026. The forward runner requests split-adjusted bars.
SPLITS = (("AAPL", date(2020, 8, 31), 4), ("NVDA", date(2021, 7, 20), 4),
          ("AMZN", date(2022, 6, 6), 20), ("GOOGL", date(2022, 7, 18), 20),
          ("NVDA", date(2024, 6, 10), 10))


def adjust_raw_window(window, day):
    """Convert earlier sessions to the share basis available on the decision date."""
    first = window.timestamp.min().date()
    crossings = [(name, ex, ratio) for name, ex, ratio in SPLITS if first < ex <= day]
    if not crossings:
        return window
    prices = ["open", "high", "low", "close"]
    frame = window.astype({col: float for col in prices})
    for name, ex, ratio in crossings:
        mask = frame.symbol.eq(name) & frame.timestamp.dt.date.lt(ex)
        frame.loc[mask, prices] /= ratio
        frame.loc[mask, "volume"] *= ratio
    return frame


def study(raw, calendar, *, start, end, costs=(0, 2, 5)):
    """Exclude incomplete sessions and warmups equally for every policy."""
    results = {bps: [] for bps in costs}
    for day, closing, window in session_windows(raw, calendar, start=start, end=end):
        if window is None:
            for days in results.values():
                days.append({"date": str(day), "status": "missing_session_or_warmup", "policies": {}})
            continue
        frame = add_indicators(window)
        for bps, days in results.items():
            days.append(run_session(frame, day, closing, cost_bps=bps))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--split", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, default=Path("audit_outputs/chronological.json"))
    args = parser.parse_args()
    if not args.start < args.split <= args.end:
        parser.error("Expected start < split <= end.")
    calendar = json.loads((args.directory / "calendar.json").read_text())
    if not calendar or min(c["date"] for c in calendar) > str(args.start) or max(
            c["date"] for c in calendar) < str(args.end):
        parser.error("Calendar does not span requested period.")
    raw = pd.concat([pd.read_csv(f, names=COLS, header=None, float_precision="round_trip")
                     for f in sorted(args.directory.glob("*.csv"))], ignore_index=True)
    simulations = study(raw, calendar, start=args.start, end=args.end)
    summaries = {}
    for bps, days in simulations.items():
        summaries[bps] = {
            name: summarize(rows, cost_bps=bps, source="historical input")
            for name, rows in (("all", days),
                               ("before_split", [d for d in days if d["date"] < str(args.split)]),
                               ("from_split", [d for d in days if d["date"] >= str(args.split)]))
        }
    report = {"start": str(args.start), "end": str(args.end), "split": str(args.split),
              "summary_by_cost_bps_per_side": summaries, "sessions_by_cost_bps_per_side": simulations}
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    main()
