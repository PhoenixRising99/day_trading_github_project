"""Research-only repair of missing historical bars from archived live frames.

The archived files contain the same yfinance source as the retrospective
shadow replay. Only completed, positive-volume candles absent from the
historical download are inserted. Existing valid bars are never replaced.
This is not a point-in-time replay and does not claim actual broker fills.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

COLS = ["timestamp", "symbol", "open", "high", "low", "close", "volume"]
NAME = re.compile(r"^(?:entry|monitor)-(\d{8}T\d{12}Z)-[0-9a-f]+\.csv\.gz$")
MAX_RUNS = 20


def _normalized(frame, tz):
    frame = frame[COLS].copy()
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, errors="coerce").dt.tz_convert(tz)
    for col in COLS[2:]:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna(subset=COLS)
    frame = frame.loc[(frame["volume"] > 0) & (frame["high"] >= frame["low"])
                      & (frame["open"] > 0) & (frame["close"] > 0)]
    return frame.drop_duplicates(["timestamp", "symbol"], keep="first")


def supplement(raw, paths, *, timezone_name, relevant_dates):
    """Add only absent complete OHLCV rows; retain explicit per-day counts."""
    relevant_dates = set(relevant_dates)
    primary = _normalized(raw, timezone_name)
    known = set(zip(primary["timestamp"], primary["symbol"]))
    additions = []
    counts = {}
    bad = 0
    parsed = []
    for path in paths:
        match = NAME.match(path.name)
        if match:
            captured = datetime.strptime(match.group(1), "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
            parsed.append((captured, path))
    # Prefer earliest available completed observation of a missing bar.
    for captured, path in sorted(parsed, key=lambda item: (item[0], str(item[1]))):
        try:
            frame = _normalized(pd.read_csv(path, usecols=COLS, float_precision="round_trip"), timezone_name)
        except (ValueError, OSError, pd.errors.ParserError):
            bad += 1
            continue
        frame = frame.loc[
            frame["timestamp"].dt.date.isin(relevant_dates)
            & ((frame["timestamp"] + pd.Timedelta(minutes=5)) <= pd.Timestamp(captured))
        ]
        new = []
        for row in frame.itertuples(index=False, name=None):
            key = (row[0], row[1])
            if key not in known:
                known.add(key)
                new.append(row)
                d = row[0].date().isoformat()
                counts[d] = counts.get(d, 0) + 1
        if new:
            additions.append(pd.DataFrame(new, columns=COLS))
    if additions:
        primary = pd.concat([primary, *additions], ignore_index=True)
    return primary.sort_values(["timestamp", "symbol"]).reset_index(drop=True), {
        "bars_added": sum(counts.values()), "bars_added_by_date": counts,
        "snapshot_files_considered": len(parsed), "unreadable_snapshot_files": bad,
        "source": "archived completed yfinance OHLCV; existing primary bars preserved",
    }


def download_snapshots(session_dates, destination: Path):
    """Fetch bounded artifacts from completed production runs only.

    Later same-feed warmup files can recover an earlier missing candle. Never
    execute anything from an artifact. A failed download is disclosed rather
    than interpreted as proof of absence.
    """
    repo = os.environ["GITHUB_REPOSITORY"]
    endpoint = f"repos/{repo}/actions/artifacts"
    # The old newest-first cap counted afternoon and recovery jobs against
    # the same budget as the morning sessions containing all eight symbols.
    # Prefer one large main-branch session per day, then additional runs.
    candidates = []
    errors = []
    wanted = {d.isoformat() for d in session_dates}
    for page in range(1, 5) if wanted else ():
        try:
            payload = json.loads(subprocess.check_output(
                ["gh", "api", f"{endpoint}?per_page=100&page={page}"], text=True, timeout=30))
            artifacts = payload["artifacts"]
            for item in artifacts:
                run = item.get("workflow_run") or {}
                day = item["created_at"][:10]
                if (day in wanted and not item.get("expired") and run.get("head_branch") == "main"
                        and re.fullmatch(r"alpaca-paper-trading-session-\d+-\d+", item["name"])
                        and item["name"].split("-")[-2] == str(run.get("id"))):
                    candidates.append((day, item["size_in_bytes"], run["id"]))
            if len(artifacts) < 100 or artifacts[-1]["created_at"][:10] < min(wanted):
                break
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, KeyError, ValueError):
            errors.append({"page": page, "reason": "artifact_listing_failed"})
            break
    ids, extra, seen = [], [], set()
    for day, size, run_id in sorted(candidates, reverse=True):
        if day not in seen:
            ids.append(run_id)
            seen.add(day)
        else:
            extra.append((size, run_id))
    ids = list(dict.fromkeys(ids + [r for _, r in sorted(extra, reverse=True)]))
    for run_id in ids[:MAX_RUNS]:
        directory = destination / str(run_id)
        directory.mkdir(parents=True, exist_ok=True)
        try:
            result = subprocess.run(
                ["gh", "run", "download", str(run_id), "--repo", repo,
                 "--pattern", "alpaca-paper-trading-session-*", "--dir", str(directory)],
                capture_output=True, text=True, timeout=45,
            )
        except subprocess.TimeoutExpired:
            errors.append({"run_id": run_id, "reason": "artifact_download_timed_out"})
            continue
        if result.returncode:
            errors.append({"run_id": run_id, "reason": "artifact_unavailable"})
    return list(destination.rglob("market_snapshots/*.csv.gz")), {
        "runs_requested": len(ids[:MAX_RUNS]), "download_errors": errors,
        "max_runs": MAX_RUNS,
    }
