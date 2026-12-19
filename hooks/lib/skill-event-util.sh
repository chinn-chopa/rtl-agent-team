#!/bin/sh
# Normalize only this plugin's Skill calls and directly typed commands.
# Requires json-util.sh with a detected parser.

skillu_name() {
  _SKU_EVENT=$(jsonu_get_root_string "$1" "hook_event_name")
  if [ "$_SKU_EVENT" = "UserPromptExpansion" ]; then
    [ "$(jsonu_get_root_string "$1" "expansion_type")" = "slash_command" ] || return 1
    _SKU_NAME=$(jsonu_get_root_string "$1" "command_name")
    _SKU_NAME=${_SKU_NAME#/}
    case "$_SKU_NAME" in
      rtl-agent-team:*) ;;
      *)
        # Some clients report a short name. Require a qualified original prompt
        # so another plugin's identically named command cannot acquire RAT state.
        _SKU_PROMPT=$(jsonu_get_root_string "$1" "prompt")
        # Trim leading whitespace and take first whitespace-delimited token (space, tab, newline).
        _SKU_QUALIFIED=$(printf '%s' "$_SKU_PROMPT" | awk 'NR==1 { gsub(/^[[:space:]]+/, ""); sub(/[[:space:]].*/, ""); print; exit }')
        [ "$_SKU_QUALIFIED" = "/rtl-agent-team:$_SKU_NAME" ] || return 1
        _SKU_NAME="rtl-agent-team:$_SKU_NAME"
        ;;
    esac
  elif [ "$_SKU_EVENT" = "RatExplicitSkillEntry" ]; then
    # Internal command dispatch only; hook stdin alone cannot activate this path.
    [ "${2:-}" = "--native-entry" ] || return 1
    _SKU_NAME=$(jsonu_get_root_string "$1" "skill")
  else
    case "$_SKU_EVENT" in ''|PreToolUse|PostToolUse) ;; *) return 1 ;; esac
    _SKU_TOOL=$(jsonu_get_root_string "$1" "tool_name")
    case "$_SKU_TOOL" in ''|Skill) ;; *) return 1 ;; esac
    _SKU_NAME=$(jsonu_get_input_string "$1" "skill")
  fi
  case "$_SKU_NAME" in
    rtl-agent-team:*)
      _SKU_SHORT=${_SKU_NAME#rtl-agent-team:}
      case "$_SKU_SHORT" in ''|*[!a-z0-9-]*) return 1 ;; esac
      printf '%s' "$_SKU_NAME"
      ;;
    *) return 1 ;;
  esac
}

# Read the explicit native owner. An absent field means legacy state; an
# invalid owner must never turn a native completion loop into a legacy loop.
# The sed fallback can still service legacy states but cannot authorize a
# native owner, whose generated state always includes the literal field name.
skillu_state_owner() {
  [ ! -L "$1" ] && [ -f "$1" ] || return 1
  case "$JSONU_PARSER_MODE" in
    jq)
      jq -ers 'if length != 1 or (.[0] | type) != "object" then error("invalid state")
        elif (.[0] | has("owner_session_id") | not) then ""
        else .[0].owner_session_id |
          if type == "string" and length == 36 and test("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
          then . else error("invalid owner") end
        end' "$1" 2>/dev/null
      ;;
    python)
      "$JSONU_PY_BIN" -c '
import json
import sys
import uuid
try:
    with open(sys.argv[1], encoding="utf-8") as source:
        state = json.load(source)
    if not isinstance(state, dict):
        sys.exit(1)
    if "owner_session_id" in state:
        owner = state["owner_session_id"]
        if not isinstance(owner, str) or str(uuid.UUID(owner)) != owner:
            sys.exit(1)
        print(owner)
except (OSError, ValueError, TypeError, AttributeError):
    sys.exit(1)
' "$1" 2>/dev/null
      ;;
    *)
      if grep -q '"owner_session_id"' "$1"; then
        return 1
      else
        [ "$?" -eq 1 ]
      fi
      ;;
  esac
}

# Serialize legacy phase writers against explicit entry and completion. A
# native-owned or unparseable active loop must never be treated as legacy.
# Call in the hook shell, not a command substitution: the trap owns the lock.
skillu_begin_legacy_write() {
  _SLW_LOCK="$1/phase-entry"
  [ ! -L "$_SLW_LOCK.lock" ] || return 1
  acquire_lock "$_SLW_LOCK" strict || return 1
  trap 'release_lock "$_SLW_LOCK"' 0
  trap 'exit 2' HUP INT TERM
  _SLW_STATE="$1/state/skill-active.json"
  if [ -e "$_SLW_STATE" ] || [ -L "$_SLW_STATE" ]; then
    _SLW_OWNER=$(skillu_state_owner "$_SLW_STATE") || return 1
    [ -z "$_SLW_OWNER" ] || return 1
  fi
  return 0
}

# Refuse tracked actions, not passive reference skills. An accepted Skill tool
# call cannot be retroactively denied; tell its caller not to dispatch work.
skillu_is_managed_action() {
  case "$1" in rat-init-project|rat-setup) return 0 ;; esac
  [ -f "$2/skill-completion-criteria.json" ] || return 1
  [ -n "$(jsonu_get_file_path_string "$2/skill-completion-criteria.json" "$1")" ]
}

skillu_refuse_legacy_write() {
  if ! skillu_is_managed_action "$1" "$2"; then
    emit_post_continue
  fi
  _SLW_MSG="[RAT] Phase entry refused: another native phase owns the state, or its ownership/lock cannot be verified. No phase state was changed. Do not start or restart this action."
  if [ "$HOOK_EVENT" = PostToolUse ]; then
    emit_post_context "$_SLW_MSG"
  fi
  emit_block "$_SLW_MSG"
}

# Completion admission under the shared phase-entry lock. Return in the hook
# shell so its exit trap keeps the lock held through the admitted gate.
# 0 = native owner, 1 = foreign/child (not applicable), 2 = busy lock,
# 3 = invalid state or identity, 4 = legacy (apply the existing team gate).
skillu_prepare_completion() {
  _SCO_LOCK="$1/phase-entry"
  if [ -L "$_SCO_LOCK.lock" ] || ! FLOCK_TIMEOUT=0 acquire_lock "$_SCO_LOCK" strict; then
    return 2
  fi
  trap 'release_lock "$_SCO_LOCK"' 0
  trap 'exit 2' HUP INT TERM
  _SCO_STATE="$1/state/skill-active.json"
  [ ! -L "$_SCO_STATE" ] || return 3
  [ -e "$_SCO_STATE" ] || return 4
  _SCO_OWNER=$(skillu_state_owner "$_SCO_STATE") || return 3
  [ -n "$_SCO_OWNER" ] || return 4
  # Do not infer native identity from Claude's environment or a child event.
  _SCO_SESSION=$(jsonu_get_root_string "$2" "session_id")
  _SCO_EVENT=$(jsonu_get_root_string "$2" "hook_event_name")
  _SCO_AGENT=$(jsonu_get_root_string "$2" "agent_id")
  [ -n "$_SCO_SESSION" ] || return 3
  [ "$_SCO_SESSION" = "$_SCO_OWNER" ] || return 1
  if [ "$_SCO_EVENT" = SubagentStop ] || [ -n "$_SCO_AGENT" ]; then
    return 1
  fi
  [ "$_SCO_EVENT" = Stop ] || return 3
  return 0
}
