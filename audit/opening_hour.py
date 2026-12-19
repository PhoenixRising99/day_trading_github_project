"""Independent long-only first-hour entry rules. Simulations only, no broker calls."""
from __future__ import annotations

from datetime import date
from statistics import median

import numpy as np
import pandas as pd

from audit.policy_study import adjust_raw_window, session_windows
from daytrading.config import CONFIG, WATCHLIST

VOLUME = "volume_break"
GAP = "gap_recovery"
UP = "broad_advance"
DOWN = "broad_decline"
RECOVERY = "gap_recovery_200bp"
# The neighboring thresholds measure sensitivity only. Never pick a threshold on the test years.
GAP_THRESHOLDS = {GAP: .01, "gap_recovery_150bp": .015, RECOVERY: .02, "gap_recovery_250bp": .025}
RULES = (VOLUME, UP, DOWN, *GAP_THRESHOLDS)
STOCKS = ("AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META")
WARMUP = 10
HOUR = 12  # 09:30 through 10:25 inclusive, five-minute bars.
SCENARIOS = {"standard": (5, 1), "no_cost": (0, 1), "low_cost": (2, 1),
             "high_cost": (10, 1), "delayed": (5, 2)}


def choose(features: dict) -> dict[str, str]:
    """Use only opening-hour features and prior-session history, with deterministic ties."""
    spy, qqq = features["SPY"], features["QQQ"]
    volume, recovery = [], []
    for symbol in STOCKS:
        row = features[symbol]
        if row["hour_return"] <= max(0.0, spy["hour_return"]):
            continue
        if row["relative_volume"] >= 1.5 and row["above_first_15"]:
            volume.append((-row["relative_volume"], symbol))
        gap = row["overnight"] - spy["overnight"]
        if gap <= -0.01 and row["since_prior"] < 0:
            recovery.append((gap, symbol))
    selected = {}
    if volume:
        selected[VOLUME] = min(volume)[1]
    if recovery:
        gap, symbol = min(recovery)
        for name, threshold in GAP_THRESHOLDS.items():
            if gap <= -threshold:
                selected[name] = symbol
    if (min(spy["since_prior"], spy["hour_return"], qqq["since_prior"], qqq["hour_return"]) > 0
            and sum(features[s]["since_prior"] > 0 for s in STOCKS) >= 5):
        selected[UP] = "QQQ"
    if (qqq["since_prior"] <= -0.01 and spy["since_prior"] < 0
            and sum(features[s]["since_prior"] < 0 for s in STOCKS) >= 5):
        selected[DOWN] = "QQQ"
    return selected


def opening_features(first_hour, prior_closes, prior_volumes):
    """The selector never receives the post-signal candles used for modeled fills."""
    if set(first_hour) != set(WATCHLIST):
        raise ValueError("Incomplete watchlist.")
    features = {}
    for name, opening in first_hour.items():
        if len(opening) != HOUR or len(prior_volumes[name]) != WARMUP:
            raise ValueError("Incomplete opening range or volume history.")
        op = float(opening[0, 0])
        price = float(opening[-1, 3])
        prev = prior_closes[name]
        features[name] = {"hour_return": price / op - 1, "overnight": op / prev - 1,
                          "since_prior": price / prev - 1,
                          "above_first_15": bool(price > opening[:3, 1].max()),
                          "relative_volume": float(opening[:, 4].sum() / median(prior_volumes[name]))}
    return features


def execute(symbol, bars, times, *, bps, wait):
    """Buy after a settlement buffer. Exit on a 1% stop or five minutes before close."""
    if wait not in (1, 2) or not (0 <= bps < 10000):
        raise ValueError("Invalid scenario.")
    index = HOUR + wait
    cutoff = len(bars) - 1
    if index >= cutoff or len(times) != len(bars):
        raise ValueError("Session does not support this entry.")
    cost = bps / 10000
    fill = float(bars[index, 0]) * (1 + cost)
    stop = fill * .99
    budget = min(24., CONFIG.account_size * CONFIG.max_position_size_pct,
                 CONFIG.account_size * CONFIG.risk_per_trade_pct / .01)
    if not 0 < fill < float("inf") or budget <= 0:
        raise ValueError("Invalid entry or budget.")
    qty = np.floor(budget / fill * 1e9) / 1e9
    hits = np.flatnonzero(bars[index:cutoff, 2] <= stop)
    if hits.size:
        idx = index + int(hits[0])
        price, reason = min(stop, float(bars[idx, 0])), "protective_stop"
    else:
        idx = cutoff
        price, reason = float(bars[cutoff, 0]), "end_of_day"
    sale = price * (1 - cost)
    return {"symbol": symbol, "entry_at": times[index].isoformat(), "entry_price": fill,
            "qty": float(qty), "exit_bar": times[idx].isoformat(), "exit_price": sale,
            "reason": reason, "pnl": round(float((sale - fill) * qty), 6)}


def compare_window(day: date, window, *, raw_prices):
    """Receive one validated trading date plus ten preceding complete sessions."""
    if raw_prices:
        window = adjust_raw_window(window, day)
    data = window.sort_values(["timestamp", "symbol"])
    dates = data.timestamp.dt.date
    prior = data.loc[dates < day]
    current = data.loc[dates == day]
    names = sorted(WATCHLIST)
    size = len(names)
    times = current["timestamp"].iloc[::size].tolist()
    if (len(times) <= HOUR + 3 or times[0].strftime("%H:%M") != "09:30"
            or times[HOUR].strftime("%H:%M") != "10:30"):
        raise ValueError("Unexpected exchange hours.")
    daily = prior.timestamp.drop_duplicates().dt.date.value_counts(sort=False)
    if len(daily) != WARMUP:
        raise ValueError("Unexpected warmup count.")
    vols = prior.volume.to_numpy(dtype=float).reshape(-1, size)
    starts = np.r_[0, daily.to_numpy().cumsum()[:-1]]
    prior_vol = np.stack([vols[i:i+HOUR].sum(axis=0) for i in starts])
    prices = current[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float).reshape(-1, size, 5)
    book = {name: prices[:, i] for i, name in enumerate(names)}
    inputs = opening_features({s: values[:HOUR].copy() for s, values in book.items()},
                              dict(zip(names, prior.close.iloc[-size:].astype(float).tolist())),
                              {s: prior_vol[:, i].tolist() for i, s in enumerate(names)})
    chosen = choose(inputs)
    scenarios = {}
    for key, (bps, wait) in SCENARIOS.items():
        symbols = sorted(set(chosen.values()) | {"SPY"})
        fills = {s: execute(s, book[s], times, bps=bps, wait=wait) for s in symbols}
        scenarios[key] = {"SPY": fills["SPY"], **{rule: fills[s] for rule, s in chosen.items()}}
    return {"date": str(day), "status": "complete", "features": inputs,
            "selected": chosen, "scenarios": scenarios}


def study(raw, calendar, start, end, *, raw_prices):
    days = []
    for day, _, window in session_windows(raw, calendar, start=start, end=end, length=WARMUP+1):
        if window is None:
            days.append({"date": str(day), "status": "missing_session_or_warmup"})
        else:
            days.append(compare_window(day, window, raw_prices=raw_prices))
    return days


def metrics(days, rule, scenario):
    """All eligible dates count. Cash earns zero. Match SPY to each actual signal date."""
    portfolio = [day["scenarios"][scenario] for day in days if day["status"] == "complete"]
    pnl = np.array([r[rule]["pnl"] if rule in r else 0.0 for r in portfolio])
    trades = [r[rule] for r in portfolio if rule in r]
    benchmark = sum(r["SPY"]["pnl"] for r in portfolio if rule in r)
    net = float(pnl.sum())
    cumulative = np.r_[0., pnl.cumsum()]
    losses = -float(pnl[pnl < 0].sum())
    return {"net": round(net, 6), "trades": len(trades), "wins": int((pnl > 0).sum()),
            "stops": sum(t["reason"] == "protective_stop" for t in trades),
            "mean_pnl": round(net / len(trades), 6) if trades else None,
            "profit_factor": round(float(pnl[pnl > 0].sum()) / losses, 4) if losses else None,
            "closed_drawdown": round(float((np.maximum.accumulate(cumulative) - cumulative).max()), 6),
            "without_best": round(net - float(pnl.max(initial=0)), 6),
            "matched_spy": round(benchmark, 6), "excess_vs_spy": round(net - benchmark, 6)}


def summary(days):
    return {rule: {key: metrics(days, rule, key) for key in SCENARIOS} for rule in RULES}
