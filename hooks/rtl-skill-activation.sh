#!/bin/sh
# RTL Skill Activation Hook: PreToolUse:Skill and PostToolUse:Skill
#   PreToolUse  — advisory context only: setup and phase prerequisites, and the
#                 rat-init-project template bootstrap.
#   PostToolUse — the Skill call ran: create the completion state that
#                 rtl-skill-completion-gate.sh enforces. PreToolUse runs before the
#                 permission decision and next to other PreToolUse hooks, so state
#                 created there would also start loops for denied or rejected calls.
# Reads completion criteria from skill-completion-criteria.json (plugin root).
# Input without hook_event_name is handled as PreToolUse.

INPUT=$(cat)
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib/json-util.sh"
. "$SCRIPT_DIR/lib/hook-output-util.sh"
. "$SCRIPT_DIR/lib/rat-dir-util.sh"
. "$SCRIPT_DIR/lib/posix-util.sh"
. "$SCRIPT_DIR/lib/team-gate-util.sh"
. "$SCRIPT_DIR/lib/skill-event-util.sh"
jsonu_detect_parser

CWD=$(jsonu_get_root_string "$INPUT" "cwd")
[ -z "$CWD" ] && CWD="$(pwd)"
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
HOOK_EVENT=$(jsonu_get_root_string "$INPUT" "hook_event_name")
[ -z "$HOOK_EVENT" ] && HOOK_EVENT="PreToolUse"

# Extract skill name from tool input
SKILL_NAME=$(skillu_name "$INPUT" "${1:-}")

# Only handle rtl-agent-team skills
case "$SKILL_NAME" in
  rtl-agent-team:*)
    SHORT_NAME="${SKILL_NAME#rtl-agent-team:}"
    ;;
  *)
    [ "$HOOK_EVENT" = "PostToolUse" ] && emit_post_continue
    emit_continue ""
    ;;
esac

# Skills that run before project setup or carry reference content only:
# self-reference (rat-init-project, rat-setup), passive policies (*-policy),
# file-extension conventions, and the routing reference.
is_setup_exempt() {
  case "$SHORT_NAME" in
    rat-init-project|rat-setup|*-policy|systemverilog|systemverilog-assertion|systemc|uvm|rtl-orchestrate)
      return 0 ;;
  esac
  return 1
}

# Init advisory: if project not initialized (.rat / .rtl-agent-team missing),
# point users at rat-init-project. No completion loop starts there.
INIT_HINT="[RAT] EDA settings can be used without project initialization. Use /rtl-agent-team:rat-init-project when managed templates and phase tracking are needed."
if ! rat_is_project "$CWD"; then
  [ "$HOOK_EVENT" = "PostToolUse" ] && emit_post_continue
  is_setup_exempt && emit_continue ""
  emit_continue "$INIT_HINT"
fi
RAT_DIR=$(rat_project_dir "$CWD")
CWD=$(dirname "$RAT_DIR")  # the project root, even when the session has cd'd into a subdirectory

has_setup_marker() {
  [ -f "$CWD/.claude/rules/rtl-coding-conventions.md" ] || [ -f "$HOME/.claude/rules/rtl-coding-conventions.md" ]
}

if [ "$HOOK_EVENT" != "PostToolUse" ]; then
  # ---- PreToolUse: advisory context only ----
  SETUP_EXTRA_CONTEXT=""
  if [ "$SHORT_NAME" = "rat-init-project" ]; then
    SETUP_EXTRA_CONTEXT="[rat-init-project] Run the explicit template installer from the skill; hooks do not install project files."
  fi

  if ! is_setup_exempt && ! has_setup_marker; then
    emit_continue "$INIT_HINT"
  fi

  # Phase entry soft prerequisites (WARNING only, not blocking — per Asymmetric Phase Gate Design)
  PHASE_PREREQ_WARN=""
  case "$SHORT_NAME" in
    rtl-p4-*|rtl-p4s-*|rat-p4p5-*)
      if [ ! -d "$CWD/docs/phase-3-uarch" ] || [ -z "$(ls "$CWD/docs/phase-3-uarch/" 2>/dev/null)" ]; then
        PHASE_PREREQ_WARN="[PHASE PREREQUISITE] Phase 3 uArch docs not found (docs/phase-3-uarch/). P4 skills expect upstream uArch artifacts."
      fi ;;
    rtl-p5-*|rtl-p5s-*|rtl-p5a-*|rtl-p5b-*)
      if [ ! -d "$CWD/rtl" ] || [ -z "$(ls "$CWD/rtl/" 2>/dev/null)" ]; then
        PHASE_PREREQ_WARN="[PHASE PREREQUISITE] Phase 4 RTL not found (rtl/). P5 skills expect RTL artifacts."
      fi ;;
    rtl-p6-*)
      if [ ! -f "$CWD/reviews/phase-5-verify/final-compliance.md" ]; then
        PHASE_PREREQ_WARN="[PHASE PREREQUISITE] Phase 5 final-compliance.md not found. P6 requires Phase 5 PASS verdict."
      fi ;;
  esac
  if [ -n "$PHASE_PREREQ_WARN" ]; then
    SETUP_EXTRA_CONTEXT="$SETUP_EXTRA_CONTEXT $PHASE_PREREQ_WARN"
  fi
  case "$HOOK_EVENT" in
    UserPromptExpansion|RatExplicitSkillEntry) ;;
    *) emit_continue "$SETUP_EXTRA_CONTEXT" ;;
  esac
fi

# Preserve advisory context collected during UserPromptExpansion even on early exits.
_emit_activation_done() {
  case "$HOOK_EVENT" in
    UserPromptExpansion|RatExplicitSkillEntry)
      [ -z "${SETUP_EXTRA_CONTEXT:-}" ] || emit_post_context "$SETUP_EXTRA_CONTEXT" ;;
  esac
  emit_post_continue
}

# ---- PostToolUse: the Skill call ran; start its completion loop ----
if ! is_setup_exempt && ! has_setup_marker; then
  [ "$HOOK_EVENT" = "UserPromptExpansion" ] && emit_continue "$INIT_HINT"
  emit_post_continue
fi
STATE_DIR="$RAT_DIR/state"
SKILL_STATE="$STATE_DIR/skill-active.json"
CRITERIA_FILE="$PLUGIN_ROOT/skill-completion-criteria.json"

# The explicit command already holds this lock across both child hooks.
if [ "$HOOK_EVENT" != RatExplicitSkillEntry ]; then
  . "$SCRIPT_DIR/lib/flock-util.sh"
  if ! skillu_begin_legacy_write "$RAT_DIR"; then
    skillu_refuse_legacy_write "$SHORT_NAME" "$PLUGIN_ROOT"
  fi
fi

# Team mode: worker sessions skip skill state management (leader only).
# A stale config is no team mode (teamu_config_is_stale removes it).
TEAM_CONFIG="$STATE_DIR/team-config.json"
if [ -f "$TEAM_CONFIG" ] && ! teamu_config_is_stale "$STATE_DIR"; then
  TEAM_MODE=$(jsonu_get_file_path_bool "$TEAM_CONFIG" "team_mode")
  if [ "$TEAM_MODE" = "true" ]; then
    # In-process teammates and subagents (an agent_id) never drive the leader's loop,
    # whatever the leader value: autopilot's config has no leader at all.
    AGENT_ID=$(jsonu_get_root_string "$INPUT" "agent_id")
    if [ -n "$AGENT_ID" ]; then
      _emit_activation_done
    fi
    SESSION_ID=$(jsonu_session_id "$INPUT")
    LEADER_ID=$(teamu_verified_leader "$STATE_DIR") || LEADER_ID=""
    case "$LEADER_ID" in
      ''|*'<'*|*'$'*) ;;  # unknown/unverified leader: session manages its own loop (fail-closed)
      *)
        # A known other session is not the leader. An unknown session may be the leader,
        # so it starts the loop (fail-closed, as the Stop gates enforce the gate for it).
        if [ -n "$SESSION_ID" ] && [ "$SESSION_ID" != "$LEADER_ID" ]; then
          _emit_activation_done
        fi
        ;;
    esac
  fi
fi

# Record native ownership from the explicit entry's validated thread, not from
# a cached audit session or a Claude fallback identifier.
OWNER_FIELD=""
if [ "$HOOK_EVENT" = "RatExplicitSkillEntry" ]; then
  ENTRY_OWNER=$(jsonu_get_root_string "$INPUT" "session_id")
  if [ -z "$ENTRY_OWNER" ] || [ "$ENTRY_OWNER" != "${CODEX_THREAD_ID:-}" ]; then
    printf '%s\n' "[RAT] invalid native phase owner" >&2
    exit 2
  fi
  OWNER_FIELD=",
  \"owner_session_id\": \"$(jsonu_escape "$ENTRY_OWNER")\""
fi

# G6: Legacy re-invocation handling. Native resume is handled before bootstrap.
if [ -f "$SKILL_STATE" ]; then
  if [ "$HOOK_EVENT" = "RatExplicitSkillEntry" ]; then
    printf '%s\n' "[RAT] refusing to replace an existing native completion state" >&2
    exit 2
  fi
  CURRENT_SKILL=$(sed -n 's/.*"skill"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$SKILL_STATE")
  if [ "$CURRENT_SKILL" = "$SHORT_NAME" ]; then
    # Same skill re-invoked: user intentionally restarting — reset counter
    rm -f "$SKILL_STATE"
  else
    _emit_activation_done
  fi
fi

# Read criteria for this skill from config
if [ ! -f "$CRITERIA_FILE" ]; then
  _emit_activation_done
fi

# Extract criteria for this skill using grep+sed (no jq dependency)
CRITERIA=$(sed -n "s/.*\"${SHORT_NAME}\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$CRITERIA_FILE")

if [ -z "$CRITERIA" ]; then
  # No criteria defined for this skill, allow without loop
  _emit_activation_done
fi

# Create state file atomically (safe under concurrent writes)
mkdir -p "$STATE_DIR"
TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date +%Y-%m-%dT%H:%M:%S+00:00)
if ! ratu_state_write "$SKILL_STATE" << SKILLEOF
{
  "skill": "${SHORT_NAME}",
  "active": true,
  "iteration": 1,
  "max_iterations": 5,
  "use_escalation_ladder": true,
  "strategy": "primary",
  "dynamic_prompt": "",
  "pending": "${CRITERIA}",
  "all_complete": false,
  "compliance_authority": null,
  "max_primary": null,
  "max_fallback": null,
  "started_at": "${TIMESTAMP}"${OWNER_FIELD}
}
SKILLEOF
then
  printf '%s\n' "[RAT] failed to write completion state" >&2
  exit 2
fi

# Audit: log host skill_invoke or explicit command skill_entry
_AUDIT_LIB="$SCRIPT_DIR/lib/audit-util.sh"
if [ -f "$_AUDIT_LIB" ]; then
  . "$SCRIPT_DIR/lib/flock-util.sh"
  . "$_AUDIT_LIB"
  _SKI_SID=$(audit_session_id "$CWD")
  if [ -n "$_SKI_SID" ] && [ -d "$RAT_DIR/audit/$_SKI_SID" ]; then
    _SKI_SAFE=$(jsonu_escape "$SHORT_NAME")
    _SKI_PHASE=""
    # Resolve phase from spawn-context-util if available
    _SKI_SCTX="$SCRIPT_DIR/lib/spawn-context-util.sh"
    if [ -f "$_SKI_SCTX" ]; then
      . "$_SKI_SCTX"
      _SKI_PHASE=$(sctx_skill_to_phase "$SHORT_NAME")
    fi
    [ -z "$_SKI_PHASE" ] && _SKI_PHASE="null"
    _SKI_EVENT="skill_invoke"
    [ "$HOOK_EVENT" != "RatExplicitSkillEntry" ] || _SKI_EVENT="skill_entry"
    audit_trace_append "$CWD" \
      "{\"event\":\"${_SKI_EVENT}\",\"agent\":\"${_SKI_SAFE}\",\"phase\":${_SKI_PHASE},\"detail\":\"Skill ${_SKI_SAFE} entry with criteria: ${CRITERIA}\",\"status\":\"started\"}" \
      >/dev/null
  fi
fi

emit_post_context "${SETUP_EXTRA_CONTEXT:-} [RTL Skill Completion Loop ACTIVATED] Skill ${SHORT_NAME} has started. Completion criteria: ${CRITERIA}. Stopping before every criterion is met returns the remaining criteria to you. When complete, set all_complete to true in ${SKILL_STATE}"
