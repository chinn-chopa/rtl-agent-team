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
