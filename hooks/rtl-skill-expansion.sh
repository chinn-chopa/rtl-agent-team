#!/bin/sh
# Direct slash commands bypass Skill tool hooks. Run the same local preflight
# before starting completion tracking; a denied expansion creates no skill loop.

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib/json-util.sh"
. "$SCRIPT_DIR/lib/hook-output-util.sh"
. "$SCRIPT_DIR/lib/skill-event-util.sh"
jsonu_detect_parser
NATIVE_ENTRY=false
RESUME_ENTRY=false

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
    if str(uuid.UUID(session)) != session:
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
  # Serialize native entry before reading or changing the shared phase state.
  # Never take over an existing entry lock based on its age or PID alone.
  . "$SCRIPT_DIR/lib/flock-util.sh"
  ENTRY_LOCK="$RAT_DIR/phase-entry"
  [ ! -L "$ENTRY_LOCK.lock" ] || _native_refuse "refusing a linked entry lock"
  acquire_lock "$ENTRY_LOCK" strict || _native_refuse "phase entry is busy or interrupted; verify its owner before recovery"
  trap 'release_lock "$ENTRY_LOCK"' 0
  trap 'exit 2' HUP INT TERM
  for STATE_FILE in compliance-state.json compliance-report.json spawn-context.json \
      skill-active.json p4-state.json p5a-state.json p5b-state.json \
      p4-state.json.tmp p5a-state.json.tmp p5b-state.json.tmp; do
    [ ! -L "$RAT_DIR/state/$STATE_FILE" ] ||
      _native_refuse "refusing a linked state file"
  done
  ACTIVE_STATE="$RAT_DIR/state/skill-active.json"
  if [ -e "$ACTIVE_STATE" ]; then
    [ -f "$ACTIVE_STATE" ] || _native_refuse "invalid completion state file"
    ACTIVE_OWNER=$(jsonu_get_file_path_string "$ACTIVE_STATE" owner_session_id)
    ENTRY_SESSION=$(jsonu_get_root_string "$INPUT" session_id)
    [ -n "$ACTIVE_OWNER" ] && [ "$ACTIVE_OWNER" = "$ENTRY_SESSION" ] ||
      _native_refuse "active completion state belongs to another or unverified session"
    ACTIVE_SKILL=$(jsonu_get_file_path_string "$ACTIVE_STATE" skill)
    REQUESTED_SKILL=$(jsonu_get_root_string "$INPUT" skill)
    [ "rtl-agent-team:$ACTIVE_SKILL" = "$REQUESTED_SKILL" ] ||
      _native_refuse "another skill owns the active completion state"
    [ "$(jsonu_get_file_path_bool "$ACTIVE_STATE" active)" = true ] &&
      [ "$(jsonu_get_file_path_bool "$ACTIVE_STATE" all_complete)" = false ] ||
      _native_refuse "finalize the existing completion state before entering a phase"
    RESUME_ENTRY=true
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
    ENTRY_HOOK=$1
    shift
    printf '%s' "$INPUT" | sh "$SCRIPT_DIR/$ENTRY_HOOK" --native-entry "$@"
  else
    printf '%s' "$INPUT" | sh "$SCRIPT_DIR/$1"
  fi
}

if [ "$RESUME_ENTRY" = true ]; then
  PREFLIGHT=$(_run_entry_hook rtl-phase-state-bootstrap.sh --preflight-only) || exit 2
else
  PREFLIGHT=$(_run_entry_hook rtl-phase-state-bootstrap.sh) || exit 2
fi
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

if [ "$RESUME_ENTRY" = true ]; then
  PRE_CTX=$(_extract_ctx "$PREFLIGHT")
  emit_post_context "$PRE_CTX [RTL Skill Completion Loop RESUMED] Existing owner state retained. Resume pending work; do not dispatch a second orchestrator or restart the phase."
fi

ACTIVATION=$(_run_entry_hook rtl-skill-activation.sh) || exit 2
# Ownership may change between the two legacy child hooks. Preserve a late
# refusal rather than hiding it behind previously collected bootstrap context.
if [ "$(jsonu_get_root_string "$ACTIVATION" "decision")" = "block" ]; then
  printf '%s' "$ACTIVATION"
  [ "$NATIVE_ENTRY" = false ] || exit 2
  exit 0
fi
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
