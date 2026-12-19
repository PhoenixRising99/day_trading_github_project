#!/usr/bin/env bash
# One serialized runner owns the local working state. A temporary GitHub
# publication outage is not permission to start another position.
set -euo pipefail
CONFIRM_ENTRY="$CONFIRM_ENTRY_INPUT"
CONFIRM_EXIT="$CONFIRM_EXIT_INPUT"
if [[ "$SESSION_MODE_INPUT" == true ]]; then
  CONFIRM_ENTRY=SUBMIT_ALPACA_PAPER_STRATEGY_ORDER
  CONFIRM_EXIT=SUBMIT_ALPACA_PAPER_EXIT_ORDER
fi
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
STATE_FILE=data/logs/broker/alpaca_open_position_state.json
PUBLISHED=0
CYCLE_ERRORS=0
# Return 1 for temporary transport/write failure; 2 for a conflict or
# unsafe local persistence error. Never force-push or discard local state.
sync_remote() {
  if ! git fetch origin main; then return 1; fi
  if git merge-base --is-ancestor origin/main HEAD; then return 0; fi
  if git merge-base --is-ancestor HEAD origin/main; then
    git merge --ff-only origin/main || return 2
    return 0
  fi
  # Code-only remote updates may be rebased. A concurrent change to
  # trading records is ambiguous and must not be auto-merged.
  local base
  base="$(git merge-base HEAD origin/main)" || return 2
  if ! git diff --quiet "$base" origin/main -- data/logs/broker/alpaca_open_position_state.json data/logs/broker/alpaca_paper_exit_log.csv data/logs/diagnostics; then
    echo "::error::Concurrent remote trading-state change; manual reconciliation required."
    return 2
  fi
  if ! git rebase origin/main; then
    git rebase --abort || true
    return 2
  fi
}
publish() {
  local delay rc
  for delay in 0 5 15 30; do
    if (( delay > 0 )); then sleep "$delay"; fi
    rc=0
    sync_remote || rc=$?
    if (( rc == 2 )); then return 2; fi
    if (( rc == 0 )); then
      if git diff --quiet HEAD origin/main && [[ "$(git rev-parse HEAD)" == "$(git rev-parse origin/main)" ]]; then
        return 0
      fi
      if git push origin HEAD:main; then return 0; fi
    fi
    echo "::warning::State publication attempt failed; local state retained."
  done
  return 1
}
stage_state() {
  local path
  for path in "$STATE_FILE" data/logs/broker/alpaca_paper_exit_log.csv data/logs/diagnostics; do
    if [[ -e "$path" ]]; then git add -- "$path" || return 2; fi
  done
  if ! git diff --cached --quiet; then
    git commit -m 'Update Alpaca paper position state [skip ci]' || return 2
  fi
}
status() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("status",""))' "$STATE_FILE"
}
run_cycle() {
  local rc=0 entry_rc=0 monitor_rc=0 now
  publish || rc=$?
  if (( rc == 2 )); then return 2; fi
  PUBLISHED=0
  if (( rc == 0 )); then PUBLISHED=1; fi
  now="$(TZ=America/New_York date +%H:%M)"
  if [[ "$RECOVERY_MODE_INPUT" != true ]] && (( PUBLISHED == 1 )); then
    if [[ "$now" > "10:14" && "$now" < "11:00" ]]; then
      python alpaca_paper_strategy_entry_job.py --confirm "$CONFIRM_ENTRY" || entry_rc=$?
    elif [[ "$ALLOW_OUTSIDE_ENTRY_WINDOW_INPUT" == true ]]; then
      python alpaca_paper_strategy_entry_job.py --confirm "$CONFIRM_ENTRY" --allow-outside-entry-window || entry_rc=$?
    fi
  else
    echo "Entry disabled: recovery mode or unpublished state."
  fi
  # Always reconcile the known local paper state, even when GitHub is
  # temporarily unavailable. Broker reads and deterministic IDs remain
  # authoritative; no new entry is allowed while publication is uncertain.
  python alpaca_paper_position_monitor.py --confirm "$CONFIRM_EXIT" || monitor_rc=$?
  stage_state || return 2
  rc=0
  publish || rc=$?
  if (( rc == 2 )); then return 2; fi
  PUBLISHED=0
  if (( rc == 0 )); then PUBLISHED=1; fi
  if (( entry_rc || monitor_rc || ! PUBLISHED )); then
    echo "::warning::Cycle degraded (entry=$entry_rc monitor=$monitor_rc published=$PUBLISHED); local state retained."
    return 1
  fi
  return 0
}
if [[ "$SESSION_MODE_INPUT" != true ]]; then
  run_cycle
  exit $?
fi
LOOP_START="$(date +%s)"
while :; do
  CYCLE_START="$(date +%s)"
  ELAPSED=$(( CYCLE_START - LOOP_START ))
  NOW_ET="$(TZ=America/New_York date +%H:%M)"
  if (( ELAPSED > 13200 )) || [[ "$NOW_ET" > "16:04" ]]; then break; fi
  RC=0
  run_cycle || RC=$?
  if (( RC == 2 )); then
    echo "::error::Unsafe state conflict or local persistence error; stopping for reconciliation."
    exit 1
  fi
  if (( RC != 0 )); then CYCLE_ERRORS=$(( CYCLE_ERRORS + 1 )); fi
  STATUS="$(status)" || { echo "::error::Position state unreadable."; exit 1; }
  if (( RC == 0 && PUBLISHED == 1 )) && [[ "$STATUS" != open ]] && { [[ "$RECOVERY_MODE_INPUT" == true ]] || [[ "$NOW_ET" > "11:04" ]]; }; then
    break
  fi
  # Anchor to candle boundaries instead of carrying runner startup latency
  # through every exit. Retry a degraded open-position cycle within a minute.
  NEXT_CYCLE=$(( (CYCLE_START / 300 + 1) * 300 + 45 ))
  NOW_SECONDS="$(date +%s)"
  SLEEP=$(( NEXT_CYCLE - NOW_SECONDS ))
  if [[ "$STATUS" == open ]] && (( RC != 0 && SLEEP > 60 )); then SLEEP=60; fi
  if (( SLEEP > 0 )); then sleep "$SLEEP"; fi
done
stage_state || exit 1
RC=0
publish || RC=$?
if (( RC != 0 )); then
  echo "::error::Final state could not be published. Local recovery artifacts retained."
  exit 1
fi
STATUS="$(status)" || exit 1
NOW_ET="$(TZ=America/New_York date +%H:%M)"
if [[ "$STATUS" == open && "$NOW_ET" < "16:00" ]]; then
  gh api "repos/$GITHUB_REPOSITORY/actions/workflows/alpaca_paper_trading_session.yml/dispatches" \
    -f ref=main -f 'inputs[session_mode]=true' -f 'inputs[recovery_mode]=true'
elif [[ "$STATUS" == open ]]; then
  echo "::error::Session ended with an unresolved paper position. Check Alpaca and the ledger."
  exit 1
fi
if (( CYCLE_ERRORS > 0 )); then
  echo "::error::$CYCLE_ERRORS degraded cycles; inspect artifacts for any monitoring or persistence gaps."
  exit 1
fi
