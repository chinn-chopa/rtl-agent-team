#!/bin/sh
# RTL Audit Spawn Complete: PostToolUse:Agent hook
# Records spawn_complete event in the audit trace after an agent is spawned.

INPUT=$(cat)
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib/json-util.sh"
. "$SCRIPT_DIR/lib/hook-output-util.sh"
. "$SCRIPT_DIR/lib/rat-dir-util.sh"
jsonu_detect_parser

CWD=$(jsonu_get_root_string "$INPUT" "cwd")  # the session's cwd, not the agent's
[ -z "$CWD" ] && CWD="$(pwd)"
RAT_DIR=$(rat_project_dir "$CWD")
[ -z "$RAT_DIR" ] && { emit_post_continue; }
CWD=$(dirname "$RAT_DIR")  # the project root, even when the session has cd'd into a subdirectory

# Select the actual host's schema; do not infer RAT identity from a generic worker.
jsonu_spawn_event "$INPUT" PostToolUse || emit_post_continue
SHORT_NAME="$SPAWN_ROLE"
if [ "$SPAWN_MODE" = native-spawn ] && [ "$SHORT_NAME" != opaque-v2 ] && [ ! -f "$SCRIPT_DIR/../agents/$SHORT_NAME.md" ]; then
  emit_post_continue
fi

# Check if audit is initialized
_AUDIT_LIB="$SCRIPT_DIR/lib/audit-util.sh"
if [ ! -f "$_AUDIT_LIB" ]; then
  emit_post_continue
fi

. "$SCRIPT_DIR/lib/flock-util.sh"
. "$_AUDIT_LIB"

_SID=$(audit_session_id "$CWD")
if [ "$SPAWN_MODE" = native-spawn ]; then
  _SPAWN_SID=$(jsonu_get_root_string "$INPUT" session_id)
  if [ -z "$_SPAWN_SID" ] || [ "$_SID" != "$_SPAWN_SID" ] ||
     [ -L "$RAT_DIR/audit" ] || [ -L "$RAT_DIR/audit/$_SPAWN_SID" ]; then
    emit_post_continue
  fi
fi
if [ -z "$_SID" ] || [ ! -d "$RAT_DIR/audit/$_SID" ]; then
  emit_post_continue
fi

# Log spawn_complete event
_SAFE_AGENT=$(jsonu_escape "$SHORT_NAME")
_AUDIT_FIELDS=""
if [ "$SPAWN_MODE" = native-spawn ]; then
  _AUDIT_FIELDS=",\"tool_use_id\":\"$(jsonu_escape "$SPAWN_CALL_ID")\",\"spawn_api\":\"$SPAWN_API\""
  if [ "$SPAWN_API" = v2 ]; then
    _AUDIT_FIELDS="${_AUDIT_FIELDS},\"requested_task_name\":\"$SPAWN_REQUEST_TASK\",\"task_name\":\"$SPAWN_TASK_NAME\"${SPAWN_HANDOFF_AUDIT}"
  else
    _AUDIT_FIELDS="${_AUDIT_FIELDS},\"agent_id\":\"$(jsonu_escape "$SPAWN_AGENT_ID")\""
  fi
fi
audit_trace_append "$CWD" \
  "{\"event\":\"spawn_complete\",\"agent\":\"${_SAFE_AGENT}\",\"detail\":\"Agent ${_SAFE_AGENT} spawn completed\",\"status\":\"success\"${_AUDIT_FIELDS}}" "$SPAWN_MODE" \
  >/dev/null || emit_post_continue

printf '{"continue":true,"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":"[SPAWN OK] %s"}}' "$_SAFE_AGENT"
