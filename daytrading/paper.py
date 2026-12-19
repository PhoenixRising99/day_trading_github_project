from __future__ import annotations

from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from daytrading.config import CONFIG, STRATEGY_PARAMS, WATCHLIST, StrategyParams, TradingConfig
from daytrading.data_fetch import fetch_intraday_data
from daytrading.indicators import add_indicators
from daytrading.market_snapshots import capture_frame
from daytrading.strategy import (
    calculate_position_size,
    calculate_stop_and_target,
    evaluate_long_setup,
    is_entry_window,
    momentum_exit_signal,
)

PAPER_JOURNAL_COLUMNS = [
    "scan_timestamp",
    "data_timestamp",
    "signal_date",
    "symbol",
    "signal",
    "raw_signal_before_time_filter",
    "entry_window_open",
    "setup_score",
    "setup_max_score",
    "reason",
    "entry_preview",
    "shares_preview",
    "position_value_preview",
    "stop_loss_preview",
    "take_profit_preview",
    "risk_dollars_preview",
    "last_price",
    "rsi_14",
    "volume_ratio",
    "vwap",
    "vwap_distance_atr",
    "market_filter_ok",
    "trade_status",
    "manual_decision",
    "paper_entry_time",
    "paper_entry_price",
    "paper_exit_time",
    "paper_exit_price",
    "paper_exit_reason",
    "paper_pnl",
    "paper_return_pct",
    "notes",
]

EXIT_UPDATE_COLUMNS = [
    "symbol",
    "signal_date",
    "paper_entry_time",
    "paper_entry_price",
    "paper_exit_time",
    "paper_exit_price",
    "paper_exit_reason",
    "shares_preview",
    "paper_pnl",
    "paper_return_pct",
]


def _interval_to_timedelta(interval: str) -> pd.Timedelta:
    interval = str(interval).strip().lower()
    if interval.endswith("m"):
        return pd.Timedelta(minutes=int(interval[:-1]))
    if interval.endswith("h"):
        return pd.Timedelta(hours=int(interval[:-1]))
    if interval.endswith("d"):
        return pd.Timedelta(days=int(interval[:-1]))
    raise ValueError(f"Unsupported interval for paper scan timing: {interval}")


def _market_timestamp(value, timezone: str = CONFIG.timezone) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if ts.tzinfo is None:
        return ts.tz_localize(timezone)
    return ts.tz_convert(timezone)


def _signal_date(value, timezone: str = CONFIG.timezone) -> str:
    if pd.isna(value) or str(value).strip() == "":
        return ""
    return str(_market_timestamp(value, timezone).date())

def _safe_market_date(value, timezone: str = CONFIG.timezone):
    if pd.isna(value) or str(value).strip() == "":
        return None
    return _market_timestamp(value, timezone).date()


def _no_current_session_preview(
    symbols: Iterable[str],
    config: TradingConfig,
    strategy_params: StrategyParams,
    reason: str,
) -> pd.DataFrame:
    """
    Return a valid no-signal preview when the fetched data is stale.

    This prevents a holiday or closed market from evaluating the prior trading
    day's final candle as if it were a current intraday setup.
    """
    scan_timestamp = pd.Timestamp.now(tz=config.timezone)
    today = scan_timestamp.date()
    rows = []

    for symbol in symbols:
        rows.append(
            {
                "scan_timestamp": scan_timestamp,
                "data_timestamp": pd.NaT,
                "signal_date": str(today),
                "symbol": symbol,
                "last_price": np.nan,
                "signal": False,
                "raw_signal_before_time_filter": False,
                "entry_window_open": False,
                "setup_score": 0,
                "setup_max_score": getattr(strategy_params, "max_score", 14),
                "reason": reason,
                "entry_preview": np.nan,
                "shares_preview": 0,
                "position_value_preview": 0,
                "stop_loss_preview": np.nan,
                "take_profit_preview": np.nan,
                "risk_dollars_preview": 0,
                "rsi_14": np.nan,
                "volume_ratio": np.nan,
                "vwap": np.nan,
                "vwap_distance_atr": np.nan,
                "market_filter_ok": False,
            }
        )

    return pd.DataFrame(rows)


def _latest_completed_rows(
    data: pd.DataFrame,
    config: TradingConfig,
    min_volume: float = 1,
) -> pd.DataFrame:
    """
    Select the latest completed candle for each symbol.

    yfinance can expose the just-opened/current 5-minute candle with zero
    volume or incomplete high/low data. Evaluating that row can cause false
    `missing_indicator` rejections.

    Example:
    - Scan runs at 10:20:02 ET
    - Current candle is timestamped 10:20
    - Latest completed candle is normally 10:15
    """
    if data.empty:
        return data

    now_et = pd.Timestamp.now(tz=config.timezone)
    interval_td = _interval_to_timedelta(config.interval)
    floor_freq = f"{int(interval_td.total_seconds() // 60)}min"
    current_bar_start = now_et.floor(floor_freq)

    candidates = data[data["timestamp"] < current_bar_start].copy()

    if "volume" in candidates.columns:
        candidates = candidates[candidates["volume"] >= min_volume].copy()

    if candidates.empty:
        return candidates

    return (
        candidates.sort_values(["symbol", "timestamp"])
        .groupby("symbol", as_index=False)
        .tail(1)
        .copy()
    )


def _value_is_filled(value) -> bool:
    """Return True when a CSV-loaded journal value contains real data."""
    if pd.isna(value):
        return False

    value_text = str(value).strip()
    return value_text not in {"", "nan", "NaN", "NaT", "None", "none", "null", "NULL"}


def _series_is_filled(series: pd.Series) -> pd.Series:
    return series.map(_value_is_filled)


def _normalize_journal(journal: pd.DataFrame) -> pd.DataFrame:
    """
    Backward-compatible journal normalizer.

    Older journal files may contain rows that were signal-only candidates from
    before auto paper-entry tracking existed. Those rows can have
    trade_status='closed' even though they have no entry, exit, or P/L. This
    function repairs those rows to legacy_signal_only so status counts are not
    misleading.
    """
    journal = journal.copy()

    for col in PAPER_JOURNAL_COLUMNS:
        if col not in journal.columns:
            journal[col] = ""

    if not journal.empty:
        missing_signal_date = journal["signal_date"].astype(str).str.strip().isin(["", "nan", "NaN"])
        if missing_signal_date.any() and "data_timestamp" in journal.columns:
            journal.loc[missing_signal_date, "signal_date"] = journal.loc[
                missing_signal_date, "data_timestamp"
            ].map(lambda x: _signal_date(x) if _value_is_filled(x) else "")

        status = journal["trade_status"].astype(str).str.lower().str.strip()

        has_entry = _series_is_filled(journal["paper_entry_time"]) | _series_is_filled(
            journal["paper_entry_price"]
        )
        has_exit = _series_is_filled(journal["paper_exit_time"]) | _series_is_filled(
            journal["paper_exit_price"]
        )
        has_pnl = _series_is_filled(journal["paper_pnl"])

        # Repair legacy rows created before the auto-entry/auto-exit journal
        # model. These rows are valid historical signals, not closed trades.
        legacy_signal_only = (
            status.isin(["closed", "pending_review", "", "nan"])
            & ~has_entry
            & ~has_exit
            & ~has_pnl
        )
        journal.loc[legacy_signal_only, "trade_status"] = "legacy_signal_only"

        manual_text = journal["manual_decision"].astype(str).str.lower().str.strip()
        missing_or_old_manual = manual_text.isin(["", "nan", "pending_review"])
        journal.loc[
            legacy_signal_only & missing_or_old_manual,
            "manual_decision",
        ] = "legacy_no_auto_entry"

        # Fill missing statuses for newer rows.
        status = journal["trade_status"].astype(str).str.lower().str.strip()
        missing_status = status.isin(["", "nan"])

        journal.loc[missing_status & has_exit, "trade_status"] = "closed"
        journal.loc[missing_status & has_entry & ~has_exit, "trade_status"] = "open"
        journal.loc[missing_status & ~has_entry & ~has_exit, "trade_status"] = "legacy_signal_only"

        # If an open trade later has an exit/P&L, normalize it to closed.
        status = journal["trade_status"].astype(str).str.lower().str.strip()
        journal.loc[status.eq("open") & (has_exit | has_pnl), "trade_status"] = "closed"

    return journal[PAPER_JOURNAL_COLUMNS]



def read_paper_journal(journal_path: Path) -> pd.DataFrame:
    if not journal_path.exists():
        return pd.DataFrame(columns=PAPER_JOURNAL_COLUMNS)

    try:
        journal = pd.read_csv(journal_path)
    except pd.errors.EmptyDataError:
        journal = pd.DataFrame(columns=PAPER_JOURNAL_COLUMNS)

    return _normalize_journal(journal)


def save_paper_journal(journal: pd.DataFrame, journal_path: Path) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    _normalize_journal(journal).to_csv(journal_path, index=False)


def paper_scan(
    symbols: Iterable[str] = WATCHLIST,
    config: TradingConfig = CONFIG,
    period: str = "5d",
    strategy_params: StrategyParams = STRATEGY_PARAMS,
) -> pd.DataFrame:
    data = fetch_intraday_data(
        symbols,
        period=period,
        interval=config.interval,
        timezone=config.timezone,
    )
    data = add_indicators(data)
    capture_frame(data, "entry")

    latest_rows = _latest_completed_rows(data, config).copy()

    scan_timestamp = pd.Timestamp.now(tz=config.timezone)
    today = scan_timestamp.date()

    if latest_rows.empty or "timestamp" not in latest_rows.columns:
        return _no_current_session_preview(
            symbols,
            config,
            strategy_params,
            "no_intraday_data_returned",
        )

    latest_rows["_market_date"] = latest_rows["timestamp"].map(
        lambda value: _safe_market_date(value, config.timezone)
    )
    latest_rows = latest_rows[latest_rows["_market_date"] == today].copy()

    if latest_rows.empty:
        return _no_current_session_preview(
            symbols,
            config,
            strategy_params,
            "market_closed_or_no_current_session_data",
        )

    previews = []

    for _, row in latest_rows.iterrows():
        # Aligned last timestamps alone do not rule out missing intraday candles.
        complete = True
        if "volume" in data:
            used = data.loc[(data["symbol"] == row["symbol"])
                            & (data["timestamp"].dt.date == today)
                            & (data["timestamp"] <= row["timestamp"])]
            expected = pd.date_range(scan_timestamp.normalize() + pd.Timedelta(hours=9, minutes=30),
                                     row["timestamp"], freq=_interval_to_timedelta(config.interval))
            complete = (pd.DatetimeIndex(used["timestamp"]).equals(expected)
                        and bool((used["volume"] > 0).all()))
        setup = evaluate_long_setup(row, strategy_params)
        raw_signal = setup["raw_signal"]
        entry_window_open = is_entry_window(row["timestamp"])
        signal = raw_signal and entry_window_open and complete

        if not complete:
            reason = "incomplete_session_bars"
        elif raw_signal and not entry_window_open:
            reason = "blocked_outside_entry_window"
        else:
            reason = setup["reason"]

        entry_price = row["close"] * (1 + config.slippage_pct)

        if signal:
            stop_loss, take_profit = calculate_stop_and_target(row, entry_price, config)
            shares = calculate_position_size(config.account_size, entry_price, stop_loss, config)
            position_value = shares * entry_price
            risk_dollars = shares * (entry_price - stop_loss)
        else:
            stop_loss = np.nan
            take_profit = np.nan
            shares = 0
            position_value = 0
            risk_dollars = 0

        previews.append(
            {
                "scan_timestamp": scan_timestamp,
                "data_timestamp": row["timestamp"],
                "signal_date": str(row["timestamp"].date()),
                "symbol": row["symbol"],
                "last_price": round(row["close"], 4),
                "signal": bool(signal),
                "input_complete": complete,
                "raw_signal_before_time_filter": bool(raw_signal),
                "entry_window_open": bool(entry_window_open),
                "setup_score": setup["score"],
                "setup_max_score": setup["max_score"],
                "passed_checks": ",".join(setup["passed"]),
                "failed_checks": ",".join(setup["failed"]),
                "reason": reason,
                "entry_preview": round(entry_price, 4) if signal else np.nan,
                "shares_preview": shares,
                "position_value_preview": round(position_value, 2),
                "stop_loss_preview": stop_loss,
                "take_profit_preview": take_profit,
                "risk_dollars_preview": round(risk_dollars, 2),
                "rsi_14": round(row["rsi_14"], 2) if not pd.isna(row["rsi_14"]) else np.nan,
                "volume_ratio": round(row["volume_ratio"], 2)
                if not pd.isna(row["volume_ratio"])
                else np.nan,
                "vwap": round(row["vwap"], 4) if not pd.isna(row["vwap"]) else np.nan,
                "vwap_distance_atr": round(row["vwap_distance_atr"], 2)
                if not pd.isna(row["vwap_distance_atr"])
                else np.nan,
                "market_filter_ok": bool(row["market_filter_ok"])
                if not pd.isna(row.get("market_filter_ok"))
                else False,
            }
        )

    return pd.DataFrame(previews).sort_values(
        ["signal", "setup_score", "volume_ratio"], ascending=[False, False, False]
    )


def initialize_paper_journal(journal_path: Path, overwrite: bool = False) -> Path:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    if overwrite or not journal_path.exists():
        pd.DataFrame(columns=PAPER_JOURNAL_COLUMNS).to_csv(journal_path, index=False)
    else:
        # Upgrade older journal headers in place.
        save_paper_journal(read_paper_journal(journal_path), journal_path)
    return journal_path


def _has_existing_trade_for_date(journal: pd.DataFrame, signal_date: str) -> bool:
    if journal.empty:
        return False

    statuses_to_count = {"open", "closed", "pending_review"}
    status = journal["trade_status"].astype(str).str.lower().str.strip()
    same_date = journal["signal_date"].astype(str).eq(str(signal_date))
    return bool((same_date & status.isin(statuses_to_count)).any())


def _has_open_trade(journal: pd.DataFrame) -> bool:
    if journal.empty:
        return False
    return bool(journal["trade_status"].astype(str).str.lower().str.strip().eq("open").any())


def append_active_paper_signals_to_journal(
    paper_df: pd.DataFrame,
    journal_path: Path,
    notes: str = "",
    config: TradingConfig = CONFIG,
) -> int:
    """
    Append active paper signals and return number of appended rows.

    V12 behavior:
    - Converts an accepted paper signal into an open simulated paper trade.
    - Respects max_open_positions=1.
    - Respects max_trades_per_day=1 by not adding later same-day signals.
    - If multiple symbols signal in the same scan, only the top-ranked row is used.
    """
    initialize_paper_journal(journal_path, overwrite=False)

    active = paper_df[paper_df["signal"] == True].copy()  # noqa: E712
    if active.empty:
        return 0

    journal = read_paper_journal(journal_path)

    if _has_open_trade(journal):
        return 0

    active = active.sort_values(
        ["setup_score", "volume_ratio", "symbol"], ascending=[False, False, True]
    ).copy()

    rows_to_add = []
    for _, row in active.iterrows():
        signal_date = str(row.get("signal_date") or _signal_date(row.get("data_timestamp")))

        if _has_existing_trade_for_date(journal, signal_date):
            continue

        if len(rows_to_add) >= config.max_trades_per_day:
            break

        entry_price = float(row["entry_preview"])
        shares = float(row["shares_preview"])
        position_value = float(row["position_value_preview"])
        risk_dollars = float(row["risk_dollars_preview"])

        new_row = row.to_dict()
        new_row.update(
            {
                "signal_date": signal_date,
                "trade_status": "open",
                "manual_decision": "auto_paper_entry",
                "paper_entry_time": row["data_timestamp"],
                "paper_entry_price": entry_price,
                "paper_exit_time": "",
                "paper_exit_price": "",
                "paper_exit_reason": "",
                "paper_pnl": "",
                "paper_return_pct": "",
                "notes": notes,
                "shares_preview": shares,
                "position_value_preview": position_value,
                "risk_dollars_preview": risk_dollars,
            }
        )
        rows_to_add.append(new_row)

        # Enforce max one new paper trade per scan/day for current config.
        if len(rows_to_add) >= config.max_trades_per_day:
            break

    if not rows_to_add:
        return 0

    additions = pd.DataFrame(rows_to_add)
    for col in PAPER_JOURNAL_COLUMNS:
        if col not in additions.columns:
            additions[col] = ""

    additions = additions[PAPER_JOURNAL_COLUMNS]
    combined = pd.concat([journal, additions], ignore_index=True)
    save_paper_journal(combined, journal_path)
    return len(additions)


def _is_end_of_day_exit(ts: pd.Timestamp) -> bool:
    t = ts.time()
    return t >= pd.Timestamp("15:55").time()


def _calculate_paper_pnl(
    entry_price: float,
    exit_price: float,
    shares: float,
    config: TradingConfig = CONFIG,
) -> float:
    gross_pnl = (exit_price - entry_price) * shares
    net_pnl = gross_pnl - (2 * config.commission_per_trade)
    return round(float(net_pnl), 6)


def _evaluate_exit_for_trade(
    trade: pd.Series,
    symbol_data: pd.DataFrame,
    config: TradingConfig = CONFIG,
) -> dict | None:
    entry_time = _market_timestamp(trade["paper_entry_time"], config.timezone)
    entry_price = float(trade["paper_entry_price"])
    shares = float(trade["shares_preview"])
    stop_loss = float(trade["stop_loss_preview"])
    take_profit = float(trade["take_profit_preview"])

    # Manual diagnostics must also ignore incomplete or later-session bars.
    interval = _interval_to_timedelta(config.interval)
    rows = symbol_data.loc[(symbol_data["timestamp"] > entry_time)
                           & (symbol_data["timestamp"].dt.date == entry_time.date())
                           & (symbol_data["volume"] > 0)
                           & (symbol_data["timestamp"] + interval <= pd.Timestamp.now(tz=config.timezone))].copy()
    rows = rows.sort_values("timestamp")

    if rows.empty:
        return None

    for _, row in rows.iterrows():
        exit_price = None
        exit_reason = None

        # Conservative intrabar assumption:
        # if both stop and target are touched in the same 5-minute candle,
        # count the stop first.
        if row["low"] <= stop_loss:
            exit_price = min(stop_loss, float(row["open"])) * (1 - config.slippage_pct)
            exit_reason = "stop_loss"
        elif row["high"] >= take_profit:
            exit_price = take_profit * (1 - config.slippage_pct)
            exit_reason = "take_profit"
        else:
            exit_now, reason = momentum_exit_signal(row)
            if exit_now:
                exit_price = row["close"] * (1 - config.slippage_pct)
                exit_reason = reason
            elif _is_end_of_day_exit(row["timestamp"]):
                exit_price = row["close"] * (1 - config.slippage_pct)
                exit_reason = "end_of_day"

        if exit_price is not None:
            pnl = _calculate_paper_pnl(entry_price, float(exit_price), shares, config)
            position_value = entry_price * shares
            return_pct = pnl / position_value if position_value else np.nan

            return {
                "paper_exit_time": row["timestamp"],
                "paper_exit_price": round(float(exit_price), 4),
                "paper_exit_reason": exit_reason,
                "paper_pnl": pnl,
                "paper_return_pct": round(float(return_pct), 6)
                if not pd.isna(return_pct)
                else "",
            }

    return None


def update_open_paper_trades(
    journal_path: Path,
    symbols: Iterable[str] = WATCHLIST,
    config: TradingConfig = CONFIG,
    period: str = "5d",
) -> pd.DataFrame:
    """
    Check open simulated paper trades and close them if an exit condition has occurred.

    Exit rules mirror the V9/V10/V11 backtest:
    - stop-loss
    - take-profit
    - two-bar VWAP failure / EMA trend failure
    - end-of-day exit at or after 15:55 ET
    """
    initialize_paper_journal(journal_path, overwrite=False)
    journal = read_paper_journal(journal_path)

    if journal.empty:
        return pd.DataFrame(columns=EXIT_UPDATE_COLUMNS)

    open_mask = journal["trade_status"].astype(str).str.lower().str.strip().eq("open")
    if not open_mask.any():
        return pd.DataFrame(columns=EXIT_UPDATE_COLUMNS)

    open_symbols = sorted(set(journal.loc[open_mask, "symbol"].astype(str)).intersection(set(symbols)))
    if not open_symbols:
        open_symbols = sorted(set(journal.loc[open_mask, "symbol"].astype(str)))

    data = fetch_intraday_data(
        open_symbols,
        period=period,
        interval=config.interval,
        timezone=config.timezone,
    )
    data = add_indicators(data)

    updates = []

    for idx, trade in journal.loc[open_mask].iterrows():
        symbol = str(trade["symbol"])
        symbol_data = data[data["symbol"] == symbol].copy()

        if symbol_data.empty:
            continue

        exit_update = _evaluate_exit_for_trade(trade, symbol_data, config)
        if exit_update is None:
            continue

        for key, value in exit_update.items():
            journal.at[idx, key] = value

        journal.at[idx, "trade_status"] = "closed"
        journal.at[idx, "manual_decision"] = "auto_paper_closed"

        updates.append(
            {
                "symbol": symbol,
                "signal_date": trade.get("signal_date", ""),
                "paper_entry_time": trade.get("paper_entry_time", ""),
                "paper_entry_price": trade.get("paper_entry_price", ""),
                **exit_update,
                "shares_preview": trade.get("shares_preview", ""),
            }
        )

    if updates:
        save_paper_journal(journal, journal_path)
        return pd.DataFrame(updates, columns=EXIT_UPDATE_COLUMNS)

    # Persist any journal header normalization even if no exits happened.
    save_paper_journal(journal, journal_path)
    return pd.DataFrame(columns=EXIT_UPDATE_COLUMNS)


def paper_trading_status_report(journal_path: Path) -> pd.DataFrame:
    if not journal_path.exists():
        return pd.DataFrame(
            [
                {
                    "journal_exists": False,
                    "rows": 0,
                    "open_trades": 0,
                    "closed_trades": 0,
                    "legacy_signal_rows": 0,
                    "completed_trades": 0,
                    "winning_paper_trades": 0,
                    "losing_paper_trades": 0,
                    "paper_win_rate": np.nan,
                    "total_paper_pnl": 0.0,
                    "avg_paper_pnl": np.nan,
                }
            ]
        )

    journal = read_paper_journal(journal_path)
    if journal.empty:
        return pd.DataFrame(
            [
                {
                    "journal_exists": True,
                    "rows": 0,
                    "open_trades": 0,
                    "closed_trades": 0,
                    "legacy_signal_rows": 0,
                    "completed_trades": 0,
                    "winning_paper_trades": 0,
                    "losing_paper_trades": 0,
                    "paper_win_rate": np.nan,
                    "total_paper_pnl": 0.0,
                    "avg_paper_pnl": np.nan,
                }
            ]
        )

    status = journal["trade_status"].astype(str).str.lower().str.strip()
    pnl = pd.to_numeric(journal.get("paper_pnl", pd.Series(dtype=float)), errors="coerce")

    open_count = int(status.eq("open").sum())
    completed = int(pnl.notna().sum())
    closed_count = int((status.eq("closed") & pnl.notna()).sum())
    legacy_count = int(status.eq("legacy_signal_only").sum())

    return pd.DataFrame(
        [
            {
                "journal_exists": True,
                "rows": len(journal),
                "open_trades": open_count,
                "closed_trades": closed_count,
                "legacy_signal_rows": legacy_count,
                "completed_trades": completed,
                "winning_paper_trades": int((pnl > 0).sum()),
                "losing_paper_trades": int((pnl <= 0).sum()),
                "paper_win_rate": float((pnl > 0).sum() / completed) if completed else np.nan,
                "total_paper_pnl": float(pnl.sum(skipna=True)) if completed else 0.0,
                "avg_paper_pnl": float(pnl.mean(skipna=True)) if completed else np.nan,
            }
        ]
    )
