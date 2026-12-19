"""Compare pre-specified intraday policies. Read-only, no order calls."""
from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from audit.alternatives import CONTROL, FAST, TRIAL_SESSIONS, TRIAL_START, simulate, summarize
from audit.entry_coverage import load_events
from audit.exchange_calendar import ET, completed_sessions
from audit.replay import load_ledger
from audit.shadow_archive import COLS
from daytrading.config import WATCHLIST

LEDGER = Path("data/logs/broker/alpaca_paper_exit_log.csv")


def observation(trade, events):
    """First observed divergence on the actual scanner feed. Never impute a fill."""
    day, symbol = trade["signal_date"], trade["symbol"]
    key = {"date": day, "symbol": symbol}
    filled = trade.get("entry_order_filled_at")
    decision = trade.get("exit_decision_at_et")
    if (pd.isna(filled) or not filled or pd.isna(decision) or not decision
            or trade["exit_reason"] not in {"lost_vwap_2bar", "ema_trend_failure", "take_profit",
                                            "stop_loss", "end_of_day"}):
        return {**key, "status": "unverified_timing_or_stop"}
    start = pd.Timestamp(filled).tz_convert(ET)
    end = pd.Timestamp(decision).tz_convert(ET)
    if str(start.date()) != day or end.date() != start.date() or end <= start:
        return {**key, "status": "unverified_timing_or_stop"}
    # The last slot is the actual exit decision. Inspect only earlier holds.
    terminal = trade.get("evaluated_bar")
    if (pd.isna(terminal) or not terminal) and trade["exit_reason"] != "end_of_day":
        return {**key, "status": "unverified_exit_bar"}
    final_slot = (pd.Timestamp(terminal).tz_convert(ET) if pd.notna(terminal) and terminal
                  else end.floor("5min") - pd.Timedelta(minutes=5))
    if final_slot < start.floor("5min") or final_slot + pd.Timedelta(minutes=5) > end:
        return {**key, "status": "unverified_exit_bar"}
    covered = set()
    first = None
    for e in sorted(events, key=lambda r: r["timestamp_utc"]):
        sample = e.get("exit_comparison")
        if (e.get("kind") != "monitor" or e.get("state_signal_date") != day or e.get("symbol") != symbol
                or e.get("outcome") != "no_exit_condition_met" or not e.get("state_open_after")
                or not sample or not e.get("evaluated_bar") or e["evaluated_bar"] != e.get("expected_bar")):
            continue
        bar = pd.Timestamp(e["evaluated_bar"]).tz_convert(ET)
        stamp = pd.Timestamp(e["timestamp_utc"]).tz_convert(ET)
        if not (start < bar + pd.Timedelta(minutes=5) <= stamp < end and bar <= final_slot):
            continue
        if not isinstance(sample.get("first_vwap_loss"), bool):
            continue
        covered.add(bar)
        if sample["first_vwap_loss"]:
            first = {"trigger_bar": bar.isoformat(), "observed_at": stamp.isoformat(),
                     "close": sample["close"], "vwap": sample["vwap"]}
            break
    stop = pd.Timestamp(first["trigger_bar"]).tz_convert(ET) if first else final_slot
    expected = pd.date_range(start.floor("5min"), stop, freq="5min")
    missing = [t.isoformat() for t in expected if t < stop and t not in covered]
    status = "incomplete" if missing else "earlier_exit" if first else "same_decision"
    return {**key, "status": status, "missing_prior_bars": missing, "first_observed": first}


def fetch_panel(client, calendar):
    """Request only completed sessions and exclude extended hours, including short days."""
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

    chunks = []
    # Limit each request range. The data client follows all pagination tokens.
    for i in range(0, len(calendar), 5):
        dates = calendar[i:i+5]
        request = StockBarsRequest(symbol_or_symbols=WATCHLIST, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
                                   start=pd.Timestamp(dates[0]["open"]).to_pydatetime(),
                                   end=pd.Timestamp(dates[-1]["close"]).to_pydatetime(),
                                   feed=DataFeed.SIP, adjustment="split")
        bars = client.get_stock_bars(request).df
        if bars.empty:
            continue
        bars = bars.reset_index()[COLS].copy()
        stamps = pd.to_datetime(bars.timestamp, utc=True).dt.tz_convert(ET)
        closes = {row["date"]: row["close"] for row in dates}
        cutoff = pd.to_datetime(stamps.dt.strftime("%Y-%m-%d").map(closes), utc=True)
        chunks.append(bars.loc[(stamps.dt.time >= time(9, 30)) & (stamps < cutoff)])
    return pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(columns=COLS)


def forward(today):
    """Keep the start and first 60 exchange sessions fixed on every rerun."""
    if today < TRIAL_START:
        return [], []
    closes = completed_sessions(TRIAL_START - timedelta(days=21), today)
    days = sorted(day for day in closes if day >= str(TRIAL_START))[:TRIAL_SESSIONS]
    if not days:
        return [], []
    warm = sorted(day for day in closes if day < str(TRIAL_START))[-4:]
    calendar = [{"date": day, "open": datetime.combine(date.fromisoformat(day), time(9, 30), ET).isoformat(),
                 "close": closes[day]} for day in warm + days]
    from alpaca.data.historical.stock import StockHistoricalDataClient
    client = StockHistoricalDataClient(os.environ["ALPACA_API_KEY"], os.environ["ALPACA_SECRET_KEY"])
    raw = fetch_panel(client, calendar)
    results = simulate(raw, calendar, TRIAL_START, date.fromisoformat(days[-1]), raw_prices=False)
    events = load_events()
    ledger = load_ledger(LEDGER)
    observed = [observation(trade, events) for trade in ledger.to_dict("records") if trade["signal_date"] in days]
    return results, observed


def offline(directory, start, end):
    calendar = json.loads((directory / "calendar.json").read_text())
    if not calendar or min(r["date"] for r in calendar) > str(start) or max(r["date"] for r in calendar) < str(end):
        raise ValueError("Calendar does not span the requested study.")
    raw = pd.concat([pd.read_csv(path, names=COLS, header=None, float_precision="round_trip")
                     for path in sorted(directory.glob("*.csv"))], ignore_index=True)
    return simulate(raw, calendar, start, end, raw_prices=True)


def report(days, observations, *, prospective):
    summary = summarize(days)
    status = "historical"
    if prospective:
        status = "collecting"
        if summary["excluded"]:
            status = "incomplete_market_data"
        elif len(days) == TRIAL_SESSIONS:
            status = "review_due"
    checks = {}
    if status == "review_due":
        regular = summary["scenarios"]["5bp_delay0"]
        slow = summary["scenarios"]["5bp_delay1"][FAST]
        fast = regular[FAST]
        checks = {
            "net_positive": fast["net"] > 0,
            "ahead_of_control": fast["delta_vs_control"] > 0,
            "positive_without_best_day": fast["net_excluding_best_day"] > 0,
            "no_larger_drawdown": fast["max_closed_drawdown"] <= regular[CONTROL]["max_closed_drawdown"],
            "positive_and_ahead_when_delayed": slow["net"] > 0 and slow["delta_vs_control"] > 0,
        }
    return {"status": status, "review_checks": checks, "automatic_promotion": False, "exchange_sessions": len(days),
            "source": "Alpaca SIP 5-minute simulation, costs per side. Monitor observations are signals only.",
            "summary": summary, "observed_paper_exits": observations, "sessions": days}


def headline(result):
    summary = result["summary"]
    lines = ["## Intraday strategy comparison", "",
             f"**{result['status'].replace('_', ' ').title()}** · {summary['complete_sessions']} of "
             f"{result['exchange_sessions']} sessions complete · {len(summary['excluded'])} excluded",
             "", "Modeled USD using the same entries. These results cannot change broker orders.", "",
             "| Scenario | Current | Earlier exit | Difference | Trades |",
             "|---|---:|---:|---:|---:|"]
    for scenario, rows in summary["scenarios"].items():
        a, b = rows[CONTROL], rows[FAST]
        label = scenario.replace("bp_delay", " bp each way, additional bars ")
        lines.append(f"| {label} | {a['net']:+.4f} | {b['net']:+.4f} | "
                     f"{b['delta_vs_control']:+.4f} | {b['trades']} |")
    if result["review_checks"]:
        failed = [key.replace("_", " ") for key, passed in result["review_checks"].items() if not passed]
        lines += ["", ("Retain as research only. Failed checks include " + ", ".join(failed) + "."
                       if failed else "Review the paper monitor evidence before any further experiment.")]
    observations = result["observed_paper_exits"]
    if observations:
        earlier = sum(row["status"] == "earlier_exit" for row in observations)
        same = sum(row["status"] == "same_decision" for row in observations)
        lines += ["", f"Paper monitor signals from {len(observations)} closed trades · "
                  f"{earlier} earlier · {same} same · {len(observations)-earlier-same} unverified"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--directory", type=Path, help="Directory of raw historical exports.")
    source.add_argument("--forward", action="store_true", help="Read completed SIP sessions since trial start.")
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--output", type=Path, default=Path("audit_outputs/strategy_trial.json"))
    args = parser.parse_args()
    if args.forward:
        if args.start or args.end:
            parser.error("Forward dates are fixed.")
        days, observations = forward(datetime.now(ET).date())
    else:
        if not args.start or not args.end or args.start > args.end:
            parser.error("Provide a valid historical --start and --end.")
        days, observations = offline(args.directory, args.start, args.end), []
    result = report(days, observations, prospective=args.forward)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(headline(result))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write(headline(result))
    if result["summary"]["excluded"]:
        print("::warning::Missing market data. Excluded dates appear in strategy_trial.json.")
    if days and not result["summary"]["complete_sessions"]:
        raise RuntimeError("No complete sessions in the requested period.")


if __name__ == "__main__":
    main()
