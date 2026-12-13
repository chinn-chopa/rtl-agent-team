#!/bin/sh
# Skill preflight and accepted-call state bootstrap.
# Initializes phase state files for new P4/P5A/P5B action skills.

INPUT=$(cat)
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
. "$SCRIPT_DIR/lib/json-util.sh"
. "$SCRIPT_DIR/lib/spawn-context-util.sh"
. "$SCRIPT_DIR/lib/posix-util.sh"
. "$SCRIPT_DIR/lib/hook-output-util.sh"
. "$SCRIPT_DIR/lib/rat-dir-util.sh"
. "$SCRIPT_DIR/lib/skill-event-util.sh"

jsonu_detect_parser
HOOK_EVENT=$(jsonu_get_root_string "$INPUT" "hook_event_name")
[ -n "$HOOK_EVENT" ] || HOOK_EVENT="PreToolUse"

CWD=$(jsonu_get_root_string "$INPUT" "cwd")
[ -z "$CWD" ] && CWD="$(pwd)"
RAT_DIR=$(rat_project_dir "$CWD")
[ -z "$RAT_DIR" ] && { emit_continue; }
CWD=$(dirname "$RAT_DIR")  # the project root, even when the session has cd'd into a subdirectory
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"

SKILL_NAME=$(skillu_name "$INPUT" "${1:-}")
case "$SKILL_NAME" in
  rtl-agent-team:*)
    SHORT_NAME="${SKILL_NAME#rtl-agent-team:}"
    ;;
  *)
    emit_continue ""
    ;;
esac

SETUP_HINT=""
if [ "$JSONU_PARSER_MODE" = "sed" ]; then
  SETUP_HINT="[ENV WARNING] No jq/python JSON parser available — running in fallback (sed) mode. For stability, run /rtl-agent-team:rat-init-project and ensure jq or python3 is available."
fi

# P5B gate: P5B needs a fresh P5A PASS. It runs before the state writes below
# (compliance state and report, spawn-context manifest), so a call it denies
# leaves them as they were. Like the template bootstrap, it applies only once
# the project is set up.
if [ "$HOOK_EVENT" != "PostToolUse" ] && [ "$SHORT_NAME" = "rtl-p5b-silicon-validation" ] &&
   { [ -f "$CWD/.claude/rules/rtl-coding-conventions.md" ] || [ -f "$HOME/.claude/rules/rtl-coding-conventions.md" ]; }; then
  P5A_STATE="$RAT_DIR/state/p5a-state.json"
  if [ ! -f "$P5A_STATE" ]; then
    MSG="[P5B Gate BLOCKED] P5A functional closure state file ${P5A_STATE} not found. P5B needs a P5A PASS first: ask the user whether to run /rtl-agent-team:rtl-p5a-functional-closure now."
    if [ -n "$SETUP_HINT" ]; then
      MSG="$MSG $SETUP_HINT"
    fi
    emit_block "$MSG"
  fi

  # Keep the verdict as JSON so a multiline string cannot be reduced to its first line.
  P5A_VERDICT=""
  case "$JSONU_PARSER_MODE" in
    jq) P5A_VERDICT=$(jq -cs 'if length == 1 then .[0].gates.p5a_exit.verdict else null end' "$P5A_STATE" 2>/dev/null) ;;
    python) P5A_VERDICT=$("$JSONU_PY_BIN" -c 'import json, sys; print(json.dumps(json.load(open(sys.argv[1]))["gates"]["p5a_exit"]["verdict"]))' "$P5A_STATE" 2>/dev/null) ;;
  esac
  if [ "$P5A_VERDICT" != '"pass"' ]; then
    MSG="[P5B Gate BLOCKED] P5A handoff insufficient: gates.p5a_exit.verdict must be the JSON string \"pass\". P5B needs a P5A PASS."
    if [ "$P5A_VERDICT" = '"fail"' ]; then
      MSG="[P5B Gate BLOCKED] P5A handoff insufficient: gates.p5a_exit.verdict=fail. P5B needs a P5A PASS: ask the user how to proceed."
    fi
    if [ -n "$SETUP_HINT" ]; then
      MSG="$MSG $SETUP_HINT"
    fi
    emit_block "$MSG"
  fi

  # Track retirement is not P5A closure. Check nanosecond freshness and
  # the persistent RTL edit watermark, including missing tracked files.
  P5A_PY=$(jsonu_python) || P5A_PY=""
  if [ -z "$P5A_PY" ] || ! "$P5A_PY" "$SCRIPT_DIR/../scripts/rtl_change_snapshot.py" "$CWD" "$RAT_DIR/state" --p5a-freshness; then
    emit_block "[P5B Gate BLOCKED] RTL changes or unverifiable tracking after P5A PASS (stale functional closure). Ask the user whether to re-run /rtl-agent-team:rtl-p5a-functional-closure now."
  fi
fi

# The explicit command already holds this lock across both child hooks.
if [ "$HOOK_EVENT" != RatExplicitSkillEntry ] &&
   { [ "$HOOK_EVENT" != PreToolUse ] || skillu_is_managed_action "$SHORT_NAME" "$PLUGIN_ROOT"; }; then
  . "$SCRIPT_DIR/lib/flock-util.sh"
  if ! skillu_begin_legacy_write "$RAT_DIR"; then
    skillu_refuse_legacy_write "$SHORT_NAME" "$PLUGIN_ROOT"
  fi
fi

# Loading a Skill can still be denied after PreToolUse. Do not switch the phase,
# discard its prior report, or deploy state until the Skill call has succeeded.
[ "$HOOK_EVENT" != "PreToolUse" ] || emit_continue "$SETUP_HINT"
# A resumed native action revalidates prerequisites, but must not reset its phase.
if [ "$HOOK_EVENT" = "RatExplicitSkillEntry" ] && [ "${2:-}" = "--preflight-only" ]; then
  emit_continue "$SETUP_HINT"
fi

TEMPLATE=""
TARGET=""
case "$SHORT_NAME" in
  rtl-p4-rapid-impl)
    TEMPLATE="$PLUGIN_ROOT/skills/rtl-p4-rapid-impl-policy/templates/p4-state.json"
    TARGET="$RAT_DIR/state/p4-state.json"
    ;;
  rtl-p5a-functional-closure)
    TEMPLATE="$PLUGIN_ROOT/skills/rtl-p5a-functional-closure-policy/templates/p5a-state.json"
    TARGET="$RAT_DIR/state/p5a-state.json"
    ;;
  rtl-p5b-silicon-validation)
    TEMPLATE="$PLUGIN_ROOT/skills/rtl-silicon-validation-policy/templates/p5b-state.json"
    TARGET="$RAT_DIR/state/p5b-state.json"
    ;;
  *) ;;
esac


_bootstrap_failure() {
  if [ "$HOOK_EVENT" = RatExplicitSkillEntry ]; then
    printf '%s\n' "[RAT phase entry] $1; phase initialization incomplete. Inspect state before retrying." >&2
    exit 2
  fi
  emit_continue "$SETUP_HINT [RAT] $1"
}

# Validate native write targets and required template before mutating any
# phase state. In particular mv must never treat a state file as a directory.
if [ "$HOOK_EVENT" = RatExplicitSkillEntry ]; then
  BOOTSTRAP_PY=$(jsonu_python) || _bootstrap_failure "Python is required for phase state validation"
  if ! "$BOOTSTRAP_PY" - "$RAT_DIR/state" "$TARGET" "$TEMPLATE" <<'PY'
import json
from pathlib import Path
import stat
import sys


def regular(path, missing=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return False
        raise
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        raise ValueError(f"not a regular unlinked file: {path}")
    return True


try:
    state = Path(sys.argv[1])
    for name in ("compliance-state.json", "compliance-report.json", "spawn-context.json", "skill-active.json"):
        regular(state / name, missing=True)
    if sys.argv[2]:
        target = Path(sys.argv[2])
        source = target if regular(target, missing=True) else Path(sys.argv[3])
        regular(source)
        content = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(content, dict) or content.get("phase") != target.name.split("-", 1)[0]:
            raise ValueError("invalid phase template/state")
except (OSError, ValueError, TypeError) as exc:
    print(exc, file=sys.stderr)
    sys.exit(1)
PY
  then
    _bootstrap_failure "invalid phase state target or template"
  fi
fi

# Compliance state bootstrap — iron requirement paths per phase
# Overwrite if phase changed (prevents stale upstream paths from prior phase)
# NOTE: Must run BEFORE sctx_write_manifest() which reads compliance-state.json
# NOTE: Gated on setup marker to preserve pre-setup behavior (no filesystem writes
#       for uninitialized projects)
if [ -f "$CWD/.claude/rules/rtl-coding-conventions.md" ] || [ -f "$HOME/.claude/rules/rtl-coding-conventions.md" ]; then
  _CS_FILE="$RAT_DIR/state/compliance-state.json"
  _cs_current_phase=""
  if [ -f "$_CS_FILE" ]; then
    _cs_current_phase=$(jsonu_get_file_path_string "$_CS_FILE" "phase")
  fi
  if [ ! -f "$_CS_FILE" ] || [ "$_cs_current_phase" != "$SHORT_NAME" ]; then
    _cs_upstream=""
    _cs_open=""
    case "$SHORT_NAME" in
      # BEGIN GENERATED PHASE_MAP
      p2-arch-design)
        _cs_upstream='["docs/phase-1-research/iron-requirements.json"]'
        _cs_open="docs/phase-1-research/open-requirements.json"
        ;;
      rtl-p3-uarch-design)
        _cs_upstream='["docs/phase-1-research/iron-requirements.json","docs/phase-2-architecture/iron-requirements.json"]'
        _cs_open="docs/phase-2-architecture/open-requirements.json"
        ;;
      rtl-p4-implement|rtl-p4-rapid-impl|rtl-p4-block-parallel|rat-p4p5-impl-verify|rtl-p5-verify|rtl-p5a-functional-closure|rtl-p5b-silicon-validation|rtl-p6-design-review)
        _cs_upstream='["docs/phase-1-research/iron-requirements.json","docs/phase-2-architecture/iron-requirements.json","docs/phase-3-uarch/iron-requirements.json"]'
        _cs_open=""
        ;;
      # END GENERATED PHASE_MAP
    esac

    if [ -n "$_cs_upstream" ]; then
      mkdir -p "$RAT_DIR/state" || _bootstrap_failure "could not create phase state directory"
      if ! ratu_state_write "$_CS_FILE" << _CS_EOF
{
  "phase": "$SHORT_NAME",
  "upstream_iron_paths": $_cs_upstream,
  "open_requirements_path": "$_cs_open"
}
_CS_EOF
      then
        _bootstrap_failure "could not write compliance state"
      fi
      # New phase: invalidate any prior-phase compliance-report.json so the
      # completion gate cannot auto-satisfy compliance-pass from an upstream run.
      rm -f "$RAT_DIR/state/compliance-report.json" 2>/dev/null || _bootstrap_failure "could not invalidate prior compliance report"
    fi
  elif [ -f "$_CS_FILE" ]; then
    # Same-phase re-invocation: content is still correct. Refresh the marker
    # mtime AND drop any prior-run compliance-report.json outright, so THIS run
    # must produce a fresh report rather than reusing the last run's PASS.
    # (Deleting the report — not just comparing mtimes — avoids the same-second
    # boundary where a prior report and the touched marker share a timestamp.)
    touch "$_CS_FILE" 2>/dev/null || _bootstrap_failure "could not refresh compliance state"
    rm -f "$RAT_DIR/state/compliance-report.json" 2>/dev/null || _bootstrap_failure "could not invalidate prior compliance report"
  fi
fi

# Write spawn context manifest for agent context handoff.
SCTX_MSG=""
sctx_write_manifest "$CWD" "$SHORT_NAME"
SCTX_RC=$?
if [ "$SCTX_RC" -eq 0 ]; then
  SCTX_MSG=$(sctx_summary "$CWD")
elif [ "$HOOK_EVENT" = RatExplicitSkillEntry ]; then
  _bootstrap_failure "could not write spawn manifest"
fi
if [ -n "$SCTX_MSG" ]; then
  if [ -n "$SETUP_HINT" ]; then
    SETUP_HINT="$SETUP_HINT $SCTX_MSG"
  else
    SETUP_HINT="$SCTX_MSG"
  fi
fi

# Skip remaining bootstrap (template copying) if project setup marker is absent.
if [ ! -f "$CWD/.claude/rules/rtl-coding-conventions.md" ] && [ ! -f "$HOME/.claude/rules/rtl-coding-conventions.md" ]; then
  emit_continue "$SETUP_HINT"
fi


# Resume-friendly: never overwrite existing state.
[ -n "$TARGET" ] || emit_continue "$SETUP_HINT"
if [ -f "$TARGET" ]; then
  emit_continue "$SETUP_HINT"
fi

if [ ! -f "$TEMPLATE" ]; then
  [ "$HOOK_EVENT" != RatExplicitSkillEntry ] || _bootstrap_failure "phase template missing"
  emit_continue "$SETUP_HINT"
fi

mkdir -p "$(dirname "$TARGET")" || _bootstrap_failure "could not create phase state directory"
TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date +%Y-%m-%dT%H:%M:%S+00:00)
PHASE_JSON=$(sed "s/{{TIMESTAMP}}/${TIMESTAMP}/g" "$TEMPLATE") || _bootstrap_failure "could not render phase template"
printf '%s\n' "$PHASE_JSON" | ratu_state_write "$TARGET" || _bootstrap_failure "could not write phase state"

emit_continue "$SETUP_HINT"
