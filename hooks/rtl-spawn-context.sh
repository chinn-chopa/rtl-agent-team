#!/bin/sh
# RTL Spawn Context Hook: PreToolUse:Agent
# Refreshes spawn-context.json whenever an rtl-agent-team orchestrator (PHASE_MAP below)
# is spawned through the Agent tool, including direct spawns that bypass a Skill.

INPUT=$(cat)
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib/json-util.sh"
. "$SCRIPT_DIR/lib/hook-output-util.sh"
. "$SCRIPT_DIR/lib/spawn-context-util.sh"
. "$SCRIPT_DIR/lib/rat-dir-util.sh"

jsonu_detect_parser

CWD=$(jsonu_get_root_string "$INPUT" "cwd")  # the session's cwd, not the agent's
[ -z "$CWD" ] && CWD="$(pwd)"
RAT_DIR=$(rat_project_dir "$CWD")
[ -z "$RAT_DIR" ] && { emit_continue; }
CWD=$(dirname "$RAT_DIR")  # the project root, even when the session has cd'd into a subdirectory

# Select the actual host's schema; do not infer RAT identity from a generic worker.
jsonu_spawn_event "$INPUT" PreToolUse || emit_post_continue
SHORT_NAME="$SPAWN_ROLE"
if [ "$SPAWN_MODE" = native-spawn ] && [ "$SHORT_NAME" != opaque-v2 ] && [ ! -f "$SCRIPT_DIR/../agents/$SHORT_NAME.md" ]; then
  emit_post_continue
fi

# Map agent name to corresponding skill name for phase resolution.
# Agent names like "p4-implement-orchestrator" → skill "rtl-p4-implement"
SKILL_NAME=""
case "$SHORT_NAME" in
  # BEGIN GENERATED PHASE_MAP
  # Non-team orchestrators → non-team skills
  p1-research-orchestrator)       SKILL_NAME="p1-spec-research" ;;
  p2-arch-orchestrator)           SKILL_NAME="p2-arch-design" ;;
  p3-uarch-orchestrator)          SKILL_NAME="rtl-p3-uarch-design" ;;
  p4-implement-orchestrator)      SKILL_NAME="rtl-p4-implement" ;;
  p4s-bugfix-orchestrator)        SKILL_NAME="rtl-p4s-bugfix" ;;
  p4s-refactor-orchestrator)      SKILL_NAME="rtl-p4s-refactor" ;;
  p4s-unit-test-orchestrator)     SKILL_NAME="rtl-p4s-unit-test" ;;
  p4-rtl-sanity-orchestrator)     SKILL_NAME="rtl-p4-rapid-impl" ;;
  p4-block-parallel-coordinator)  SKILL_NAME="rtl-p4-block-parallel" ;;
  p5-verify-orchestrator)         SKILL_NAME="rtl-p5-verify" ;;
  p5a-functional-closure-orchestrator) SKILL_NAME="rtl-p5a-functional-closure" ;;
  p5b-silicon-validation-orchestrator) SKILL_NAME="rtl-p5b-silicon-validation" ;;
  p5s-func-verify-orchestrator)   SKILL_NAME="rtl-p5s-func-verify" ;;
  p5s-integration-orchestrator)   SKILL_NAME="rtl-p5s-integration-test" ;;
  p5s-sva-orchestrator)           SKILL_NAME="rtl-p5s-sva-check" ;;
  p5s-cdc-orchestrator)           SKILL_NAME="rtl-p5s-cdc-verify" ;;
  p5s-protocol-orchestrator)      SKILL_NAME="rtl-p5s-protocol-verify" ;;
  p5s-perf-orchestrator)          SKILL_NAME="rtl-p5s-perf-verify" ;;
  p5s-coverage-orchestrator)      SKILL_NAME="rtl-p5s-coverage-analyze" ;;
  p5s-uvm-orchestrator)           SKILL_NAME="rtl-p5s-uvm-verify" ;;
  p6-review-orchestrator)         SKILL_NAME="rtl-p6-design-review" ;;
  p7-exploration-orchestrator)    SKILL_NAME="rtl-p7-exploration" ;;
  review-refactor-orchestrator)   SKILL_NAME="rtl-review-refactor" ;;
  autopilot-orchestrator)         SKILL_NAME="rat-auto-design" ;;
  spec-to-uarch-orchestrator)     SKILL_NAME="rat-p1p3-spec-uarch" ;;
  uarch-to-verify-orchestrator)   SKILL_NAME="rat-p4p5-impl-verify" ;;
  dse-orchestrator)               SKILL_NAME="rat-dse" ;;
  ppa-optimizer-dc-orchestrator)  SKILL_NAME="rtl-ppa-optimize-dc" ;;
  ppa-optimizer-dc)               SKILL_NAME="rtl-ppa-optimize-dc" ;;
  # Team orchestrators → merged phase skills
  # END GENERATED PHASE_MAP
  *) SKILL_NAME="" ;;
esac

# Only mapped orchestrators may refresh the shared phase manifest. Coordinate
# with explicit phase entry and completion before checking its current owner.
if [ -n "$SKILL_NAME" ]; then
  . "$SCRIPT_DIR/lib/flock-util.sh"
  . "$SCRIPT_DIR/lib/skill-event-util.sh"
  SPAWN_PHASE_LOCK="$RAT_DIR/phase-entry"
  if [ -L "$SPAWN_PHASE_LOCK.lock" ] || ! FLOCK_TIMEOUT=0 acquire_lock "$SPAWN_PHASE_LOCK" strict; then
    emit_block "[RAT] Phase entry or completion is busy; cannot refresh spawn context."
  fi
  trap 'release_lock "$SPAWN_PHASE_LOCK"' 0
  trap 'exit 2' HUP INT TERM
  SPAWN_STATE="$RAT_DIR/state/skill-active.json"
  if [ -e "$SPAWN_STATE" ] || [ -L "$SPAWN_STATE" ]; then
    SPAWN_OWNER=$(skillu_state_owner "$SPAWN_STATE") ||
      emit_block "[RAT] Cannot verify the active phase owner; spawn context retained."
    if [ -n "$SPAWN_OWNER" ]; then
      if [ "$SPAWN_MODE" != native-spawn ] ||
         [ "$(jsonu_get_root_string "$INPUT" session_id)" != "$SPAWN_OWNER" ] ||
         [ -n "$(jsonu_get_root_string "$INPUT" agent_id)" ] ||
         [ "$(jsonu_get_file_path_string "$SPAWN_STATE" skill)" != "$SKILL_NAME" ] ||
         [ "$(jsonu_get_file_path_bool "$SPAWN_STATE" active)" != true ] ||
         [ "$(jsonu_get_file_path_bool "$SPAWN_STATE" all_complete)" != false ]; then
        emit_block "[RAT] Orchestrator spawn does not match the active native phase owner and skill."
      fi
    elif [ "$SPAWN_MODE" = native-spawn ]; then
      emit_block "[RAT] An existing legacy completion loop has no native owner."
    fi
  fi
  [ ! -L "$RAT_DIR/state/spawn-context.json" ] ||
    emit_block "[RAT] Refusing a linked spawn manifest."
  # Legacy direct Agent calls can precede audit initialization. Native calls
  # must first have an accepted start receipt in their own session trace.
  if [ "$SPAWN_MODE" != native-spawn ]; then
    sctx_write_manifest "$CWD" "$SKILL_NAME"
  fi
fi

_native_spawn_unrecorded() {
  if [ "$SPAWN_MODE" = native-spawn ] && [ -n "$SKILL_NAME" ]; then
    emit_block "[RAT] No verified native spawn_start receipt; spawn context retained."
  fi
  emit_post_continue
}

NATIVE_START_RECORDED=false

# Audit: log spawn_start event
_AUDIT_LIB="$SCRIPT_DIR/lib/audit-util.sh"
if [ -f "$_AUDIT_LIB" ]; then
  . "$SCRIPT_DIR/lib/flock-util.sh"
  . "$_AUDIT_LIB"
  _AUDIT_SID=$(audit_session_id "$CWD")
  if [ "$SPAWN_MODE" = native-spawn ]; then
    # The native decoder has already validated the explicit session ID. Never
    # authorize a native start with a fallback session marker or another ID.
    _SPAWN_SID=$(jsonu_get_root_string "$INPUT" session_id)
    if [ -z "$_SPAWN_SID" ] || [ "$_AUDIT_SID" != "$_SPAWN_SID" ] ||
       [ -L "$RAT_DIR/audit" ] || [ -L "$RAT_DIR/audit/$_SPAWN_SID" ] ||
       [ -L "$RAT_DIR/audit/$_SPAWN_SID/prompts" ]; then
      _native_spawn_unrecorded
    fi
  fi
  if [ -n "$_AUDIT_SID" ] && [ -d "$RAT_DIR/audit/$_AUDIT_SID" ]; then
    _AUDIT_PHASE=$(sctx_skill_to_phase "$SKILL_NAME")
    [ -z "$_AUDIT_PHASE" ] && _AUDIT_PHASE="null"
    _AUDIT_SAFE_AGENT=$(jsonu_escape "$SHORT_NAME")
    _AUDIT_SAFE_SKILL=$(jsonu_escape "$SKILL_NAME")
    _AUDIT_FIELDS=""
    if [ "$SPAWN_MODE" = native-spawn ]; then
      _AUDIT_FIELDS=",\"tool_use_id\":\"$(jsonu_escape "$SPAWN_CALL_ID")\",\"spawn_api\":\"$SPAWN_API\""
      if [ "$SPAWN_API" = v2 ]; then
        _AUDIT_FIELDS="${_AUDIT_FIELDS},\"requested_task_name\":\"$SPAWN_REQUEST_TASK\"${SPAWN_HANDOFF_AUDIT}"
      fi
    fi
    _AUDIT_SEQ=$(audit_trace_append "$CWD" \
      "{\"event\":\"spawn_start\",\"agent\":\"${_AUDIT_SAFE_AGENT}\",\"phase\":${_AUDIT_PHASE},\"detail\":\"Spawning ${_AUDIT_SAFE_AGENT} via ${_AUDIT_SAFE_SKILL}\",\"status\":\"started\"${_AUDIT_FIELDS}}" "$SPAWN_MODE") || _native_spawn_unrecorded
    [ "$SPAWN_MODE" != native-spawn ] || NATIVE_START_RECORDED=true

    # Capture the actual host-specific spawn prompt/message.
    _AUDIT_PROMPT="$SPAWN_MESSAGE"
    if [ -n "$_AUDIT_PROMPT" ]; then
      audit_save_prompt "$CWD" "$_AUDIT_SEQ" "$SHORT_NAME" "$_AUDIT_PROMPT"
    fi
  fi
fi

if [ "$SPAWN_MODE" = native-spawn ] && [ -n "$SKILL_NAME" ]; then
  [ "$NATIVE_START_RECORDED" = true ] || _native_spawn_unrecorded
  sctx_write_manifest "$CWD" "$SKILL_NAME" ||
    emit_block "[RAT] Native spawn context could not be refreshed; do not dispatch."
fi

emit_post_continue
