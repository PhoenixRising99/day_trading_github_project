"""Durable state shared by the serialized paper jobs."""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

STATE_FILENAME = "alpaca_open_position_state.json"


def _state_dir() -> Path:
    path = Path(__file__).resolve().parent.parent / "data" / "logs" / "broker"
    path.mkdir(parents=True, exist_ok=True)
    return path


def state_path() -> Path:
    return _state_dir() / STATE_FILENAME


def load_open_position_state() -> dict[str, Any] | None:
    """Only an absent file is uninitialized. Corruption must block new entries."""
    try:
        state = json.loads(state_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if (not isinstance(state, dict) or state.get("status") not in {"open", "closed"}
            or not state.get("symbol") or not state.get("signal_date")
            or (state["status"] == "open" and (not state.get("qty") or not state.get("entry_fill_price")))):
        raise ValueError("Invalid paper position state. Reconcile before trading.")
    return state


def atomic_write(path: Path, content: str) -> Path:
    """Keep the previous file intact if a write fails or the runner is stopped."""
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                            delete=False, newline="") as out:
        tmp = Path(out.name)
        try:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
            out.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return path


def save_open_position_state(state: dict[str, Any]) -> Path:
    return atomic_write(state_path(), json.dumps(state, indent=2, default=str, allow_nan=False))


def clear_open_position_state() -> None:
    state_path().unlink(missing_ok=True)
