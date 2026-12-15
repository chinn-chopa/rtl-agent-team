#!/bin/sh
# audit-util.sh — POSIX sh audit logging utility for RTL Agent Team hooks.
#
# Provides append-only trace logging, prompt capture, and session management.
# Follows the same patterns as json-util.sh and flock-util.sh.
#
# Requires: json-util.sh sourced and parser detected, flock-util.sh sourced.
#
# Usage:
#   . "$SCRIPT_DIR/lib/audit-util.sh"
#   audit_init_session "$CWD"
#   SEQ=$(audit_trace_append "$CWD" '{"event":"skill_invoke","agent":"spec-analyst"}')
#   audit_save_prompt "$CWD" "$SEQ" "spec-analyst" "Analyze the spec..."
#   audit_prune "$CWD" 10

# Session ID: prefer CLAUDE_CODE_SESSION_ID, then the legacy CLAUDE_SESSION_ID,
# then the cached file, fallback to timestamp+PID.
_AUDIT_SESSION_ID_CACHE=""

AUDIT_MAX_SESSIONS=${AUDIT_MAX_SESSIONS:-10}
AUDIT_MAX_SIZE_MB=${AUDIT_MAX_SIZE_MB:-50}

# Validate session ID against strict allowlist to prevent path traversal.
# Only allows alphanumeric, hyphen, underscore, and dot characters.
_audit_validate_session_id() {
  _AVSI_RAW="$1"
  # Strip any path separators or traversal segments
  _AVSI_CLEAN=$(printf '%s' "$_AVSI_RAW" | tr -cd 'A-Za-z0-9._-')
  # Reject empty, changed, or path-traversal tokens (., .., leading/trailing dots)
  _AVSI_VALID=true
  if [ -z "$_AVSI_CLEAN" ] || [ "$_AVSI_CLEAN" != "$_AVSI_RAW" ]; then
    _AVSI_VALID=false
  fi
  # Block "." and ".." explicitly
  case "$_AVSI_CLEAN" in
    .|..) _AVSI_VALID=false ;;
  esac
  # Block IDs starting or ending with dots (prevents hidden dirs and traversal variants)
  case "$_AVSI_CLEAN" in
    .*|*.) _AVSI_VALID=false ;;
  esac
  if [ "$_AVSI_VALID" = "false" ]; then
    _AVSI_CLEAN="$(date +%Y%m%d_%H%M%S)_$$"
  fi
  printf '%s' "$_AVSI_CLEAN"
}

# Return the current session ID (cached after first call).
audit_session_id() {
  _ASI_CWD="$1"
  if [ -n "$_AUDIT_SESSION_ID_CACHE" ]; then
    printf '%s' "$_AUDIT_SESSION_ID_CACHE"
    return 0
  fi

  # A session id from hook stdin JSON or env takes priority over the cached file
  # to prevent cross-session contamination.
  _ASI_ENV_ID=""
  if [ -n "${2:-${INPUT:-}}" ] && command -v jsonu_session_id >/dev/null 2>&1; then
    _ASI_ENV_ID=$(jsonu_session_id "${2:-${INPUT:-}}")
  fi
  [ -n "$_ASI_ENV_ID" ] || _ASI_ENV_ID=${CLAUDE_CODE_SESSION_ID:-${CLAUDE_SESSION_ID:-}}
  if [ -n "$_ASI_ENV_ID" ]; then
    _AUDIT_SESSION_ID_CACHE=$(_audit_validate_session_id "$_ASI_ENV_ID")
    printf '%s' "$_AUDIT_SESSION_ID_CACHE"
    return 0
  fi

  # Fallback: read from cached file (for environments without a session id)
  _ASI_RAT=$(rat_project_dir "$_ASI_CWD")
  _ASI_RC=$?
  [ "$_ASI_RC" -eq 2 ] && return 1
  [ -n "$_ASI_RAT" ] || _ASI_RAT="$_ASI_CWD/.rat"
  _ASI_ID_FILE="$_ASI_RAT/audit/session-id.txt"
  if [ -f "$_ASI_ID_FILE" ]; then
    _ASI_RAW=$(cat "$_ASI_ID_FILE" 2>/dev/null)
    _AUDIT_SESSION_ID_CACHE=$(_audit_validate_session_id "$_ASI_RAW")
    printf '%s' "$_AUDIT_SESSION_ID_CACHE"
    return 0
  fi

  # Last resort: generate timestamp-based ID
  _AUDIT_SESSION_ID_CACHE="$(date +%Y%m%d_%H%M%S)_$$"
  printf '%s' "$_AUDIT_SESSION_ID_CACHE"
}

# All managed audit writes and pruning share one outer strict storage lock.
# Subshell callers own the trap, leaving their caller's phase lock intact.
_audit_check_paths() {
  "$_AUDIT_PY" "$SCRIPT_DIR/../scripts/audit_storage.py" check "$@"
}

_audit_storage_enter() {
  _AUDIT_PY=$(jsonu_python) || return 1
  _AUDIT_DIR="$1/audit"
  _AUDIT_ROOT_LOCK="$_AUDIT_DIR/.storage"
  _audit_check_paths d "$1" d "$_AUDIT_DIR" d "$_AUDIT_ROOT_LOCK.lock" || return 1
  mkdir -p "$_AUDIT_DIR" || return 1
  acquire_lock "$_AUDIT_ROOT_LOCK" strict || return 1
  trap 'release_lock "$_AUDIT_ROOT_LOCK"' 0
  trap 'exit 2' HUP INT TERM
}

# SessionStart establishes an open receipt before pruning can consider the
# directory; a failed later trace append leaves the session protected.
audit_init_session() (
  _AIS_CWD="$1"
  _AIS_STATE=$(rat_project_dir "$_AIS_CWD")
  _AIS_RC=$?
  [ "$_AIS_RC" -eq 2 ] && return 1
  if [ -z "$_AIS_STATE" ] && [ ! -d "$_AIS_CWD/rtl" ] && [ ! -d "$_AIS_CWD/docs" ]; then
    return 1
  fi
  [ -n "$_AIS_STATE" ] || _AIS_STATE="$_AIS_CWD/.rat"
  _AIS_ID=$(audit_session_id "$_AIS_CWD")
  [ -n "$_AIS_ID" ] || return 1
  _audit_storage_enter "$_AIS_STATE" || return 1
  _AIS_SESSION_DIR="$_AUDIT_DIR/$_AIS_ID"
  _audit_check_paths d "$_AIS_SESSION_DIR" d "$_AIS_SESSION_DIR/prompts" \
    f "$_AIS_SESSION_DIR/trace.jsonl" f "$_AIS_SESSION_DIR/session-open" \
    f "$_AUDIT_DIR/session-id.txt" || return 1
  mkdir -p "$_AIS_SESSION_DIR/prompts" || return 1
  touch "$_AIS_SESSION_DIR/session-open" || return 1
  printf '%s' "$_AIS_ID" > "$_AUDIT_DIR/session-id.txt"
)

# Only an actual SessionEnd with an explicit identity can retire the open
# receipt. Failure is conservative: retain the session and all evidence.
audit_end_session() (
  _AES_CWD="$1"
  _AES_ID="$2"
  [ -n "$_AES_ID" ] && [ "${#_AES_ID}" -le 128 ] &&
    [ "$(_audit_validate_session_id "$_AES_ID")" = "$_AES_ID" ] || return 1
  _AES_RAT=$(rat_project_dir "$_AES_CWD") || return 1
  _audit_storage_enter "$_AES_RAT" || return 1
  _AES_SESSION="$_AUDIT_DIR/$_AES_ID"
  _audit_check_paths d "$_AES_SESSION" f "$_AES_SESSION/trace.jsonl" \
    f "$_AES_SESSION/session-open" || return 1
  _audit_append_locked "$_AES_SESSION" \
    '{"event":"session_end","agent":"system","status":"completed"}' session-end >/dev/null || return 1
  rm -f "$_AES_SESSION/session-open"
)

# Native spawn correlation is checked while holding the existing trace lock.
# Reject malformed traces, duplicate starts, orphan/mismatched completions and
# replays. Legacy audit callers do not request this stricter transition.
_audit_native_spawn_transition() {
  [ -f "$1" ] && [ ! -L "$1" ] || return 1
  _ANST_PY=$(jsonu_python) || return 1
  printf '%s' "$2" | "$_ANST_PY" -c '
import json
import sys

try:
    event = json.load(sys.stdin)
    with open(sys.argv[1], encoding="utf-8") as trace:
        previous = [json.loads(line) for line in trace]
    related = [item for item in previous
               if item.get("tool_use_id") == event["tool_use_id"]]
    if event["event"] == "spawn_start":
        valid = not related
    else:
        valid = (event["event"] == "spawn_complete"
                 and len(related) == 1
                 and related[0].get("event") == "spawn_start"
                 and related[0].get("status") == "started"
                 and related[0].get("agent") == event["agent"]
                 and related[0].get("spawn_api") == event["spawn_api"]
                 and related[0].get("requested_task_name", "")
                     == event.get("requested_task_name", "")
                 and all(related[0].get(key) == event.get(key) for key in (
                     "requested_role_body_sha256", "requested_message_sha256")))
    sys.exit(0 if valid else 1)
except (OSError, KeyError, TypeError, ValueError, AttributeError):
    sys.exit(1)
' "$1" 2>/dev/null
}

# Append a trace event to trace.jsonl. Adds ts and seq automatically.
# Usage: SEQ=$(audit_trace_append "$CWD" '{"event":"spawn_start","agent":"foo"}')
# The input JSON must NOT include ts or seq — they are prepended.
# Returns the sequence number on stdout.
audit_trace_append() (
  _ATA_CWD="$1"
  _ATA_JSON="$2"
  _ATA_MODE="${3:-}"
  _ATA_ID=$(audit_session_id "$_ATA_CWD")

  if [ -z "$_ATA_ID" ]; then
    printf '0'
    return 1
  fi

  _ATA_RAT=$(rat_project_dir "$_ATA_CWD"); _ATA_RC=$?
  [ "$_ATA_RC" -ne 2 ] || return 1
  [ -n "$_ATA_RAT" ] || _ATA_RAT="$_ATA_CWD/.rat"
  _audit_storage_enter "$_ATA_RAT" || return 1
  _audit_append_locked "$_AUDIT_DIR/$_ATA_ID" "$_ATA_JSON" "$_ATA_MODE"
)

# Caller holds the outer storage lock for creation, append and retention.
_audit_append_locked() {
  _ATA_SESSION="$1"
  _ATA_JSON="$2"
  _ATA_MODE="$3"
  _ATA_TRACE="$_ATA_SESSION/trace.jsonl"
  _audit_check_paths d "$_ATA_SESSION" f "$_ATA_TRACE" d "$_ATA_TRACE.lock" || return 1
  mkdir -p "$_ATA_SESSION" || return 1
  acquire_lock "$_ATA_TRACE" strict || return 1
  _ATA_TRACE_KIND=f
  [ "$_ATA_MODE" != session-end ] || _ATA_TRACE_KIND=t
  if ! _audit_check_paths "$_ATA_TRACE_KIND" "$_ATA_TRACE" || { [ "$_ATA_MODE" = native-spawn ] &&
       ! _audit_native_spawn_transition "$_ATA_TRACE" "$_ATA_JSON"; }; then
    release_lock "$_ATA_TRACE"
    return 1
  fi

  _ATA_TS=$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date +%Y-%m-%dT%H:%M:%S+00:00)
  _ATA_SEQ=0
  if [ -f "$_ATA_TRACE" ]; then
    _ATA_SEQ=$(wc -l < "$_ATA_TRACE" | tr -d ' ')
  fi
  _ATA_SEQ=$((_ATA_SEQ + 1))
  # Merge ts and seq into the JSON object.
  _ATA_BODY=$(printf '%s' "$_ATA_JSON" | sed 's/^[[:space:]]*{//')
  if ! printf '{"ts":"%s","seq":%s,%s\n' "$_ATA_TS" "$_ATA_SEQ" "$_ATA_BODY" >> "$_ATA_TRACE"; then
    release_lock "$_ATA_TRACE"
    return 1
  fi
  release_lock "$_ATA_TRACE"
  printf '%s' "$_ATA_SEQ"
}

# Save an agent prompt to the prompts directory.
# Usage: audit_save_prompt "$CWD" "$SEQ" "agent-name" "prompt content"
audit_save_prompt() (
  _ASP_CWD="$1"
  _ASP_SEQ="$2"
  _ASP_AGENT="$3"
  _ASP_CONTENT="$4"
  _ASP_ID=$(audit_session_id "$_ASP_CWD")

  if [ -z "$_ASP_ID" ] || [ -z "$_ASP_CONTENT" ]; then
    return 1
  fi

  _ASP_RAT=$(rat_project_dir "$_ASP_CWD"); _ASP_RC=$?
  [ "$_ASP_RC" -ne 2 ] || return 1
  [ -n "$_ASP_RAT" ] || _ASP_RAT="$_ASP_CWD/.rat"
  case "$_ASP_SEQ" in ''|*[!0-9]*) return 1 ;; esac
  _audit_storage_enter "$_ASP_RAT" || return 1
  _ASP_DIR="$_AUDIT_DIR/$_ASP_ID/prompts"
  _audit_check_paths d "$_AUDIT_DIR/$_ASP_ID" d "$_ASP_DIR" || return 1
  mkdir -p "$_ASP_DIR" || return 1

  # Sanitize agent name to prevent path traversal (strip to basename-safe token)
  _ASP_SAFE_AGENT=$(printf '%s' "$_ASP_AGENT" | tr -cd 'A-Za-z0-9._-')
  [ -z "$_ASP_SAFE_AGENT" ] && _ASP_SAFE_AGENT="unknown-agent"

  # Zero-pad seq to 3 digits
  _ASP_PAD=$(printf '%03d' "$_ASP_SEQ" 2>/dev/null || printf '%s' "$_ASP_SEQ")
  _ASP_FILE="$_ASP_DIR/${_ASP_PAD}_${_ASP_SAFE_AGENT}.md"

  _audit_check_paths f "$_ASP_FILE" || return 1
  printf '%s\n' "$_ASP_CONTENT" > "$_ASP_FILE"
)

# Count and size are soft limits: never prune open or unresolved sessions.
# Usage: audit_prune "$CWD" 10
audit_prune() (
  _APR_CWD="$1"
  _APR_MAX="${2:-$AUDIT_MAX_SESSIONS}"
  _APR_RAT=$(rat_project_dir "$_APR_CWD"); _APR_RC=$?
  [ "$_APR_RC" -ne 2 ] || return 1
  [ -n "$_APR_RAT" ] || _APR_RAT="$_APR_CWD/.rat"
  [ -d "$_APR_RAT/audit" ] || return 0
  _APR_CURRENT=$(audit_session_id "$_APR_CWD")
  # Retention is opportunistic; a busy storage lock defers pruning.
  FLOCK_TIMEOUT=0 _audit_storage_enter "$_APR_RAT" || return 0
  "$_AUDIT_PY" "$SCRIPT_DIR/../scripts/audit_storage.py" prune "$_AUDIT_DIR" "$_APR_CURRENT" "$_APR_MAX" "$AUDIT_MAX_SIZE_MB"
)
