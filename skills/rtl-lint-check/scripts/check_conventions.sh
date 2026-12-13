#!/usr/bin/env bash
# RTL Naming Convention Checker
# Supplements configured EDA lint with RAT fallback style and declaration-order checks.
# Usage: bash check_conventions.sh <file_or_directory>
#
# Exit codes: 0 = applicable scan PASS, 1 = violations, 2 = invalid input/configuration

set -euo pipefail

TARGET="${1:-.}"
VIOLATIONS=0
REPORT=""

# Resolve the policy from the target's project, never from an unrelated CWD.
# Only an explicitly selected, readable project document replaces RAT style.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../../../hooks/lib/python-util.sh"
ROOT="${RAT_PROJECT_ROOT:-}"
CONFIG_TARGET="$TARGET"
case "$(uname -s)" in
  MINGW*|MSYS*)
    CONFIG_TARGET=$(cygpath -am "$TARGET") || exit 2
    if [[ -n "$ROOT" ]]; then ROOT=$(cygpath -am "$ROOT") || exit 2; fi
    if [[ -n "${RAT_PYTHON:-}" && "$RAT_PYTHON" == *[\\/]* ]]; then
      RAT_PYTHON=$(cygpath -au "$RAT_PYTHON") || exit 2
    fi
    ;;
esac
PYTHON=$(rat_select_python) || exit 2
# Keep the validated canonical manifest and grep output in one private workspace.
WORK_DIR=$(mktemp -d) || exit 2
trap 'rm -rf -- "$WORK_DIR"' EXIT
MANIFEST="$WORK_DIR/sources"
MATCHES="$WORK_DIR/matches"
MSYS2_ARG_CONV_EXCL='*' "$PYTHON" -I - "$CONFIG_TARGET" "$ROOT" > "$MANIFEST" <<'PY' || exit 2
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import sys


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate rat_config.json key: {key}")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError(f"nonstandard JSON constant: {value}")


def present(path):
    # Unlike exists()/is_file(), do not suppress permission or I/O errors.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def nearest_config(start, limit=None):
    for candidate in (start, *start.parents):
        if present(candidate / "rat_config.json"):
            return candidate
        if candidate == limit:
            break
    return None


def resolve_target():
    lexical = Path(sys.argv[1]).absolute()
    target = lexical.resolve(strict=True)
    mode = target.stat().st_mode
    directory = stat.S_ISDIR(mode)
    if not directory and not stat.S_ISREG(mode):
        raise ValueError("target must be a regular file or directory")
    start = target if directory else target.parent
    root = Path(sys.argv[2]).resolve(strict=True) if sys.argv[2] else None
    if root is not None:
        if not root.is_dir():
            raise ValueError("RAT_PROJECT_ROOT is not a directory")
        target.relative_to(root)
    owner = nearest_config(start, root)
    if root is not None and owner is not None and owner != root:
        raise ValueError("conflicting project roots; check one project at a time")
    if root is None:
        root = owner
        # When entering through an alias, respect any project at the origin too.
        # Compare with the canonical parent to detect links/junctions independently
        # of aliases higher up the path (e.g. /tmp on macOS).
        for component in (lexical, *lexical.parents):
            if component == component.parent or component.name == "..":
                continue
            parent = component.parent.resolve(strict=True)
            if component.resolve(strict=True) != parent / component.name:
                origin = nearest_config(parent)
                if origin is not None:
                    target.relative_to(origin)
                    if root != origin:
                        raise ValueError("conflicting project roots through target alias")
    return target, directory, root


def resolve_style(root):
    if root is None:
        return ""
    config = root / "rat_config.json"
    if not present(config):
        return ""
    if config.is_symlink() or not config.is_file():
        raise ValueError("rat_config.json must be a regular non-symlink file")
    data = json.loads(config.read_text(encoding="utf-8-sig"),
                      object_pairs_hook=unique_object, parse_constant=reject_constant)
    if not isinstance(data, dict) or not isinstance(data.get("project", {}), dict):
        raise ValueError("rat_config.json and project must be objects")
    project = data.get("project", {})
    if "rtl_style" not in project:
        return ""
    name = project["rtl_style"]
    if (not isinstance(name, str) or not name.strip() or
            any(ord(ch) < 32 or ord(ch) == 127 for ch in name) or
            "\\" in name or PureWindowsPath(name).drive or Path(name).is_absolute() or
            ".." in Path(name).parts):
        raise ValueError("project.rtl_style must be a project-relative document path")
    doc = (root / name).resolve(strict=True)
    doc.relative_to(root)
    if not doc.is_file() or not doc.read_text(encoding="utf-8-sig").strip():
        raise ValueError("project.rtl_style must be a readable nonempty document")
    return name


def sources(target, directory, root):
    boundary = root or (target if directory else target.parent)

    def checked_file(path):
        resolved = path.resolve(strict=True)
        resolved.relative_to(boundary)
        if not stat.S_ISREG(resolved.stat().st_mode):
            raise ValueError(f"not a regular RTL file: {path}")
        if nearest_config(resolved.parent, boundary) not in (None, root):
            raise ValueError(f"RTL file belongs to another project: {path}")
        with resolved.open("rb"):
            pass  # Check readability before any scan; grep errors are checked too.
        return resolved

    if not directory:
        return [checked_file(target)]
    pending = [target]
    files = set()
    while pending:
        folder = pending.pop()
        if present(folder / "rat_config.json") and folder != root:
            raise ValueError("nested rat_config.json; check each project separately")
        for entry in folder.iterdir():  # Iteration/stat errors must propagate.
            rtl = entry.suffix in (".sv", ".v")
            mode = entry.stat().st_mode
            if stat.S_ISDIR(mode):
                if rtl:
                    raise ValueError(f"not a regular RTL file: {entry}")
                if entry.is_symlink() or entry.resolve(strict=True) != entry:
                    raise ValueError(f"linked directory in scan; select its canonical target explicitly: {entry}")
                pending.append(entry)
            elif rtl:
                files.add(checked_file(entry))
    if not files:
        raise ValueError("no RTL source files in target directory")
    return sorted(files)


try:
    target, directory, root = resolve_target()
    style = resolve_style(root)
    files = sources(target, directory, root)
    # One manifest, not two traversals. NUL delimiters preserve whitespace/newlines.
    # Forward-slash absolute paths work with native Python and Git Bash on Windows.
    for item in (style, *(path.as_posix() for path in files)):
        sys.stdout.buffer.write(os.fsencode(item) + b"\0")
except (OSError, RuntimeError, ValueError) as exc:
    print(f"ERROR: rat_config.json / project.rtl_style / RTL scan: {exc}", file=sys.stderr)
    sys.exit(2)
PY

exec 3< "$MANIFEST"
IFS= read -r -d '' STYLE <&3 || exit 2

# grep status 1 means no match; any other nonzero status is a scan error.
scan_matches() {
  local status=0
  grep -anE -- "$1" "$2" > "$MATCHES" || status=$?
  if (( status > 1 )); then
    printf 'ERROR: cannot scan %s\n' "$2" >&2
    exit 2
  fi
}

# SystemVerilog reserved words that can lead a `<word> <word> (` line without
# being a module instantiation. Used by Rule 5.
SV_KEYWORDS='if|else|for|foreach|while|repeat|forever|do|case|casex|casez|randcase|endcase'
SV_KEYWORDS+='|always|always_ff|always_comb|always_latch|assign|deassign|initial|final'
SV_KEYWORDS+='|function|task|module|macromodule|generate|endgenerate|begin|end'
SV_KEYWORDS+='|assert|assume|cover|restrict|expect|unique|unique0|priority'
SV_KEYWORDS+='|interface|modport|class|package|program|checker|property|sequence'
SV_KEYWORDS+='|covergroup|coverpoint|cross|clocking|constraint|import|export'
SV_KEYWORDS+='|typedef|enum|struct|union|packed|return|break|continue|wait|disable'
SV_KEYWORDS+='|fork|join|bind|defparam|localparam|parameter|input|output|inout'
SV_KEYWORDS+='|ref|const|static|automatic|virtual|extern|pure|local|protected'
SV_KEYWORDS+='|rand|randc|new|super|this|posedge|negedge|edge|force|release'
SV_KEYWORDS+='|with|inside|dist|solve|before|matches|tagged|void|null|logic|wire|reg'

add_violation() {
  local file="$1" line="$2" rule="$3" msg="$4"
  REPORT+="  CONVENTION  ${file}:${line}  ${rule}  ${msg}"$'\n'
  VIOLATIONS=$((VIOLATIONS + 1))
}

check_file() {
  local file="$1"

  if [[ -z "$STYLE" ]]; then
    # Rule 1: No reg/wire — must use logic
    scan_matches '^\s*(reg|wire)\b' "$file"
    while IFS=: read -r lineno content; do
      add_violation "$file" "$lineno" "NO_REG_WIRE" "Use 'logic' instead: $content"
    done < "$MATCHES"

    # Rule 2: Port suffix _i/_o — should use i_/o_ prefix
    scan_matches '\b\w+_(i|o)\b\s*[,;)]' "$file"
    while IFS=: read -r lineno content; do
      add_violation "$file" "$lineno" "PORT_SUFFIX" "Use i_/o_ prefix instead of _i/_o suffix: $content"
    done < "$MATCHES"

    # Rule 3: Clock naming — should be clk (single) or {domain}_clk (multiple)
    # Note: bare 'clk' is VALID for single-domain designs per CLAUDE.md
    scan_matches '\b(clk_i|clk_o)\b\s*[,;)]' "$file"
    while IFS=: read -r lineno content; do
      add_violation "$file" "$lineno" "CLOCK_NAME" "Use clk (single domain) or {domain}_clk format (e.g., sys_clk): $content"
    done < "$MATCHES"

    # Rule 4: Reset naming — should be rst_n (single) or {domain}_rst_n (multiple)
    # Note: bare 'rst_n' is VALID for single-domain designs per CLAUDE.md
    scan_matches '\b(rst_ni)\b\s*[,;)]' "$file"
    while IFS=: read -r lineno content; do
      add_violation "$file" "$lineno" "RESET_NAME" "Use rst_n (single domain) or {domain}_rst_n format (e.g., sys_rst_n): $content"
    done < "$MATCHES"

    # Rule 5: Instance prefix u_ — flag instances without it
    #
    # `<word> <word> (` also matches plenty of non-instantiations. Filtering only
    # on the FIRST token is not enough: `unique case (state_q)` leads with a
    # qualifier, so the old first-token-only filter reported an instance named
    # 'case' on every FSM, and `interface`/`modport` were missing from the list
    # entirely. Reject the line when either token is a reserved word.
    scan_matches '^\s*\w+\s+(#[[:space:]]*\(.*\)[[:space:]]*)?\w+\s*\(' "$file"
    while IFS=: read -r lineno content; do
      # Flatten parentheses so a parameter override with nested parens
      # (`sub_block #(.W(8)) u_x (...)`) collapses to `sub_block # u_x`. Deleting
      # the innermost pair repeatedly terminates because each pass removes one
      # nesting level.
      flat="$content"
      while [[ "$flat" == *"("*")"* ]]; do
        next=$(printf '%s' "$flat" | sed -E 's/\([^()]*\)//g')
        [[ "$next" == "$flat" ]] && break
        flat="$next"
      done
      # Disable pathname expansion while tokenizing flattened RTL line.
      set -f
      # shellcheck disable=SC2086
      set -- $flat
      set +f
      tok1="${1:-}"
      inst_name="${2:-}"
      [[ "$inst_name" == "#" ]] && inst_name="${3:-}"
      if [[ "$tok1" =~ ^(${SV_KEYWORDS})$ || "$inst_name" =~ ^(${SV_KEYWORDS})$ ]]; then
        continue
      fi
      if [[ -n "$inst_name" && "$inst_name" =~ ^[A-Za-z_][A-Za-z0-9_]*$ \
            && ! "$inst_name" =~ ^u_ && ! "$inst_name" =~ ^gen_ ]]; then
        add_violation "$file" "$lineno" "INSTANCE_PREFIX" "Instance '$inst_name' missing u_ prefix: $content"
      fi
    done < "$MATCHES"

    # Rule 6: Generate prefix gen_
    scan_matches '^\s*\w+\s*:\s*(for|if)\b' "$file"
    while IFS=: read -r lineno content; do
      gen_label=$(echo "$content" | grep -oE '\b\w+\s*:' | head -1 | tr -d ':' | xargs)
      if [[ -n "$gen_label" && ! "$gen_label" =~ ^gen_ ]]; then
        add_violation "$file" "$lineno" "GENERATE_PREFIX" "Generate block '$gen_label' missing gen_ prefix: $content"
      fi
    done < "$MATCHES"

  fi

  # Rule 7: Declaration order — module-level declarations must precede logic blocks
  # IEEE 1800 §12.5: identifiers must be declared before first use
  # Xcelium (xmvlog) strictly enforces sequential declaration visibility
  # Heuristic: flags logic/typedef/localparam at <=4 spaces indent after first assign/always
  # Known limitations: per-file (not per-module) scan; always_latch not checked (forbidden by convention)
  local first_logic_block=""
  scan_matches '^\s{0,4}(assign\b|always_ff\b|always_comb\b)' "$file"
  IFS=: read -r first_logic_block _ < "$MATCHES" || true

  if [[ -n "$first_logic_block" ]]; then
    scan_matches '^\s{0,4}(logic|typedef|localparam)\b' "$file"
    while IFS=: read -r lineno content; do
      if [[ "$lineno" -gt "$first_logic_block" ]]; then
        add_violation "$file" "$lineno" "DECL_ORDER" "Declaration after logic block — forward reference risk (IEEE 1800 §12.5): $content"
      fi
    done < "$MATCHES"
  fi
}

# Scan exactly the validated manifest. Count files actually checked.
FILES_CHECKED=0
while IFS= read -r -d '' file <&3; do
  if [[ ! -f "$file" || ! -r "$file" ]]; then
    printf 'ERROR: unreadable or nonregular RTL file: %s\n' "$file" >&2
    exit 2
  fi
  check_file "$file"
  FILES_CHECKED=$((FILES_CHECKED + 1))
done
exec 3<&-

# Report
echo "=== Convention Check Report ==="
if [[ -n "$STYLE" ]]; then
  printf 'Style: %s (project style NOT CHECKED; use project rules and configured lint)\n' "$STYLE"
else
  echo "Style: RAT default"
fi
echo "Files checked: $FILES_CHECKED"
echo "Violations: $VIOLATIONS"
echo ""

if [[ $VIOLATIONS -gt 0 ]]; then
  echo "$REPORT"
  echo "VERDICT: FAIL ($VIOLATIONS convention violations)"
  exit 1
else
  if [[ -n "$STYLE" ]]; then
    echo "VERDICT: PASS (declaration-order scan only; no project style verdict)"
  else
    echo "VERDICT: PASS (no convention violations)"
  fi
  exit 0
fi
