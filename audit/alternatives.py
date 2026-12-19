"""Six intraday alternatives and an unchanged control.

All policies read identical completed bars and submit no orders. Entry
selection is separate from subsequent prices used to simulate execution.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from daytrading.config import CONFIG, WATCHLIST
from daytrading.indicators import add_indicators
from audit.policy_study import session_windows
from daytrading.strategy import (
    calculate_position_size, calculate_stop_and_target, evaluate_long_setup, is_entry_window,
)

CONTROL = "vwap_hold"
CONFIRMED = "confirmed_exit"
BREAKOUT = "relative_breakout"
PULLBACK = "pullback_recovery"
REVERSAL = "morning_reversal"
RANGE = "movement_filter"
FAST = "first_vwap_loss"
TRIAL_START = date(2026, 12, 21)
TRIAL_SESSIONS = 60
NAMES = (CONTROL, CONFIRMED, BREAKOUT, PULLBACK, REVERSAL, RANGE, FAST)


def select_entries(session: pd.DataFrame) -> dict:
    """Return the first qualified signal for each policy. Input is one session."""
    records = {}
    for symbol, group in session.groupby("symbol"):
        if symbol in WATCHLIST:
            records[symbol] = group.sort_values("timestamp").to_dict("records")
    if "SPY" not in records:
        return {}
    selected = {}
    for i, market in enumerate(records["SPY"]):
        ts = market["timestamp"]
        if not is_entry_window(ts) or ts.hour != 10 or ts.minute > 50 or i < 3:
            continue
        spy_return = market["close"] / records["SPY"][0]["open"] - 1
        spy_above = market["close"] > market["vwap"]
        spy_firming = market["close"] > records["SPY"][i-3]["close"]
        ranked = {name: [] for name in NAMES}
        for symbol, rows in records.items():
            if len(rows) <= i or rows[i]["timestamp"] != ts:
                continue
            row, last = rows[i], rows[i-1]
            if CONTROL not in selected or RANGE not in selected:
                setup = evaluate_long_setup(row)
                if setup["raw_signal"]:
                    rank = (-setup["score"], -round(row["volume_ratio"], 2), symbol)
                    ranked[CONTROL].append(rank)
                    # Fixed 20 bp ATR floor, twice the main scenario round-trip cost.
                    if row["atr_14"] / row["close"] >= 0.002:
                        ranked[RANGE].append(rank)
            if symbol in ("SPY", "QQQ"):
                continue
            price = row["close"]
            change = price / rows[0]["open"] - 1
            strength = change - spy_return
            if spy_above and strength > 0 and price > row["vwap"]:
                if (spy_return > 0 and price > max(r["high"] for r in rows[:i])
                        and row["close_location"] >= 0.5):
                    ranked[BREAKOUT].append((-strength, symbol))
                if (row["ema_9"] > row["ema_20"] and last["close"] <= last["ema_9"]
                        and price > max(last["high"], row["ema_9"])):
                    ranked[PULLBACK].append((-strength, symbol))
            if (spy_firming and change <= -0.01 and row["vwap_distance_atr"] <= -1
                    and price > last["close"] > rows[i-2]["close"]):
                ranked[REVERSAL].append((change, symbol))
        for name, candidates in ranked.items():
            if name not in selected and candidates:
                selected[name] = (min(candidates)[-1], i)
        if CONTROL in selected:
            selected[CONFIRMED] = selected[CONTROL]
            selected[FAST] = selected[CONTROL]
    return selected


def _simulate(bars, index, policy, cost_bps, delay_bars=0):
    """Next-open modeled execution, with an optional full-bar delay stress."""
    signal = bars[index]
    fill_index = index + 1 + delay_bars
    if fill_index >= len(bars)-1:
        raise ValueError("Entry would occur at or after the cutoff.")
    cost = cost_bps / 10000
    preview = signal["close"] * (1 + CONFIG.slippage_pct)
    preview_stop, preview_target = calculate_stop_and_target(signal, preview)
    shares = calculate_position_size(CONFIG.account_size, preview, preview_stop)
    budget = min(round(shares * preview, 2), CONFIG.account_size * CONFIG.max_position_size_pct)
    entry = bars[fill_index]["open"] * (1 + cost)
    qty = round(budget / entry, 9)
    stop = entry - (preview - preview_stop)
    target = entry + (preview_target - preview)
    if not (0 < stop < entry < target and qty > 0):
        raise ValueError("Invalid position sizing.")
    # The final open is the five-minutes-before-close liquidation price.
    due, reason = len(bars) - 1, "end_of_day"
    for k in range(fill_index, len(bars)):
        bar = bars[k]
        if k == due:
            exit_price = bar["open"]
            break
        # A protective stop remains active even while a software signal waits.
        if bar["low"] <= stop:
            exit_price, reason = min(bar["open"], stop), "protective_stop"
            break
        if due != len(bars)-1:
            continue
        trigger = None
        lost = bar["below_vwap_2bar"]
        down = bar["ema_9"] < bar["ema_20"]
        if bar["high"] >= target:
            trigger = "take_profit"
        elif policy == REVERSAL:
            if bar["close"] >= bar["vwap"]:
                trigger = "vwap_recovered"
            elif k - fill_index + 1 >= 18:
                trigger = "ninety_minute_exit"
        elif policy == FAST and bar["close"] < bar["vwap"]:
            trigger = "lost_vwap_1bar"
        elif policy == CONFIRMED:
            if lost and down:
                trigger = "vwap_and_ema_failure"
        elif lost or down:
            trigger = "lost_vwap_2bar" if lost else "ema_trend_failure"
        if trigger and k + 1 + delay_bars < due:
            due, reason = k + 1 + delay_bars, trigger
    exit_price *= 1 - cost
    return {"status": "trade", "symbol": signal["symbol"], "bar": signal["timestamp"].isoformat(),
            "entry_time": bars[fill_index]["timestamp"].isoformat(), "exit_time": bars[k]["timestamp"].isoformat(),
            "entry_price": entry, "exit_price": exit_price, "qty": qty, "exit_reason": reason,
            "pnl": round((exit_price - entry) * qty, 6)}


def compare_day(frame, day: date, close, *, scenarios=((5, 0), (2, 0), (5, 1))):
    """Use a complete regular session or exclude the entire date from comparisons."""
    et = frame["timestamp"].dt.tz_convert(CONFIG.timezone)
    day_frame = frame.loc[(et.dt.date == day) & frame["symbol"].isin(WATCHLIST)].copy()
    day_frame["timestamp"] = day_frame["timestamp"].dt.tz_convert(CONFIG.timezone)
    day_frame = day_frame.sort_values(["symbol", "timestamp"])
    stamps = pd.date_range(pd.Timestamp(day, tz=CONFIG.timezone) + pd.Timedelta(hours=9, minutes=30),
                           pd.Timestamp(close).tz_convert(CONFIG.timezone), freq="5min", inclusive="left")
    expected = pd.MultiIndex.from_product([sorted(WATCHLIST), stamps])
    actual = pd.MultiIndex.from_frame(day_frame[["symbol", "timestamp"]])
    prices = day_frame[["open", "high", "low", "close", "volume"]]
    if (not actual.equals(expected) or not np.isfinite(prices).all().all() or not prices.gt(0).all().all()
            or not prices["low"].le(prices[["open", "close"]].min(axis=1)).all()
            or not prices["high"].ge(prices[["open", "close"]].max(axis=1)).all()):
        return {"date": str(day), "status": "incomplete_market_data"}
    # Only send the known signal-window candles into the selector.
    entries = select_entries(day_frame[day_frame["timestamp"] <= stamps[0] + pd.Timedelta(minutes=80)])
    book = {symbol: group.to_dict("records") for symbol, group in day_frame.groupby("symbol")}
    results = {}
    for bps, delay in scenarios:
        if not isinstance(delay, int) or delay < 0 or not 0 <= bps < 10000:
            raise ValueError("Invalid trading cost or delay.")
        result = {}
        for policy in NAMES:
            if policy in entries:
                symbol, i = entries[policy]
                result[policy] = _simulate(book[symbol], i, policy, bps, delay)
            else:
                result[policy] = {"status": "no_signal", "pnl": 0.0}
        results[f"{bps}bp_delay{delay}"] = result
    return {"date": str(day), "status": "complete", "scenarios": results}


def simulate(raw, calendar, start, end, *, raw_prices):
    """Use raw exports for the historical study and split-adjusted SIP for the forward trial."""
    days = []
    for day, close, window in session_windows(raw, calendar, start=start, end=end):
        if window is None:
            days.append({"date": str(day), "status": "missing_session_or_warmup"})
            continue
        # Convert pre-split warmup bars only after the split is effective.
        split = date(2024, 6, 10)
        if raw_prices and window.timestamp.min().date() < split <= day:
            mask = window.symbol.eq("NVDA") & window.timestamp.dt.date.lt(split)
            window.loc[mask, ["open", "high", "low", "close"]] /= 10
            window.loc[mask, "volume"] *= 10
        days.append(compare_day(add_indicators(window), day, close))
    return days


def summarize(days):
    """One observation per comparable session, including days held in cash."""
    complete = [day for day in days if day["status"] == "complete"]
    result = {"complete_sessions": len(complete),
              "excluded": [day["date"] for day in days if day["status"] != "complete"],
              "scenarios": {}}
    if not complete:
        return result
    for key in complete[0]["scenarios"]:
        frame = pd.DataFrame([{name: row["pnl"] for name, row in day["scenarios"][key].items()}
                              for day in complete], index=[day["date"] for day in complete])
        baseline = frame[CONTROL]
        report = {}
        for name, pnl in frame.items():
            count = sum(day["scenarios"][key][name]["status"] == "trade" for day in complete)
            curve = pnl.cumsum()
            difference = pnl - baseline
            report[name] = {
                "net": round(float(pnl.sum()), 6), "trades": count, "wins": int(pnl.gt(0).sum()),
                "mean_trade": round(float(pnl.sum()) / count, 6) if count else None,
                "max_closed_drawdown": round(float((curve.cummax().clip(lower=0) - curve).max()), 6),
                "net_by_year": {year: round(float(total), 6)
                                for year, total in pnl.groupby(pnl.index.str[:4]).sum().items()},
                "delta_vs_control": round(float(difference.sum()), 6),
                "days_better": int(difference.gt(0).sum()), "days_worse": int(difference.lt(0).sum()),
                "net_excluding_best_day": round(float(pnl.sum() - pnl.max()), 6),
            }
        # Equal 5-session blocks, including cash. Descriptive only after policy selection.
        if len(complete) >= 60 and len(complete) % 5 == 0:
            blocks = (frame[FAST] - baseline).to_numpy().reshape(-1, 5).sum(axis=1)
            samples = np.random.default_rng(729).choice(blocks, (20000, len(blocks))).sum(axis=1)
            report[FAST]["paired_delta_block_interval_95"] = np.quantile(samples, [.025, .975]).round(6).tolist()
        result["scenarios"][key] = report
    return result
