#!/bin/sh
# Shared JSON helper utilities for hooks.
# Supports parser preference: jq -> python3/python -> sed fallback.

jsonu_escape() {
  # Escape JSON-special characters and control bytes (U+0000–U+001F).
  # Tiered: jq (full) → python (full) → sed+tr (best-effort fallback).
  if command -v jq >/dev/null 2>&1; then
    printf '%s' "$1" | jq -Rs '.' 2>/dev/null | sed 's/^"//; s/"$//' | tr -d '\n'
  elif [ -n "${JSONU_PY_BIN:-}" ]; then
    printf '%s' "$1" | "$JSONU_PY_BIN" -c 'import json,sys; s=sys.stdin.read(); print(json.dumps(s)[1:-1], end="")' 2>/dev/null
  else
    printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g; s/	/\\t/g' | tr '\001-\037' '[ *]'
  fi
}

# Same rules as rat_select_python (hooks/lib/python-util.sh), which callers of this file
# may not have sourced: the plugin floor, and never macOS's install-dialog stub.
jsonu_python_ok() {
  _JP_PATH=$(command -v "$1" 2>/dev/null) || return 1
  # shellcheck disable=SC3013  # -ef: dash, bash, busybox, ksh, zsh (POSIX.1-2024)
  if [ "$_JP_PATH" -ef /usr/bin/python3 ] &&
     [ "$(uname -s 2>/dev/null || /usr/bin/uname -s 2>/dev/null)" = Darwin ]; then
    _JP_DEV=$(xcode-select -p 2>/dev/null) || return 1
    [ -x "$_JP_DEV/usr/bin/python3" ] || return 1
    # shellcheck disable=SC3013
    ! [ "$_JP_DEV/usr/bin/python3" -ef /usr/bin/python3 ] || return 1
  fi
  "$_JP_PATH" -c 'import sys; sys.exit(sys.version_info < (3,9))' >/dev/null 2>&1
}

# Prints the checked path, so later calls run the interpreter that passed the check.
jsonu_python() {
  if [ -n "${RAT_PYTHON:-}" ]; then
    jsonu_python_ok "$RAT_PYTHON" || return 1
    printf '%s' "$_JP_PATH"
    return 0
  fi
  for _JP_BIN in python3 python python3.14 python3.13 python3.12 python3.11 python3.10 python3.9; do
    jsonu_python_ok "$_JP_BIN" || continue
    printf '%s' "$_JP_PATH"
    return 0
  done
  return 1
}

jsonu_detect_parser() {
  JSONU_PARSER_MODE='sed'
  JSONU_PY_BIN=""
  # Probe Python only when it can matter: no jq, or the Python parser forced. With jq this
  # saves an interpreter start on every hook call.
  if ! command -v jq >/dev/null 2>&1 || [ "${RTL_FORCE_PYTHON_PARSER:-0}" = 1 ]; then
    JSONU_PY_BIN=$(jsonu_python) || JSONU_PY_BIN=""
  fi
  if command -v jq >/dev/null 2>&1; then
    JSONU_PARSER_MODE=jq
  elif [ -n "$JSONU_PY_BIN" ]; then
    JSONU_PARSER_MODE=python
  fi
  if [ "${RTL_FORCE_JSON_FALLBACK:-0}" = 1 ]; then
    JSONU_PARSER_MODE='sed'
    JSONU_PY_BIN=""
  elif [ "${RTL_FORCE_PYTHON_PARSER:-0}" = 1 ] && [ -n "$JSONU_PY_BIN" ]; then
    JSONU_PARSER_MODE=python
  fi
}

jsonu_path_to_jq_query() {
  JSONU_PATH="$1"
  JSONU_QUERY=''
  while :; do
    JSONU_SEGMENT=${JSONU_PATH%%.*}
    JSONU_QUERY="$JSONU_QUERY.\"$JSONU_SEGMENT\""
    if [ "$JSONU_PATH" = "$JSONU_SEGMENT" ]; then
      break
    fi
    JSONU_PATH=${JSONU_PATH#*.}
  done
  printf '%s' "$JSONU_QUERY"
}

# Read a tool parameter from a Claude Code hook stdin payload.
# Claude Code nests tool parameters under `.tool_input` (e.g. Edit's file_path,
# Bash's command, Skill's skill arg); session-level fields (cwd, session_id,
# hook_event_name, tool_name) sit at the root. We look inside `tool_input` FIRST,
# then fall back to the root, so legacy/flat test payloads work too. A tool
# parameter can share a session field's name, so read session fields with
# jsonu_get_root_string instead.
jsonu_get_input_string() {
  JSONU_INPUT="$1"
  JSONU_KEY="$2"

  case "$JSONU_PARSER_MODE" in
    jq)
      # Index tool_input only when it is an object; otherwise (absent or a
      # non-object) fall back to the root key. Guarding the type avoids a jq
      # error when tool_input is a scalar, matching the python branch.
      printf '%s' "$JSONU_INPUT" | jq -r --arg key "$JSONU_KEY" \
        '(if (.tool_input | type) == "object" then (.tool_input[$key] | strings) else empty end) // (.[$key] | strings) // empty' 2>/dev/null
      ;;
    python)
      printf '%s' "$JSONU_INPUT" | "$JSONU_PY_BIN" -c '
import json
import sys

key = sys.argv[1]
try:
    payload = json.load(sys.stdin)
except Exception:
    sys.exit(0)
ti = payload.get("tool_input")
if isinstance(ti, dict) and isinstance(ti.get(key), str):
    sys.stdout.write(ti[key])
elif isinstance(payload.get(key), str):
    sys.stdout.write(payload[key])
' "$JSONU_KEY" 2>/dev/null
      ;;
    *)
      # Last-resort fallback when jq/python are unavailable. The whole-string
      # scan matches the key wherever it sits, so nested tool_input values are
      # already covered.
      printf '%s' "$JSONU_INPUT" | sed -n "s/.*\"$JSONU_KEY\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" | head -n 1
      ;;
  esac
}

# Batch Python-backed state reads. Values are escaped data, never evaluated as shell.
jsonu_cache_file() {
  JSONU_CACHE_FILE=""
  [ "${JSONU_PARSER_MODE:-}" = python ] && [ -f "$1" ] || return 0
  JSONU_CACHE_DATA=$("$JSONU_PY_BIN" - "$1" <<'PYCACHE'
import json,sys
try:
    with open(sys.argv[1], "r", encoding="utf-8") as fh:
        data = json.load(fh)
except (OSError, ValueError):
    data = {}
def esc(val):
    return val.replace('\\', '\\\\').replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')
def emit(path, kind, val):
    print('.'.join(path) + '\t' + kind + '\t' + esc(val))
def flatten(node, path):
    if isinstance(node, dict):
        if path:
            emit(path, 'string', json.dumps(node, separators=(',', ':')))
        for key, value in node.items():
            flatten(value, path + [key])
    elif isinstance(node, list):
        if path:
            emit(path, 'string', json.dumps(node, separators=(',', ':')))
    elif isinstance(node, bool):
        val = 'true' if node else 'false'
        emit(path, 'bool', val)
        emit(path, 'string', val)
    elif isinstance(node, int):
        val = str(node)
        emit(path, 'num', val)
        emit(path, 'string', val)
    elif isinstance(node, float):
        if node == int(node):
            emit(path, 'num', str(int(node)))
        emit(path, 'string', str(node))
    elif isinstance(node, str):
        emit(path, 'string', node)
flatten(data, [])
PYCACHE
) || return 0
  JSONU_CACHE_FILE="$1"
}

jsonu_cached_value() {
  _JCV=$(printf '%s\n' "$JSONU_CACHE_DATA" | awk -F '\t' -v key="$1" -v kind="$2" '$1==key && $2==kind {sub(/^[^\t]*\t[^\t]*\t/,"");print;exit}')
  printf '%b' "$_JCV"
}

jsonu_get_file_path_string() {
  if [ "${JSONU_CACHE_FILE:-}" = "$1" ]; then
    jsonu_cached_value "$2" string
    return 0
  fi
  JSONU_FILE="$1"
  JSONU_KEY_PATH="$2"

  if [ ! -f "$JSONU_FILE" ]; then
    printf ''
    return 0
  fi

  case "$JSONU_PARSER_MODE" in
    jq)
      JSONU_JQ_QUERY=$(jsonu_path_to_jq_query "$JSONU_KEY_PATH")
      jq -r "($JSONU_JQ_QUERY) as \$v | if \$v == null then \"\" else (\$v|tostring) end" "$JSONU_FILE" 2>/dev/null | head -n 1
      ;;
    python)
      "$JSONU_PY_BIN" - "$JSONU_FILE" "$JSONU_KEY_PATH" 2>/dev/null <<'PY'
import json
import sys

state_file = sys.argv[1]
path = sys.argv[2].split(".")

try:
    with open(state_file, "r", encoding="utf-8") as f:
        node = json.load(f)
    for key in path:
        if not isinstance(node, dict) or key not in node:
            print("")
            raise SystemExit(0)
        node = node[key]
    if node is None:
        print("")
    elif isinstance(node, bool):
        print("true" if node else "false")
    elif isinstance(node, (list, dict)):
        print(json.dumps(node, separators=(",", ":")))
    else:
        print(str(node))
except Exception:
    print("")
PY
      ;;
    *)
      # Last-resort fallback when jq/python are unavailable.
      # Fail-closed for nested paths: sed can only reliably handle single-level keys.
      case "$JSONU_KEY_PATH" in
        *.*)
          printf ''
          return 0
          ;;
      esac
      JSONU_LEAF_KEY=${JSONU_KEY_PATH##*.}
      sed -n "s/.*\"$JSONU_LEAF_KEY\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$JSONU_FILE" | head -n 1
      ;;
  esac
}

jsonu_get_file_path_bool() {
  if [ "${JSONU_CACHE_FILE:-}" = "$1" ]; then
    jsonu_cached_value "$2" bool
    return 0
  fi
  JSONU_FILE="$1"
  JSONU_KEY_PATH="$2"

  if [ ! -f "$JSONU_FILE" ]; then
    printf ''
    return 0
  fi

  case "$JSONU_PARSER_MODE" in
    jq)
      JSONU_JQ_QUERY=$(jsonu_path_to_jq_query "$JSONU_KEY_PATH")
      jq -r "($JSONU_JQ_QUERY) as \$v | if (\$v|type)==\"boolean\" then (if \$v then \"true\" else \"false\" end) else \"\" end" "$JSONU_FILE" 2>/dev/null | head -n 1
      ;;
    python)
      "$JSONU_PY_BIN" - "$JSONU_FILE" "$JSONU_KEY_PATH" 2>/dev/null <<'PY'
import json
import sys

state_file = sys.argv[1]
path = sys.argv[2].split(".")

try:
    with open(state_file, "r", encoding="utf-8") as f:
        node = json.load(f)
    for key in path:
        if not isinstance(node, dict) or key not in node:
            print("")
            raise SystemExit(0)
        node = node[key]
    if isinstance(node, bool):
        print("true" if node else "false")
    else:
        print("")
except Exception:
    print("")
PY
      ;;
    *)
      # Last-resort fallback when jq/python are unavailable.
      # Fail-closed for nested paths: sed can only reliably handle single-level keys.
      case "$JSONU_KEY_PATH" in
        *.*)
          printf ''
          return 0
          ;;
      esac
      # Two-pass approach for POSIX BRE compatibility (avoids GNU sed \| extension).
      JSONU_LEAF_KEY=${JSONU_KEY_PATH##*.}
      JSONU_BOOL_VAL=$(sed -n "s/.*\"$JSONU_LEAF_KEY\"[[:space:]]*:[[:space:]]*true.*/true/p" "$JSONU_FILE" | head -n 1)
      [ -z "$JSONU_BOOL_VAL" ] && JSONU_BOOL_VAL=$(sed -n "s/.*\"$JSONU_LEAF_KEY\"[[:space:]]*:[[:space:]]*false.*/false/p" "$JSONU_FILE" | head -n 1)
      printf '%s' "$JSONU_BOOL_VAL"
      ;;
  esac
}

jsonu_get_file_path_num() {
  if [ "${JSONU_CACHE_FILE:-}" = "$1" ]; then
    jsonu_cached_value "$2" num
    return 0
  fi
  JSONU_FILE="$1"
  JSONU_KEY_PATH="$2"

  if [ ! -f "$JSONU_FILE" ]; then
    printf ''
    return 0
  fi

  case "$JSONU_PARSER_MODE" in
    jq)
      JSONU_JQ_QUERY=$(jsonu_path_to_jq_query "$JSONU_KEY_PATH")
      jq -r "($JSONU_JQ_QUERY // null) as \$v | if (\$v|type)==\"number\" then (if \$v == (\$v|floor) then (\$v|tostring) else \"\" end) else \"\" end" "$JSONU_FILE" 2>/dev/null | head -n 1
      ;;
    python)
      "$JSONU_PY_BIN" - "$JSONU_FILE" "$JSONU_KEY_PATH" 2>/dev/null <<'PY'
import json
import sys

state_file = sys.argv[1]
path = sys.argv[2].split(".")

try:
    with open(state_file, "r", encoding="utf-8") as f:
        node = json.load(f)
    for key in path:
        if not isinstance(node, dict) or key not in node:
            print("")
            raise SystemExit(0)
        node = node[key]
    if isinstance(node, bool):
        print("")
    elif isinstance(node, int):
        print(str(node))
    elif isinstance(node, float):
        if node == int(node):
            print(str(int(node)))
        else:
            print("")
    else:
        print("")
except Exception:
    print("")
PY
      ;;
    *)
      # Last-resort fallback when jq/python are unavailable.
      # Fail-closed for nested paths: sed can only reliably handle single-level keys.
      case "$JSONU_KEY_PATH" in
        *.*)
          printf ''
          return 0
          ;;
      esac
      JSONU_LEAF_KEY=${JSONU_KEY_PATH##*.}
      sed -n "s/.*\"$JSONU_LEAF_KEY\"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p" "$JSONU_FILE" | head -n 1
      ;;
  esac
}

# Print a top-level string field of a hook input. Unlike jsonu_get_input_string it
# never reads tool_input, whose fields can share a name with the root's: the Agent
# tool's full input schema has a cwd of its own (the directory to run the agent in).
# The sed fallback drops everything from "tool_input" on: Claude Code writes the session
# fields first, and a field the root lacks (agent_id on the main thread) must not be
# found in tool_input or tool_response instead.
# Usage: CWD=$(jsonu_get_root_string "$INPUT" "cwd")
jsonu_get_root_string() {
  case "$JSONU_PARSER_MODE" in
    jq)
      printf '%s' "$1" | jq -r --arg key "$2" '.[$key] | strings' 2>/dev/null
      ;;
    python)
      printf '%s' "$1" | "$JSONU_PY_BIN" -c '
import json
import sys

try:
    payload = json.load(sys.stdin)
except Exception:
    sys.exit(0)
value = payload.get(sys.argv[1]) if isinstance(payload, dict) else None
if isinstance(value, str):
    sys.stdout.write(value)
' "$2" 2>/dev/null
      ;;
    *)
      printf '%s' "$1" | tr '\n' ' ' | sed 's/"tool_input"[[:space:]]*:.*//' | \
        sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" | head -n 1
      ;;
  esac
}

# Print the session id of a hook input: its root session_id field (never tool_input's),
# else CLAUDE_CODE_SESSION_ID (which Claude Code exports to command hooks), else the
# legacy CLAUDE_SESSION_ID. Anything but a plain token prints nothing: at most 128
# ASCII letters, digits, '.', '_' and '-'. The letters are spelled out because in a
# UTF-8 locale bash's A-Z and a-z ranges also match letters such as é.
# Usage: SID=$(jsonu_session_id "$INPUT")
jsonu_session_id() {
  _JSI=$(jsonu_get_root_string "$1" "session_id")
  [ -n "$_JSI" ] || _JSI=${CLAUDE_CODE_SESSION_ID:-${CLAUDE_SESSION_ID:-}}
  case "$_JSI" in
    *[!0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._-]*) _JSI="" ;;
  esac
  [ "${#_JSI}" -le 128 ] || _JSI=""
  printf '%s' "$_JSI"
}


# Decode an Agent or Codex V1/V2 spawn_agent hook without mixing their schemas.
# Native events require explicit tool identity, session/call correlation and a
# namespaced role or an explicit Codex V2 role-body handoff inside tool_input.
# A native completion must carry the actual JSON-text success result.
# Legacy Agent/flat fixtures retain their old route.
# Outputs SPAWN_MODE, SPAWN_ROLE (short name), SPAWN_MESSAGE, SPAWN_CALL_ID
# SPAWN_API, SPAWN_REQUEST_TASK, SPAWN_AGENT_ID, SPAWN_TASK_NAME and
# SPAWN_HANDOFF_AUDIT (optional JSON fields for the requested handoff).
# Returns nonzero for unrelated or invalid events.
# These output variables are consumed by the two hooks that source this file.
# shellcheck disable=SC2034
jsonu_spawn_event() {
  SPAWN_MODE=""
  SPAWN_ROLE=""
  SPAWN_MESSAGE=""
  SPAWN_CALL_ID=""
  SPAWN_API=""
  SPAWN_REQUEST_TASK=""
  SPAWN_AGENT_ID=""
  SPAWN_TASK_NAME=""
  SPAWN_HANDOFF_AUDIT=""
  _JSE_TOOL=$(jsonu_get_root_string "$1" "tool_name")
  case "$_JSE_TOOL" in
    spawn_agent|collaborationspawn_agent)
      [ "$JSONU_PARSER_MODE" != sed ] || return 1
      _JSE_PY=$(jsonu_python) || return 1
      _JSE_DATA=$(printf '%s' "$1" | "$_JSE_PY" -c '
import hashlib
import json
import os
import re
import sys
import uuid
from pathlib import Path


def role_body_handoff(message, requested_task, roles_dir):
    message = message.replace("\r\n", "\n")
    header, newline, handoff = message.partition("\n")
    match = re.fullmatch(r"RAT-ROLE: rtl-agent-team:([a-z0-9][a-z0-9-]*)", header)
    if not newline or not match:
        raise ValueError("missing RAT role header")
    role = match[1]
    task_prefix = "rat_" + role.replace("-", "_")
    if not re.fullmatch(task_prefix + r"(?:__[a-z0-9]+(?:_[a-z0-9]+)*)?", requested_task):
        raise ValueError("RAT task name does not match the requested role")
    source = (roles_dir / (role + ".md")).read_text(encoding="utf-8")
    _, boundary, body = source.partition("\n---\n")
    body = body.strip("\n")
    if not source.startswith("---\n") or not boundary or not body:
        raise ValueError("missing installed RAT role body")
    prefix = body + "\n\nRAT-TASK:\n"
    if not handoff.startswith(prefix) or not handoff[len(prefix):].strip():
        raise ValueError("RAT handoff requires the installed role body and a task")
    fields = {"requested_role_body_sha256": hashlib.sha256(body.encode()).hexdigest(),
              "requested_message_sha256": hashlib.sha256(message.encode()).hexdigest()}
    return "rtl-agent-team:" + role, "," + json.dumps(fields)[1:-1]

try:
    event = json.load(sys.stdin)
    if event["tool_name"] not in ("spawn_agent", "collaborationspawn_agent") or event["hook_event_name"] != sys.argv[1]:
        sys.exit(1)
    session = event["session_id"]
    call = event["tool_use_id"]
    tool = event["tool_input"]
    message = tool["message"]
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}", session) or session.endswith("."):
        sys.exit(1)
    if not isinstance(call, str) or not re.fullmatch(r"[\x21-\x7e]{1,256}", call):
        sys.exit(1)
    if not isinstance(message, str):
        sys.exit(1)
    api = "v2" if "task_name" in tool else "v1"
    requested_task = ""
    if api == "v2":
        requested_task = tool["task_name"]
        if (not isinstance(requested_task, str)
                or not re.fullmatch(r"rat_[a-z0-9_]+", requested_task)
                or requested_task == "root" or tool.get("fork_context") is not None):
            sys.exit(1)
    handoff_audit = ""
    if api == "v2" and "agent_type" not in tool:
        if message.startswith("gAAAA"):
            if os.environ.get("RAT_ALLOW_OPAQUE_V2") != "1":
                sys.exit(1)
            role = "rtl-agent-team:opaque-v2"
            handoff_audit = "," + json.dumps({
                "handoff_mode": "opaque-v2",
                "role_identity": "UNVERIFIED",
                "requested_message_sha256": hashlib.sha256(message.encode()).hexdigest(),
            })[1:-1]
        else:
            role, handoff_audit = role_body_handoff(message, requested_task, Path(sys.argv[2]))
    else:
        role = tool["agent_type"]
        if not isinstance(role, str) or not re.fullmatch(r"rtl-agent-team:[a-z0-9][a-z0-9-]*", role):
            sys.exit(1)
    agent_id = ""
    task_name = ""
    if sys.argv[1] == "PostToolUse":
        response = json.loads(event["tool_response"])
        if not isinstance(response, dict) or "error" in response:
            sys.exit(1)
        if api == "v2":
            task_name = response["task_name"]
            if ("agent_id" in response or not isinstance(task_name, str)
                    or not re.fullmatch(r"/root(?:/[a-z0-9_]+)+", task_name)
                    or "root" in task_name.split("/")[2:]
                    or task_name.rsplit("/", 1)[-1] != requested_task):
                sys.exit(1)
        else:
            agent_id = response["agent_id"]
            if ("task_name" in response or not isinstance(agent_id, str)
                    or str(uuid.UUID(agent_id)) != agent_id.lower()):
                sys.exit(1)
    print(json.dumps({"role": role, "message": message, "call": call,
                      "api": api, "requested_task": requested_task,
                      "agent_id": agent_id, "task_name": task_name,
                      "handoff_audit": handoff_audit}))
except (OSError, KeyError, TypeError, ValueError, AttributeError):
    sys.exit(1)
' "$2" "$SCRIPT_DIR/../agents" 2>/dev/null) || return 1
      _JSE_ROLE=$(jsonu_get_root_string "$_JSE_DATA" "role")
      SPAWN_MESSAGE=$(jsonu_get_root_string "$_JSE_DATA" "message")
      SPAWN_CALL_ID=$(jsonu_get_root_string "$_JSE_DATA" "call")
      SPAWN_API=$(jsonu_get_root_string "$_JSE_DATA" "api")
      SPAWN_REQUEST_TASK=$(jsonu_get_root_string "$_JSE_DATA" "requested_task")
      SPAWN_AGENT_ID=$(jsonu_get_root_string "$_JSE_DATA" "agent_id")
      SPAWN_TASK_NAME=$(jsonu_get_root_string "$_JSE_DATA" "task_name")
      SPAWN_HANDOFF_AUDIT=$(jsonu_get_root_string "$_JSE_DATA" "handoff_audit")
      SPAWN_MODE="native-spawn"
      ;;
    Agent|"")
      _JSE_ROLE=$(jsonu_get_input_string "$1" "subagent_type")
      SPAWN_MESSAGE=$(jsonu_get_input_string "$1" "prompt")
      ;;
    *) return 1 ;;
  esac
  case "$_JSE_ROLE" in
    rtl-agent-team:*) SPAWN_ROLE="${_JSE_ROLE#rtl-agent-team:}" ;;
    *) return 1 ;;
  esac
  [ -n "$SPAWN_ROLE" ]
}
