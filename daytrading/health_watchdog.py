"""Best-effort paper watchdog; may dispatch a monitor-only replacement.
Never calls broker order APIs. A stale heartbeat remains a warning even when
duplicate notification email is suppressed by the workflow cache.
"""
import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone

from daytrading.diagnostics import GAP_THRESHOLD_MINUTES, _alert, watchdog_status, last_event, _safe_state

ACTIVE = {"queued", "in_progress", "waiting", "requested", "pending"}


def should_recover(runs):
    return not any(run.get("status") in ACTIVE for run in runs)


def incident_key(state, previous, age):
    base = "|".join(str(v) for v in (
        state.get("symbol"), state.get("signal_date"),
        (previous or {}).get("id") or state.get("opened_at_et"),
    ))
    # Repeat once per elapsed incident hour, not every 15 minutes.
    bucket = int(max(0, float(age or 0) - GAP_THRESHOLD_MINUTES) // 60)
    return "paper-watchdog-" + hashlib.sha256(base.encode()).hexdigest()[:24] + "-" + str(bucket)


def main():
    now = datetime.now(timezone.utc)
    state = _safe_state()
    previous = last_event("monitor", now=now)
    status = watchdog_status(now=now, state=state, previous=previous)
    print("PAPER_WATCHDOG=" + json.dumps(status, sort_keys=True), flush=True)
    if status["status"] != "stale":
        return 0
    # Explicit output key is saved before the job fails, so duplicate
    # scheduled checks can retain a warning without repeating email.
    key = incident_key(state, previous, status.get("minutes_since_monitor"))
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        _alert("Stale paper monitor; no workflow output available for recovery.")
        return 1
    with open(output, "a", encoding="utf-8") as f:
        f.write("incident=" + key + "\n")
    print("::warning::Stale paper position heartbeat; recovery check starting.", flush=True)
    repo = os.environ["GITHUB_REPOSITORY"]
    endpoint = f"repos/{repo}/actions/workflows/alpaca_paper_trading_session.yml"
    # Check all active statuses on the production workflow. If the API is
    # unavailable, fail rather than assuming that nobody is monitoring.
    runs = []
    for active in sorted(ACTIVE):
        payload = subprocess.check_output(
            ["gh", "api", f"{endpoint}/runs?branch=main&status={active}&per_page=1"],
            text=True,
        )
        runs.extend(json.loads(payload)["workflow_runs"])
    if should_recover(runs):
        subprocess.run(["gh", "api", f"{endpoint}/dispatches", "-f", "ref=main",
                        "-f", "inputs[session_mode]=true",
                        "-f", "inputs[recovery_mode]=true"], check=True)
        print("PAPER_RECOVERY_DISPATCHED=monitor_only", flush=True)
    else:
        print("PAPER_RECOVERY_SKIPPED=active_session_exists", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
