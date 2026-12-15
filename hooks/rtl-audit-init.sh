#!/bin/sh
# RTL Audit Init: SessionStart/SessionEnd hooks
# Initializes audit session directory for trace logging.
# Separate from rtl-orchestrator-inject.sh to maintain single responsibility.

INPUT=$(cat)
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib/json-util.sh"
. "$SCRIPT_DIR/lib/flock-util.sh"
. "$SCRIPT_DIR/lib/rat-dir-util.sh"
. "$SCRIPT_DIR/lib/audit-util.sh"
jsonu_detect_parser
AUDIT_EVENT=$(jsonu_get_root_string "$INPUT" hook_event_name)

CWD=$(jsonu_get_root_string "$INPUT" "cwd")
[ -z "$CWD" ] && CWD="$(pwd)"

# Only initialize audit when RAT marker exists (.rat/ or legacy .rtl-agent-team/).
# Generic directories like rtl/ or docs/ are not RAT markers — they only become
# meaningful once a rtl-agent-team skill has been invoked at least once.
if ! rat_is_project "$CWD"; then
  if [ "$AUDIT_EVENT" = SessionEnd ]; then
    printf '{"continue":true}'
    exit 0
  fi
  printf '{"hookSpecificOutput":{"hookEventName":"SessionStart"}}'
  exit 0
fi
RAT_DIR=$(rat_project_dir "$CWD")
CWD=$(dirname "$RAT_DIR")  # the project root, even when the session has cd'd into a subdirectory

if [ "$AUDIT_EVENT" = SessionEnd ]; then
  END_SESSION=$(jsonu_get_root_string "$INPUT" session_id)
  if ! audit_end_session "$CWD" "$END_SESSION" >/dev/null; then
    printf '%s\n' '[RAT audit] SessionEnd could not record completion; session remains open.' >&2
    exit 1
  fi
  printf '{"continue":true}'
  exit 0
fi

# Initialize session and prune old sessions
if ! audit_init_session "$CWD" ||
   ! audit_trace_append "$CWD" '{"event":"session_start","agent":"system","status":"started"}' >/dev/null; then
  printf '%s\n' '[RAT audit] SessionStart could not initialize the audit trace.' >&2
  exit 1
fi
audit_prune "$CWD" "$AUDIT_MAX_SESSIONS"

# Minimal valid SessionStart JSON to satisfy hook output schema
# (hookEventName is required by Claude Code's hook output validator).
printf '{"hookSpecificOutput":{"hookEventName":"SessionStart"}}'
