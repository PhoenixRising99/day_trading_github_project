"""Read-only, matched-data exit replay for the Alpaca paper trade ledger.

Uses historical *consolidated SIP* 5-minute bars, not the original yfinance
snapshots. This is a counterfactual diagnostic and must NOT be used to infer
actual broker fills or to place orders. It does not import the trading client.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path
import numpy as np
from zoneinfo import ZoneInfo

import pandas as pd

from daytrading.indicators import add_indicators
from daytrading.config import CONFIG

ET = ZoneInfo("America/New_York")
FRICTION_BPS = 5  # Explicit scenario assumption, not measured trading slippage.
COLUMNS = (
    "signal_date", "symbol", "opened_at_et", "closed_at_et", "qty",
    "entry_preview", "entry_fill_price", "stop_loss_preview",
    "take_profit_preview", "exit_fill_price", "exit_reason",
    "realized_pnl", "order_status",
)


def load_ledger(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    missing = set(COLUMNS).difference(df.columns)
    if missing:
        raise ValueError(f"Trade ledger is missing columns: {sorted(missing)}")
    filled = df["order_status"].eq("filled")
    ledger = df.loc[filled].copy()
    for key in ("qty", "entry_fill_price", "exit_fill_price", "realized_pnl"):
        values = pd.to_numeric(ledger[key], errors="raise")
        if not np.isfinite(values).all() or (key != "realized_pnl" and (values <= 0).any()):
            raise ValueError(f"Invalid filled ledger values in {key}.")
        ledger[key] = values
    if ledger["signal_date"].duplicated().any() or (
            "client_order_id" in ledger and (ledger["client_order_id"].isna().any()
                                             or ledger["client_order_id"].duplicated().any())):
        raise ValueError("Duplicate trade date or missing/duplicate exit ID.")
    computed = (ledger["exit_fill_price"] - ledger["entry_fill_price"]) * ledger["qty"]
    if ((computed - ledger["realized_pnl"]).abs() > 0.000000501).any():
        raise ValueError("Recorded P/L is inconsistent with the paper fills.")
    ledger = ledger.sort_values(["signal_date", "opened_at_et"]).reset_index(drop=True)
    ledger.attrs["excluded_rows"] = int((~filled).sum())
    return ledger


def risk_summary(ledger: pd.DataFrame) -> dict:
    """Sensitivity relative to recorded fills, never a forecast of actual costs."""
    pnl = ledger["realized_pnl"].astype(float)
    if pnl.empty:
        return {}
    cumulative = pnl.cumsum()
    losses = pnl < 0
    result = {
        "median_pnl": round(float(pnl.median()), 6),
        "max_closed_trade_drawdown": round(float((cumulative.cummax().clip(lower=0) - cumulative).max()), 6),
        "longest_losing_streak": int(losses.groupby((~losses).cumsum()).sum().max()),
        "pnl_without_best_trade": round(float(pnl.sum() - pnl.max()), 6),
        "pnl_pct_of_fixed_research_capital": round(float(pnl.sum()) / CONFIG.account_size * 100, 6),
    }
    if {"qty", "entry_fill_price", "exit_fill_price"} <= set(ledger):
        entry = ledger["qty"] * ledger["entry_fill_price"]
        turnover = float((entry + ledger["qty"] * ledger["exit_fill_price"]).sum())
        result["above_research_cap"] = int((entry > CONFIG.account_size * CONFIG.max_position_size_pct).sum())
        result["max_entry_notional"] = round(float(entry.max()), 6)
        result["break_even_extra_bps_per_side"] = round(float(pnl.sum()) * 10000 / turnover, 4)
        result["pnl_after_extra_cost_bps_per_side"] = {
            str(bps): round(float(pnl.sum()) - bps * turnover / 10000, 6) for bps in (1, 2, 5, 10)
        }
    return result


def latency_summary(ledger: pd.DataFrame) -> dict:
    """Time gaps are not measurements of spread or execution costs."""
    result = {}
    for name, first, last in [
        ("entry_submit_to_fill", "entry_order_submitted_at", "entry_order_filled_at"),
        ("exit_decision_to_submit", "exit_decision_at_et", "exit_order_submitted_at"),
        ("exit_submit_to_fill", "exit_order_submitted_at", "exit_order_filled_at"),
    ]:
        if first not in ledger or last not in ledger:
            continue
        start = pd.to_datetime(ledger[first], utc=True, errors="coerce", format="mixed")
        end = pd.to_datetime(ledger[last], utc=True, errors="coerce", format="mixed")
        seconds = (end - start).dt.total_seconds().dropna()
        # A resting protective stop can predate the exit observation.
        if name == "exit_decision_to_submit":
            seconds = seconds.loc[~ledger.loc[seconds.index, "exit_reason"].eq("stop_loss_broker")]
        if not seconds.empty:
            result[name] = {"observations": len(seconds),
                            "median_seconds": round(float(seconds.median()), 6),
                            "max_seconds": round(float(seconds.max()), 6)}
    return result


def summarize_ledger(ledger: pd.DataFrame) -> dict:
    profits = ledger["realized_pnl"].astype(float)
    winners = profits[profits > 0]
    losers = profits[profits < 0]
    gross_win = float(winners.sum())
    gross_loss = float(-losers.sum())
    # Historical exits did not preserve setup scores. Never impute them.
    scores = pd.to_numeric(ledger.get("setup_score", pd.Series(index=ledger.index, dtype=float)),
                           errors="coerce")
    score_coverage = int(scores.notna().sum())
    by_score = []
    if score_coverage:
        scored = ledger.loc[scores.notna()].copy()
        scored["score_for_group"] = scores.loc[scores.notna()].astype(int)
        for score, group in scored.groupby("score_for_group"):
            by_score.append({
                "score": int(score),
                "trades": len(group),
                "wins": int((group["realized_pnl"] > 0).sum()),
                "realized_pnl": round(float(group["realized_pnl"].sum()), 6),
            })
    # Execution-close discrepancy is NOT execution slippage. The evaluated bar
    # predates order submission and can differ in fast markets.
    observed_close = pd.to_numeric(
        ledger.get("evaluated_close", pd.Series(index=ledger.index, dtype=float)),
        errors="coerce"
    )
    exit_fill = pd.to_numeric(
        ledger.get("exit_fill_price", pd.Series(index=ledger.index, dtype=float)),
        errors="coerce"
    )
    valid = (observed_close > 0) & (exit_fill > 0)
    fill_minus_bar_bps = ((exit_fill[valid] / observed_close[valid]) - 1) * 10000
    return {
        "completed_trades": int(len(ledger)),
        "excluded_nonfilled_or_legacy_rows": ledger.attrs.get("excluded_rows"),
        "risk_and_cost_sensitivity": risk_summary(ledger),
        "execution_latency": latency_summary(ledger),
        "gross_winners": round(gross_win, 6),
        "gross_losers": round(-gross_loss, 6),
        "average_winner": round(float(winners.mean()), 6) if len(winners) else None,
        "average_loser": round(float(losers.mean()), 6) if len(losers) else None,
        "winners": int(len(winners)),
        "losers": int(len(losers)),
        "realized_pnl": round(float(profits.sum()), 6),
        "average_pnl": round(float(profits.mean()), 6) if len(profits) else None,
        "win_rate": round(float(len(winners) / len(profits)), 5) if len(profits) else None,
        "profit_factor": round(gross_win / gross_loss, 5) if gross_loss else None,
        "setup_score_coverage": score_coverage,
        "setup_score_missing": len(ledger) - score_coverage,
        "by_setup_score": by_score,
        "evaluated_close_vs_fill": {
            "observations": int(valid.sum()),
            "mean_bps": round(float(fill_minus_bar_bps.mean()), 3) if valid.any() else None,
            "median_bps": round(float(fill_minus_bar_bps.median()), 3) if valid.any() else None,
            "warning": "Difference from evaluated candle close includes price movement; not pure slippage.",
        },
        "by_exit": [
            {
                "reason": str(reason),
                "trades": int(len(group)),
                "wins": int((group["realized_pnl"] > 0).sum()),
                "pnl": round(float(group["realized_pnl"].sum()), 6),
            }
            for reason, group in ledger.groupby("exit_reason", dropna=False)
        ],
    }


def fetch_session_bars(client, symbol: str, signal_date: date, feed, calendar=None) -> pd.DataFrame:
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

    beginning = datetime.combine(signal_date - timedelta(days=14), time(9, 30), tzinfo=ET)
    ending = datetime.combine(signal_date, time(16, 1), tzinfo=ET)
    request = StockBarsRequest(
        symbol_or_symbols=symbol,
        timeframe=TimeFrame(5, TimeFrameUnit.Minute),
        start=beginning,
        end=ending,
        feed=feed,
        adjustment="raw",
    )
    data = client.get_stock_bars(request).df
    if data.empty:
        raise ValueError("No historical bars returned")
    data = data.reset_index().rename(columns={"index": "timestamp"})
    for name in ("timestamp", "open", "high", "low", "close", "volume"):
        if name not in data.columns:
            raise ValueError(f"Market data is missing {name}")
    data["timestamp"] = pd.to_datetime(data["timestamp"], utc=True).dt.tz_convert(ET)
    # Regular trading hours only: match the strategy's use of prepost=False.
    clock = data["timestamp"].dt.time
    data = data.loc[(clock >= time(9, 30)) & (clock <= time(15, 55))].copy()
    if calendar is not None:
        closes = data["timestamp"].dt.strftime("%Y-%m-%d").map(calendar)
        data = data.loc[data["timestamp"] < pd.to_datetime(closes, utc=True)].copy()
    data["symbol"] = symbol
    if data.empty:
        raise ValueError("No regular-session bars")
    return add_indicators(data.sort_values("timestamp").reset_index(drop=True))


def replay_trade(trade: dict, bars: pd.DataFrame, *, vwap_bars: int = 2,
                 ema_bars: int = 1, friction_bps: float = FRICTION_BPS, close=None) -> dict:
    """Decide using completed candles; model fills at following bar's open.

    The broker protective stop is approximated as a stop-price fill, with
    conservative gap-through pricing. Bar OHLC cannot resolve intrabar ordering:
    stop wins over target when both are touched in one bar.
    """
    day = date.fromisoformat(str(trade["signal_date"]))
    session = bars.loc[bars["timestamp"].dt.date.eq(day)].copy()
    session = session.sort_values("timestamp").reset_index(drop=True)
    opening = pd.Timestamp(datetime.combine(day, time(9, 30), tzinfo=ET))
    closing = pd.Timestamp(close).tz_convert(ET) if close else opening + pd.Timedelta(minutes=390)
    cutoff = closing - pd.Timedelta(minutes=5)
    expected = pd.date_range(opening, cutoff, freq="5min")
    if (list(session["timestamp"]) != list(expected)
            or not np.isfinite(session[["open", "high", "low", "close", "vwap", "ema_9", "ema_20"]]).all().all()
            or ("volume" in session and not session["volume"].gt(0).all())):
        raise ValueError("Missing, duplicate or invalid exchange-session candles")
    filled = trade.get("entry_order_filled_at")
    signal_time = pd.Timestamp(filled if pd.notna(filled) and filled else trade["opened_at_et"]).tz_convert(ET)
    start = signal_time.floor("5min")
    eligible = session.index[session["timestamp"] >= start].tolist()
    if not eligible:
        raise ValueError("Entry has no subsequent complete candles")

    # Recenter stop and target distances around actual Alpaca entry fill.
    entry = float(trade["entry_fill_price"])
    preview = float(trade["entry_preview"])
    stop = entry - (preview - float(trade["stop_loss_preview"]))
    target = entry + (float(trade["take_profit_preview"]) - preview)
    qty = float(trade["qty"])
    if not (entry > 0 and qty > 0 and 0 < stop < entry < target):
        raise ValueError("Invalid entry, stop, target, or quantity")

    below = session["close"] < session["vwap"]
    ema_fail = session["ema_9"] < session["ema_20"]
    below_confirmed = below.copy()
    ema_confirmed = ema_fail.copy()
    for lag in range(1, vwap_bars):
        below_confirmed &= below.shift(lag, fill_value=False)
    for lag in range(1, ema_bars):
        ema_confirmed &= ema_fail.shift(lag, fill_value=False)

    for idx in eligible:
        candle = session.iloc[idx]
        next_candle = session.iloc[idx + 1] if idx + 1 < len(session) else None
        reason = None
        model_fill = None

        # A partially held bar has an observable close but ambiguous extremes.
        partial = candle["timestamp"] < signal_time
        low, high = (float(candle["close"]),) * 2 if partial else (float(candle["low"]), float(candle["high"]))
        at_cutoff = candle["timestamp"] + pd.Timedelta(minutes=5) >= cutoff
        if low <= stop and not partial:
            reason = "stop_loss"
            model_fill = min(stop, float(candle["open"])) * (1 - friction_bps / 10000)
        elif at_cutoff:
            reason = "end_of_day"
        elif low <= stop:
            reason = "stop_loss"
        elif high >= target:
            reason = "take_profit"
        elif bool(below_confirmed.iloc[idx]):
            reason = f"lost_vwap_{vwap_bars}bar"
        elif bool(ema_confirmed.iloc[idx]):
            reason = "ema_trend_failure"

        if reason:
            # Stop time is only known to a five-minute interval.
            execution = candle["timestamp"]
            if model_fill is None:
                if next_candle is None:
                    raise ValueError("Exit trigger without following execution bar")
                execution = next_candle["timestamp"]
                model_fill = float(next_candle["open"]) * (1 - friction_bps / 10000)
            return {
                "reason": reason,
                "trigger_bar": candle["timestamp"].isoformat(),
                "modeled_exit_at": execution.isoformat(),
                "modeled_exit_price": round(model_fill, 5),
                "modeled_pnl": round((model_fill - entry) * qty, 6),
                "stop": round(stop, 4),
                "target": round(target, 4),
            }
    raise ValueError("Replay did not find an exit")


def evaluate(ledger: pd.DataFrame, client, feed, calendar=None) -> tuple[list[dict], list[dict]]:
    results, errors = [], []
    for _, trade in ledger.iterrows():
        row = trade.to_dict()
        key = {"date": str(row["signal_date"]), "symbol": str(row["symbol"])}
        try:
            close = calendar[key["date"]] if calendar is not None else None
            bars = fetch_session_bars(client, key["symbol"], date.fromisoformat(key["date"]), feed, calendar)
            baseline = replay_trade(row, bars, vwap_bars=2, ema_bars=1, close=close)
            vwap1 = replay_trade(row, bars, vwap_bars=1, ema_bars=1, close=close)
            vwap3 = replay_trade(row, bars, vwap_bars=3, ema_bars=1, close=close)
            ema2 = replay_trade(row, bars, vwap_bars=2, ema_bars=2, close=close)
            filled = row.get("exit_order_filled_at")
            actual_exit = pd.Timestamp(filled if pd.notna(filled) and filled else row["closed_at_et"]).tz_convert(ET)
            modeled_exit = pd.Timestamp(baseline["modeled_exit_at"])
            time_diff = round(abs((actual_exit - modeled_exit).total_seconds()) / 60, 1)
            results.append({
                **key,
                "actual_reason": str(row["exit_reason"]),
                "actual_pnl": round(float(row["realized_pnl"]), 6),
                "baseline": baseline,
                "vwap1": vwap1,
                "vwap3": vwap3,
                "ema2": ema2,
                "baseline_reason_matches": baseline["reason"] == (
                    "stop_loss" if row["exit_reason"] == "stop_loss_broker" else row["exit_reason"]),
                "baseline_exit_timing_difference_minutes": time_diff,
                "vwap1_delta": round(vwap1["modeled_pnl"] - baseline["modeled_pnl"], 6),
                "vwap3_delta": round(vwap3["modeled_pnl"] - baseline["modeled_pnl"], 6),
                "ema2_delta": round(ema2["modeled_pnl"] - baseline["modeled_pnl"], 6),
            })
        except Exception as exc:
            errors.append({**key, "error": str(exc)})
    return results, errors


def summarize_replay(results: list[dict], errors: list[dict]) -> dict:
    matches = [r for r in results if r["baseline_reason_matches"]]
    matched_15 = [
        r for r in matches if r["baseline_exit_timing_difference_minutes"] <= 15
    ]
    # Paired deltas are meaningful only within this historical replay.
    # Show the trade-by-trade distribution so a single winner cannot
    # masquerade as a robust strategy improvement.
    variations = {}
    for name, field in (("one_bar_vwap", "vwap1_delta"),
                        ("three_bar_vwap", "vwap3_delta"),
                        ("two_bar_ema", "ema2_delta")):
        changed = [r for r in results if abs(r[field]) > 0.000001]
        variations[name] = {
            "changed_trades": len(changed),
            "improved": sum(r[field] > 0 for r in changed),
            "worsened": sum(r[field] < 0 for r in changed),
            "delta_total": round(sum(r[field] for r in changed), 6),
            "largest_positive_delta": round(max((r[field] for r in changed), default=0), 6),
            "largest_negative_delta": round(min((r[field] for r in changed), default=0), 6),
        }
    differences = [
        {
            "date": r["date"],
            "symbol": r["symbol"],
            "actual_reason": r["actual_reason"],
            "modeled_reason": r["baseline"]["reason"],
            "timing_difference_minutes": r["baseline_exit_timing_difference_minutes"],
        }
        for r in results if (not r["baseline_reason_matches"]
                             or r["baseline_exit_timing_difference_minutes"] > 15)
    ]
    return {
        "source": "historical Alpaca SIP 5-minute consolidated feed",
        "modeled_friction_bps_per_exit": FRICTION_BPS,
        "model_limitations": [
            "Historical SIP prices differ from original live yfinance decisions.",
            "Modeled next-bar open is not an Alpaca executed quote or fill.",
            "Protective stop slippage and gaps cannot be reproduced from OHLC bars.",
            "No alternative-entry policy is evaluated; all historical entries are held fixed.",
            "Winner/loser exit comparisons suffer survivor and post-selection bias.",
        ],
        "replayed": len(results),
        "errors": errors,
        "baseline_reason_matches": len(matches),
        "baseline_reason_and_15min_matches": len(matched_15),
        "baseline_modeled_pnl": round(sum(r["baseline"]["modeled_pnl"] for r in results), 6),
        "vwap1_modeled_pnl": round(sum(r["vwap1"]["modeled_pnl"] for r in results), 6),
        "vwap3_modeled_pnl": round(sum(r["vwap3"]["modeled_pnl"] for r in results), 6),
        "ema2_modeled_pnl": round(sum(r["ema2"]["modeled_pnl"] for r in results), 6),
        "vwap1_vs_baseline_delta": round(sum(r["vwap1_delta"] for r in results), 6),
        "vwap3_vs_baseline_delta": round(sum(r["vwap3_delta"] for r in results), 6),
        "ema2_vs_baseline_delta": round(sum(r["ema2_delta"] for r in results), 6),
        "baseline_fidelity_rate": round(len(matched_15) / len(results), 4) if results else None,
        "counterfactual_impact": variations,
        "baseline_divergences": differences,
        "replay_sufficient_for_strategy_choice": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Alpaca trade audit")
    parser.add_argument("--ledger", type=Path, default=Path("data/logs/broker/alpaca_paper_exit_log.csv"))
    parser.add_argument("--output", type=Path, default=Path("audit_outputs"))
    parser.add_argument("--no-market", action="store_true", help="Only audit the completed-trade ledger")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    ledger = load_ledger(args.ledger)
    summary = {"ledger": summarize_ledger(ledger), "replay": None}
    if not args.no_market:
        from alpaca.data.historical.stock import StockHistoricalDataClient
        from alpaca.data.enums import DataFeed
        key = os.environ.get("ALPACA_API_KEY")
        secret = os.environ.get("ALPACA_SECRET_KEY")
        if not key or not secret:
            raise RuntimeError("Missing market-data credentials; pass --no-market for an offline ledger audit")
        client = StockHistoricalDataClient(key, secret)
        from audit.exchange_calendar import completed_sessions
        first = date.fromisoformat(ledger["signal_date"].min()) - timedelta(days=14)
        calendar = completed_sessions(first, date.fromisoformat(ledger["signal_date"].max()))
        rows, errors = evaluate(ledger, client, DataFeed.SIP, calendar)
        if errors:
            print(f"::warning::{len(errors)} historical sessions excluded. See replay errors.")
        summary["replay"] = summarize_replay(rows, errors)
        (args.output / "replay_trades.json").write_text(
            json.dumps(rows, indent=2, default=str) + "\n", encoding="utf-8"
        )
        if not rows:
            raise RuntimeError(f"No trades could be replayed: {errors[:3]}")
    (args.output / "summary.json").write_text(
        json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8"
    )
    print("AUDIT_SUMMARY_JSON=" + json.dumps(summary, separators=(",", ":"), default=str))


if __name__ == "__main__":
    main()
