#!/bin/sh
# Direct slash commands bypass Skill tool hooks. Run the same local preflight
# before starting completion tracking; a denied expansion creates no skill loop.

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib/json-util.sh"
. "$SCRIPT_DIR/lib/hook-output-util.sh"
. "$SCRIPT_DIR/lib/skill-event-util.sh"
jsonu_detect_parser
NATIVE_ENTRY=false

_native_refuse() {
  printf '%s\n' "[RAT phase entry] $1" >&2
  exit 2
}

if [ "$#" -gt 0 ]; then
  [ "$#" -eq 2 ] && [ "$1" = "--native-entry" ] ||
    _native_refuse "usage: --native-entry rtl-agent-team:<action-skill>"
  [ "$JSONU_PARSER_MODE" != "sed" ] || _native_refuse "a structured JSON parser is required"
  NATIVE_PY=$(jsonu_python) || _native_refuse "Python >= 3.9 is required"
  # A direct action command, not a host hook event. Bind it to the current
  # Codex thread, bundled catalog and actual project working directory.
  INPUT=$("$NATIVE_PY" -c '
import json
import os
from pathlib import Path
import re
import sys
import uuid

try:
    skill = sys.argv[1]
    if not re.fullmatch(r"rtl-agent-team:[a-z0-9][a-z0-9-]*", skill):
        raise ValueError("expected a qualified RAT action skill")
    short = skill.split(":", 1)[1]
    plugin = Path(sys.argv[2]).resolve()
    criteria = json.loads((plugin / "skill-completion-criteria.json").read_text(encoding="utf-8"))
    if (not (plugin / "skills" / short / "SKILL.md").is_file()
            or not isinstance(criteria.get(short), str) or not criteria[short]):
        raise ValueError("unknown or untracked RAT action skill")
    session = os.environ.get("CODEX_THREAD_ID", "")
    if str(uuid.UUID(session)) != session.lower():
        raise ValueError("a canonical Codex thread ID is required")
    cwd = Path.cwd().resolve()
    override = os.environ.get("RAT_PROJECT_ROOT")
    if override and Path(override).resolve() != cwd:
        raise ValueError("run from the explicit RAT project root")
    print(json.dumps({"hook_event_name": "RatExplicitSkillEntry",
                      "cwd": str(cwd), "session_id": session, "skill": skill}))
except (OSError, ValueError, TypeError, AttributeError) as exc:
    print("[RAT phase entry] " + str(exc), file=sys.stderr)
    sys.exit(2)
' "$2" "$SCRIPT_DIR/..") || exit 2
  NATIVE_ENTRY=true
  RAT_PROJECT_ROOT=$(jsonu_get_root_string "$INPUT" "cwd")
  CLAUDE_PLUGIN_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)
  export RAT_PROJECT_ROOT CLAUDE_PLUGIN_ROOT
  . "$SCRIPT_DIR/lib/rat-dir-util.sh"
  CWD="$RAT_PROJECT_ROOT"
  RAT_DIR=$(rat_project_dir "$CWD") || _native_refuse "initialize the project first"
  [ -n "$RAT_DIR" ] || _native_refuse "initialize the project first"
  CWD=$(dirname "$RAT_DIR")
  RAT_PROJECT_ROOT="$CWD"
  if [ ! -f "$CWD/.claude/rules/rtl-coding-conventions.md" ] &&
     [ ! -f "$HOME/.claude/rules/rtl-coding-conventions.md" ]; then
    _native_refuse "project setup is incomplete"
  fi
  # This slice does not replace the shared completion owner's active work.
  # Nested/parallel phase ownership is handled by the existing team protocol.
  for STATE_FILE in compliance-state.json compliance-report.json spawn-context.json \
      skill-active.json p4-state.json p5a-state.json p5b-state.json \
      p4-state.json.tmp p5a-state.json.tmp p5b-state.json.tmp; do
    [ ! -L "$RAT_DIR/state/$STATE_FILE" ] ||
      _native_refuse "refusing a linked state file"
  done
  if [ -f "$RAT_DIR/state/skill-active.json" ]; then
    ACTIVE_SKILL=$(jsonu_get_file_path_string "$RAT_DIR/state/skill-active.json" skill)
    REQUESTED_SKILL=$(jsonu_get_root_string "$INPUT" skill)
    [ "rtl-agent-team:$ACTIVE_SKILL" = "$REQUESTED_SKILL" ] ||
      _native_refuse "another skill owns the active completion state"
  fi
else
  INPUT=$(cat)
fi
HOOK_EVENT=$(jsonu_get_root_string "$INPUT" "hook_event_name")
if [ "$NATIVE_ENTRY" = true ]; then
  if [ "$HOOK_EVENT" != "RatExplicitSkillEntry" ] ||
     ! skillu_name "$INPUT" --native-entry >/dev/null; then
    _native_refuse "invalid explicit entry payload"
  fi
else
  [ "$HOOK_EVENT" = "UserPromptExpansion" ] || emit_post_continue
  skillu_name "$INPUT" >/dev/null || emit_post_continue
fi

_run_entry_hook() {
  if [ "$NATIVE_ENTRY" = true ]; then
    printf '%s' "$INPUT" | sh "$SCRIPT_DIR/$1" --native-entry
  else
    printf '%s' "$INPUT" | sh "$SCRIPT_DIR/$1"
  fi
}

PREFLIGHT=$(_run_entry_hook rtl-phase-state-bootstrap.sh) || exit 2
if [ "$(jsonu_get_root_string "$PREFLIGHT" "decision")" = "block" ]; then
  printf '%s' "$PREFLIGHT"
  [ "$NATIVE_ENTRY" = false ] || exit 2
  exit 0
fi

_extract_ctx() {
  case "$JSONU_PARSER_MODE" in
    jq)
      printf '%s' "$1" | jq -r '.hookSpecificOutput.additionalContext // empty | strings' 2>/dev/null
      ;;
    python)
      printf '%s' "$1" | "$JSONU_PY_BIN" -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
v = (d.get("hookSpecificOutput") or {}).get("additionalContext") if isinstance(d, dict) else None
if isinstance(v, str):
    sys.stdout.write(v)
' 2>/dev/null
      ;;
    *)
      printf '%s' "$1" | sed -n 's/.*"additionalContext"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1
      ;;
  esac
}

ACTIVATION=$(_run_entry_hook rtl-skill-activation.sh) || exit 2
PRE_CTX=$(_extract_ctx "$PREFLIGHT")
ACT_CTX=$(_extract_ctx "$ACTIVATION")
if [ "$NATIVE_ENTRY" = true ]; then
  case "$ACT_CTX" in
    *"[RTL Skill Completion Loop ACTIVATED]"*) ;;
    *) _native_refuse "completion state was not activated" ;;
  esac
fi
if [ -n "$PRE_CTX" ] && [ -n "$ACT_CTX" ]; then
  emit_post_context "$PRE_CTX $ACT_CTX"
elif [ -n "$PRE_CTX" ]; then
  emit_post_context "$PRE_CTX"
fi
printf '%s' "$ACTIVATION"
