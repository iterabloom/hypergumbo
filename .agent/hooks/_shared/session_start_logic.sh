#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Shared session-start logic — sourced by all vendor hooks.
# See ADR-0008 for governance protocol.
#
# Detects when autonomous mode is OFF or has a stale PID, and emits a
# message asking the agent to prompt the user to choose a mode.  When
# the agent runs `./scripts/loop-toggle <mode>`, the PID is set from
# inside the agent CLI process, giving us the correct PID automatically.
#
# Expects REPO_ROOT to be set by the caller.
# Exports: SESSION_START_MESSAGE (non-empty if the agent should prompt),
#          SESSION_START_NEEDS_PROMPT (true/false)

SESSION_START_MESSAGE=""
SESSION_START_NEEDS_PROMPT=false

# Helper: append the cadence reminders (the Fundamental Concept Audit and
# the archaeology round; the script joins them as separate items) to
# SESSION_START_MESSAGE when the audit-cadence script emits one. The
# cadence check is a soft nudge — running it through this helper means
# every code path below picks it up regardless of which mode-state
# branch fires. Skipped when another session already owns autonomous
# mode (Case 3) so we don't double-prompt while another session is alive.
_append_concept_audit_cadence() {
    local _cadence_script="$REPO_ROOT/.agent/hooks/_shared/check_audit_cadence.py"
    if [[ ! -x "$_cadence_script" ]]; then
        return 0
    fi
    local _cadence_msg
    _cadence_msg=$("$_cadence_script" 2>/dev/null || true)
    if [[ -z "$_cadence_msg" ]]; then
        return 0
    fi
    if [[ -n "$SESSION_START_MESSAGE" ]]; then
        SESSION_START_MESSAGE="${SESSION_START_MESSAGE}

ALSO REQUIRED (separate item — do not treat as resolved by handling the prompt above): ${_cadence_msg}"
    else
        SESSION_START_MESSAGE="$_cadence_msg"
        SESSION_START_NEEDS_PROMPT=true
    fi
}

# Helper: append the auto-pr convergence nudge (WI-lapap) when the last N
# auto-pr invocations contain a non-convergent run.
#
# This lives at SESSION START, not only at stop, because the stop hook never
# reaches its own nudge when autonomous mode is OFF — the vendor adapter
# approves and exits before sourcing stop_logic.sh. OFF is a normal working
# mode here, so a stop-only wire-up would be an instrument that does not run in
# the configuration it was written for: the very defect WI-lapap names, which
# is that INV-rahib's ledger had a writer and no reader.
#
# Soft nudge, same contract as the cadence check above: silent when the ledger
# is missing, empty or clean, and any failure is swallowed.
_append_autopr_convergence() {
    local _nudge_script="$REPO_ROOT/.agent/hooks/_shared/autopr_convergence_nudge.py"
    if [[ ! -f "$_nudge_script" ]] || ! command -v python3 &>/dev/null; then
        return 0
    fi
    local _msg
    _msg=$(python3 "$_nudge_script" "$REPO_ROOT" --line 2>/dev/null || true)
    if [[ -z "$_msg" ]]; then
        return 0
    fi
    if [[ -n "$SESSION_START_MESSAGE" ]]; then
        SESSION_START_MESSAGE="${SESSION_START_MESSAGE}

ALSO (separate item): ${_msg}"
    else
        SESSION_START_MESSAGE="$_msg"
        SESSION_START_NEEDS_PROMPT=true
    fi
}

# Helper: append the scheduled-run nudge (WI-lapof, WI-zutub) when a scheduled
# run is red and no open tracker row names it, when its newest verdict is too
# old, or when the status cannot be checked. A red cron gate sat unread for
# four days (INV-fugus), again on 2026-09-23, and through the 10.0.0 release,
# because nothing put the verdict in front of the agent. The nudge reads the
# verdict the scheduled runs publish to origin/badges with local git commands
# (after one fetch bounded at 2 s), needs no virtualenv, and says so in one
# line when it cannot determine the status instead of printing nothing.
#
# The same call appends the sync line: in a checkout that merges at an origin
# which is not GitHub's, how far GitHub is behind it and what waits on a
# person (sync_status_nudge.py, whose docstring holds the thresholds). In any
# other checkout that script prints nothing and makes no network call.
#
# THE TWO RUN AT THE SAME TIME. The hook has 5 s for everything and prints
# nothing at all when they run out, and the scheduled-run script alone can use
# most of that (a remote that does not answer, a red verdict, a slow tracker).
# Run one after the other, the sync script's own bounded fetch pushed that
# case past the limit and cost the whole session-start message. So the sync
# script runs in the background while the scheduled-run script runs, and its
# line (the first of the two) is collected afterwards.
_append_cron_status() {
    local _shared="$REPO_ROOT/.agent/hooks/_shared" _sync_out="" _sync_pid=""
    if [[ -f "$_shared/sync_status_nudge.py" ]] && command -v python3 &>/dev/null; then
        _sync_out=$(mktemp 2>/dev/null || true)
        if [[ -n "$_sync_out" ]]; then
            python3 "$_shared/sync_status_nudge.py" "$REPO_ROOT" >"$_sync_out" 2>/dev/null &
            _sync_pid=$!
        fi
    fi
    local _cron_msg=""
    if [[ -f "$_shared/cron_status_nudge.py" ]] && command -v python3 &>/dev/null; then
        _cron_msg=$(python3 "$_shared/cron_status_nudge.py" "$REPO_ROOT" 2>/dev/null || true)
    fi
    if [[ -n "$_sync_pid" ]]; then
        wait "$_sync_pid" 2>/dev/null || true
        _append_nudge_line "$(cat "$_sync_out" 2>/dev/null || true)"
        rm -f "$_sync_out"
    fi
    _append_nudge_line "$_cron_msg"
}

# Helper: append one nudge's line, as a separate item, to the session-start
# message. An empty line adds nothing.
_append_nudge_line() {
    local _msg="$1"
    if [[ -z "$_msg" ]]; then
        return 0
    fi
    if [[ -n "$SESSION_START_MESSAGE" ]]; then
        SESSION_START_MESSAGE="${SESSION_START_MESSAGE}

ALSO (separate item): ${_msg}"
    else
        SESSION_START_MESSAGE="$_msg"
        SESSION_START_NEEDS_PROMPT=true
    fi
}

# Helper: format an epoch-seconds timestamp as a coarse "X ago" string.
# Buckets: <60s → seconds, <60m → minutes, <24h → hours, else days.
# Coarseness is intentional — the purpose is "is this stale or fresh?",
# not precise reporting. Rounded down (the floor of the delta) so a 23m
# 59s gap reads as "23m ago" rather than appearing fresher than it is.
_format_time_ago() {
    local _ts="$1"
    if [[ -z "$_ts" ]] || ! [[ "$_ts" =~ ^[0-9]+$ ]]; then
        echo "unknown"
        return 0
    fi
    local _now
    _now=$(date +%s)
    local _delta=$(( _now - _ts ))
    if (( _delta < 0 )); then
        # Clock skew or future-dated mtime; report as "just now" rather
        # than a confusing negative duration.
        echo "just now"
    elif (( _delta < 60 )); then
        echo "${_delta}s ago"
    elif (( _delta < 3600 )); then
        echo "$(( _delta / 60 ))m ago"
    elif (( _delta < 86400 )); then
        echo "$(( _delta / 3600 ))h ago"
    else
        echo "$(( _delta / 86400 ))d ago"
    fi
}

# Helper: append a prompt asking the agent whether to load the prior
# session's handoff notes when ``agent_notes.json`` exists with a
# non-empty ``notes`` field. Symmetric write-side complement to the
# session-end agent-notes refresh (recover-state-playbook §"Session-end
# agent-notes refresh"): the read-side trigger that closes the
# fresh-session recovery loop.
#
# Behaviour:
#   - Skipped if jq is unavailable (we can't safely parse the JSON).
#   - Skipped if the notes file is missing or its ``notes`` field is
#     empty / whitespace.
#   - Otherwise, appends a one-line prompt naming both ages and the
#     exact command (``./scripts/agent-notes --show``) the agent should
#     ask the user about. The agent decides whether to load the notes
#     into context based on the user's answer; the hook itself never
#     dumps notes content into the system reminder (preserves the
#     user's option to skip stale handoffs).
_append_agent_notes_status() {
    if ! command -v jq >/dev/null 2>&1; then
        return 0
    fi
    local _repo_name="${REPO_ROOT##*/}"
    local _notes_file="$HOME/${_repo_name}_lab_notebook/guidance_log/agent_notes.json"
    if [[ ! -f "$_notes_file" ]]; then
        return 0
    fi
    local _notes_content
    _notes_content=$(jq -r '.notes // ""' "$_notes_file" 2>/dev/null)
    # Treat whitespace-only notes (spaces, tabs, newlines) as empty so
    # the prompt doesn't fire on a notes file that an
    # --append-with-empty-string corner case left technically non-empty.
    local _notes_stripped
    _notes_stripped=$(printf '%s' "$_notes_content" | tr -d '[:space:]')
    if [[ -z "$_notes_stripped" ]]; then
        return 0
    fi
    local _notes_mtime
    _notes_mtime=$(stat -c %Y "$_notes_file" 2>/dev/null) || return 0
    local _notes_age
    _notes_age=$(_format_time_ago "$_notes_mtime")

    local _last_transcript="$REPO_ROOT/.agent/.last_session_transcript.jsonl"
    local _session_clause=""
    if [[ -f "$_last_transcript" ]]; then
        local _session_mtime
        _session_mtime=$(stat -c %Y "$_last_transcript" 2>/dev/null)
        if [[ -n "$_session_mtime" ]]; then
            _session_clause=", last session ended $(_format_time_ago "$_session_mtime")"
        fi
    fi

    local _msg="agent_notes.json was last updated ${_notes_age}${_session_clause}. Ask the user whether to load the prior session's handoff via \`./scripts/agent-notes --show\` before starting work."

    if [[ -n "$SESSION_START_MESSAGE" ]]; then
        SESSION_START_MESSAGE="${SESSION_START_MESSAGE}

ALSO REQUIRED (separate item — do not treat as resolved by handling the prompt above): ${_msg}"
    else
        SESSION_START_MESSAGE="$_msg"
        SESSION_START_NEEDS_PROMPT=true
    fi
}

# Case 0: respawn from the agent-supervisor daemon (WI-sakod / WI-razub).
# When HYPERGUMBO_RESPAWN=1, the supervisor just spawned this CLI because
# the prior session was stuck or dead. Instead of pausing to ask the human
# for a mode (the prior session was doing just that, and stagnated), we:
#   (a) auto-enable autonomous mode for THIS session per autonomous_intent.txt
#       (the project-level intent, split out in WI-pobon), and
#   (b) emit the generic seed prompt so the agent begins work immediately.
# Intent=OFF defends against misconfiguration: if the supervisor spawned
# us but the human flipped intent OFF in between, we fall through to the
# normal OFF prompt rather than forcing autonomous mode on.
if [[ "${HYPERGUMBO_RESPAWN:-}" == "1" ]]; then
    _INTENT_FILE="$REPO_ROOT/autonomous_intent.txt"
    _INTENT="OFF"
    if [[ -f "$_INTENT_FILE" ]]; then
        _INTENT_RAW=$(head -1 "$_INTENT_FILE" 2>/dev/null | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')
        case "$_INTENT_RAW" in
            OFF|FALSE)    _INTENT="OFF" ;;
            BROAD|TRUE)   _INTENT="BROAD" ;;
            DEEP)         _INTENT="DEEP" ;;
            *)            _INTENT="OFF" ;;
        esac
    fi
    if [[ "$_INTENT" != "OFF" ]]; then
        # Auto-enable autonomous mode for THIS session. Narrow write (does
        # NOT touch autonomous_intent.txt, which the supervisor owns).
        "$REPO_ROOT/scripts/loop-toggle" --set-session-mode "$_INTENT" >/dev/null 2>&1 || true
        SESSION_START_NEEDS_PROMPT=true
        SESSION_START_MESSAGE="Please familiarize yourself with this repo. Once you have done so, please set autonomous mode to DEEP."
        _append_concept_audit_cadence
        _append_autopr_convergence
        _append_cron_status
        _append_agent_notes_status
        return 0 2>/dev/null || true
    fi
    # Intent=OFF while supervisor-spawned: fall through to the normal
    # OFF-mode human-prompt path below. The supervisor shouldn't have
    # spawned in that case, but this preserves graceful degradation.
fi

# Read current mode
_RAW_MODE=$(head -1 "$REPO_ROOT/AUTONOMOUS_MODE.txt" 2>/dev/null || true)
_MODE=$(echo "$_RAW_MODE" | sed 's/ *pid=[0-9]*//' | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')
_STORED_PID=$(echo "$_RAW_MODE" | grep -oP 'pid=\K[0-9]+' 2>/dev/null || true)

# Case 1: Autonomous mode is OFF or unset
if [[ -z "$_MODE" || "$_MODE" == "off" || "$_MODE" == "false" ]]; then
    SESSION_START_NEEDS_PROMPT=true
    SESSION_START_MESSAGE="Autonomous mode is OFF. Before starting work, ask the user which mode to use: BROAD, DEEP, or OFF. Then run: ./scripts/loop-toggle <choice>"
    _append_concept_audit_cadence
    _append_autopr_convergence
    _append_cron_status
    _append_agent_notes_status
    return 0 2>/dev/null || true
fi

# Case 2: Autonomous mode is set but PID is stale (dead process)
if [[ -n "$_STORED_PID" && ! -d "/proc/$_STORED_PID" ]]; then
    SESSION_START_NEEDS_PROMPT=true
    SESSION_START_MESSAGE="Autonomous mode was ${_MODE^^} but the previous session (pid=$_STORED_PID) has ended. Before starting work, ask the user which mode to use: BROAD, DEEP, or OFF. Then run: ./scripts/loop-toggle <choice>"
    _append_concept_audit_cadence
    _append_autopr_convergence
    _append_cron_status
    _append_agent_notes_status
    return 0 2>/dev/null || true
fi

# Case 3: Autonomous mode is set with a live PID that isn't ours.
# This means another session owns the autonomous lock.  Don't prompt —
# the other session is still running.
if [[ -n "$_STORED_PID" ]]; then
    # Check if the stored PID is an ancestor of this process
    _check_pid=$$
    _is_ancestor=false
    while [[ $_check_pid -gt 1 ]]; do
        if [[ "$_check_pid" == "$_STORED_PID" ]]; then
            _is_ancestor=true
            break
        fi
        _check_pid=$(awk '/^PPid:/ {print $2}' "/proc/$_check_pid/status" 2>/dev/null) || break
    done
    if [[ "$_is_ancestor" == "false" && -d "/proc/$_STORED_PID" ]]; then
        # Another live session owns autonomous mode — no prompt needed
        SESSION_START_NEEDS_PROMPT=false
        SESSION_START_MESSAGE=""
        return 0 2>/dev/null || true
    fi
fi

# Case 4: Mode is active, PID matches or was just set — all good
SESSION_START_NEEDS_PROMPT=false
SESSION_START_MESSAGE=""
_append_concept_audit_cadence
_append_autopr_convergence
_append_cron_status
_append_agent_notes_status
