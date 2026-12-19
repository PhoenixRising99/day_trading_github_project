"""Score the fixed opening-hour study on local raw SIP exports. No network or orders."""
from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from audit.alternatives import CONTROL, compare_day
from audit.opening_hour import RECOVERY, WARMUP, metrics, study, summary
from audit.policy_study import adjust_raw_window, session_windows
from audit.shadow_archive import COLS
from daytrading.indicators import add_indicators

START = date(2020, 1, 2)
SPLIT = date(2024, 1, 2)
END = date(2026, 12, 18)
# Expected exchange sessions, including shortened sessions. Missing bars are
# allowed and explicitly excluded. Dropping calendar dates would hide gaps.
SESSIONS = {2020: 253, 2021: 252, 2022: 251, 2023: 250, 2024: 252, 2025: 250, 2026: 243}


def paired_days(raw, calendar, start, end):
    """Give the incumbent its usual four prior days and enforce common eligibility."""
    days = study(raw, calendar, start, end, raw_prices=True)
    windows = session_windows(raw, calendar, start=start, end=end)
    for result, (day, close, window) in zip(days, windows, strict=True):
        if result["date"] != str(day):
            raise ValueError("Mismatched exchange calendars.")
        if result["status"] != "complete":
            continue
        if window is None:
            raise ValueError(f"Unexpected missing control window on {day}.")
        frame = add_indicators(adjust_raw_window(window, day))
        control = compare_day(frame, day, close, scenarios=((5, 0),))
        if control["status"] != "complete":
            raise ValueError(f"Unexpected control exclusion on {day}.")
        result["control"] = control["scenarios"]["5bp_delay0"][CONTROL]
    return days


def daily_returns(complete):
    """USD per session including cash. Only SPY is conditional on a recovery trade."""
    rows = []
    for day in complete:
        trades = day["scenarios"]["standard"]
        recovery = trades.get(RECOVERY)
        rows.append((recovery["pnl"] if recovery else 0.,
                     trades["SPY"]["pnl"] if recovery else 0., day["control"]["pnl"]))
    return np.asarray(rows, dtype=float).reshape(-1, 3)


def price_diagnostic(raw, calendar, days):
    """After selection, measure gross stock and market moves over the same clock interval."""
    closes = {r["date"]: pd.Timestamp(r["close"]) for r in calendar}
    signals = [d for d in days if RECOVERY in d.get("selected", {})]
    if not signals:
        return None
    # Both prices come from one regular session, so splits cannot cross the interval.
    times = pd.to_datetime(raw.timestamp, utc=True).dt.tz_convert("America/New_York")
    mask = times.dt.strftime("%Y-%m-%d").isin({d["date"] for d in signals})
    prices = raw.loc[mask, ["symbol", "open"]].copy()
    prices["time"] = times[mask]
    prices = prices.set_index(["time", "symbol"])["open"]
    observations = []
    for d in signals:
        start = pd.Timestamp(d["scenarios"]["standard"][RECOVERY]["entry_at"])
        end = closes[d["date"]]
        if end.tzinfo is None:
            end = end.tz_localize("America/New_York")
        end -= pd.Timedelta(minutes=5)
        observations.append([10000 * (prices.at[end, s] / prices.at[start, s] - 1)
                             for s in (d["selected"][RECOVERY], "SPY")])
    stock, spy = np.asarray(observations).T
    return {"signals": len(signals), "stock_beats_spy": int((stock > spy).sum()),
            "mean_stock_bp": round(float(stock.mean()), 4), "mean_spy_bp": round(float(spy.mean()), 4),
            "mean_difference_bp": round(float((stock - spy).mean()), 4)}


def concentration(complete):
    """Compare both legs after dropping the same winning date, without changing entries."""
    trades = [(d["date"], d["scenarios"]["standard"]) for d in complete
              if RECOVERY in d["scenarios"]["standard"]]
    if not trades:
        return None
    day, biggest = max(trades, key=lambda pair: pair[1][RECOVERY]["pnl"])
    return {
        "stock_beats_spy": sum(r[RECOVERY]["pnl"] > r["SPY"]["pnl"] for _, r in trades),
        "best_date": day,
        "symbol": biggest[RECOVERY]["symbol"],
        "stock_on_best_date": biggest[RECOVERY]["pnl"],
        "spy_on_best_date": biggest["SPY"]["pnl"],
        "spy_excluding_stock_best_date": round(sum(r["SPY"]["pnl"] for d, r in trades if d != day), 6),
    }


def intervals(returns, *, draws=20000, block=5, seed=729):
    """Circular block bootstrap of paired total P/L. Retain the exact sample length."""
    n = len(returns)
    if n < 2 * block:
        return None
    candidate, spy, control = returns.T
    values = np.column_stack((candidate, candidate - spy, candidate - control))
    rng = np.random.default_rng(seed)
    # Compute all possible block sums once, then resample whole blocks plus a tail.
    extended = np.vstack((values, values[:block]))
    running = np.vstack((np.zeros(3), extended.cumsum(axis=0)))
    blocks, tail = divmod(n, block)
    sums = running[block:block+n] - running[:n]
    samples = []
    for i in range(0, draws, 500):
        size = min(500, draws - i)
        total = sums[rng.integers(n, size=(size, blocks))].sum(axis=1)
        if tail:
            start = rng.integers(n, size=size)
            total += running[start+tail] - running[start]
        samples.append(total)
    bounds = np.quantile(np.vstack(samples), [.025, .975], axis=0).T
    return dict(zip(("net", "vs_matched_spy", "vs_control"), bounds.round(6).tolist()))


def period(days, *, full=False):
    """Score the precommitted rule only. Neighbors can never replace it."""
    complete = [day for day in days if day["status"] == "complete"]
    report = {"exchange_sessions": len(days), "eligible": len(complete),
              "excluded": [d["date"] for d in days if d["status"] != "complete"]}
    if not complete:
        return {**report, "primary": None, "screen": None}
    regular = metrics(complete, RECOVERY, "standard")
    delayed = metrics(complete, RECOVERY, "delayed")
    pnl = daily_returns(complete)
    control_net = float(pnl[:, 2].sum())
    report.update(primary=regular, delayed_net=delayed["net"],
                  control_net=round(control_net, 6),
                  control_trades=sum(d["control"]["status"] == "trade" for d in complete),
                  delta_vs_control=round(regular["net"] - control_net, 6),
                  signal_fraction=round(regular["trades"] / len(complete), 6))
    if full:
        report["all_rules"] = summary(complete)
        report["paired_95pct"] = intervals(pnl)
        report["concentration"] = concentration(complete)
        report["screen"] = {
            "net_positive": regular["net"] > 0,
            "positive_without_best": regular["without_best"] > 0,
            "positive_delayed": delayed["net"] > 0,
            "beats_matched_spy": regular["excess_vs_spy"] > 0,
        }
    return report


def report(days):
    dates = [row["date"] for row in days]
    if not dates or dates != sorted(set(dates)) or dates[0] != str(START) or dates[-1] != str(END):
        raise ValueError("Expected unique chronological dates for the full study.")
    years = {}
    for year, expected in SESSIONS.items():
        rows = [d for d in days if d["date"][:4] == str(year)]
        if len(rows) != expected:
            raise ValueError(f"Expected {expected} exchange sessions for {year}.")
        years[str(year)] = period(rows)
    earlier = period([d for d in days if d["date"] < str(SPLIT)], full=True)
    development = period([d for d in days if d["date"] >= str(SPLIT)], full=True)
    if not earlier["eligible"] or not development["eligible"]:
        raise ValueError("No eligible sessions for one or both study periods.")
    return {"primary_rule": RECOVERY, "automatic_promotion": False, "by_year": years,
            "historical_check": earlier, "development": development}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("audit_outputs/opening_hour.json"))
    args = parser.parse_args()
    calendar = json.loads((args.directory / "calendar.json").read_text())
    paths = sorted(args.directory.glob("*.csv"))
    if not paths or sum(row["date"] < str(START) for row in calendar) < WARMUP:
        parser.error("Supply raw OHLCV and an exchange calendar with ten warmup sessions.")
    raw = pd.concat([pd.read_csv(p, names=COLS, header=None, float_precision="round_trip")
                     for p in paths], ignore_index=True)
    days = paired_days(raw, calendar, START, END)
    result = report(days)
    # An exploratory price comparison only. It does not affect any trade or screening rule.
    result["historical_check"]["price_diagnostic"] = price_diagnostic(
        raw, calendar, [d for d in days if d["date"] < str(SPLIT)])
    result["development"]["price_diagnostic"] = price_diagnostic(
        raw, calendar, [d for d in days if d["date"] >= str(SPLIT)])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({"summary": result, "sessions": days}, allow_nan=False) + "\n")
    for label in ("development", "historical_check"):
        row = result[label]
        print(label, json.dumps({k: v for k, v in row.items() if k != "all_rules"}, allow_nan=False))


if __name__ == "__main__":
    main()
