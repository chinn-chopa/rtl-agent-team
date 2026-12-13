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
STYLE=$(MSYS2_ARG_CONV_EXCL='*' "$PYTHON" -I - "$CONFIG_TARGET" "$ROOT" <<'PY'
import json
from pathlib import Path, PureWindowsPath
import sys


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate rat_config.json key: {key}")
        result[key] = value
    return result


def present(path):
    return path.exists() or path.is_symlink()


def resolve_style():
    target = Path(sys.argv[1]).resolve(strict=True)
    if not (target.is_file() or target.is_dir()):
        raise ValueError("target must be a regular file or directory")
    start = target if target.is_dir() else target.parent
    root = Path(sys.argv[2]).resolve(strict=True) if sys.argv[2] else None
    if root is not None:
        if not root.is_dir():
            raise ValueError("RAT_PROJECT_ROOT is not a directory")
        target.relative_to(root)
    for candidate in (start, *start.parents):
        if present(candidate / "rat_config.json"):
            if root is not None and candidate != root:
                raise ValueError("conflicting project roots; check one project at a time")
            root = candidate
            break
        if candidate == root:
            break
    if target.is_dir():
        # A single invocation may not apply one project's policy to another.
        for config in target.rglob("rat_config.json"):
            if root is None or config.parent != root:
                raise ValueError("nested rat_config.json; check each project separately")
    if root is None:
        return ""
    config = root / "rat_config.json"
    if not present(config):
        return ""
    if config.is_symlink() or not config.is_file():
        raise ValueError("rat_config.json must be a regular non-symlink file")
    data = json.loads(config.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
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


try:
    print(resolve_style())
except (OSError, RuntimeError, ValueError) as exc:
    print(f"ERROR: rat_config.json / project.rtl_style: {exc}", file=sys.stderr)
    sys.exit(2)
PY
) || exit 2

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
    while IFS=: read -r lineno content; do
      add_violation "$file" "$lineno" "NO_REG_WIRE" "Use 'logic' instead: $content"
    done < <(grep -nE '^\s*(reg|wire)\b' "$file" 2>/dev/null || true)

    # Rule 2: Port suffix _i/_o — should use i_/o_ prefix
    while IFS=: read -r lineno content; do
      add_violation "$file" "$lineno" "PORT_SUFFIX" "Use i_/o_ prefix instead of _i/_o suffix: $content"
    done < <(grep -nE '\b\w+_(i|o)\b\s*[,;)]' "$file" 2>/dev/null || true)

    # Rule 3: Clock naming — should be clk (single) or {domain}_clk (multiple)
    # Note: bare 'clk' is VALID for single-domain designs per CLAUDE.md
    while IFS=: read -r lineno content; do
      add_violation "$file" "$lineno" "CLOCK_NAME" "Use clk (single domain) or {domain}_clk format (e.g., sys_clk): $content"
    done < <(grep -nE '\b(clk_i|clk_o)\b\s*[,;)]' "$file" 2>/dev/null || true)

    # Rule 4: Reset naming — should be rst_n (single) or {domain}_rst_n (multiple)
    # Note: bare 'rst_n' is VALID for single-domain designs per CLAUDE.md
    while IFS=: read -r lineno content; do
      add_violation "$file" "$lineno" "RESET_NAME" "Use rst_n (single domain) or {domain}_rst_n format (e.g., sys_rst_n): $content"
    done < <(grep -nE '\b(rst_ni)\b\s*[,;)]' "$file" 2>/dev/null || true)

    # Rule 5: Instance prefix u_ — flag instances without it
    #
    # `<word> <word> (` also matches plenty of non-instantiations. Filtering only
    # on the FIRST token is not enough: `unique case (state_q)` leads with a
    # qualifier, so the old first-token-only filter reported an instance named
    # 'case' on every FSM, and `interface`/`modport` were missing from the list
    # entirely. Reject the line when either token is a reserved word.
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
    done < <(grep -nE '^\s*\w+\s+(#[[:space:]]*\(.*\)[[:space:]]*)?\w+\s*\(' "$file" 2>/dev/null || true)

    # Rule 6: Generate prefix gen_
    while IFS=: read -r lineno content; do
      gen_label=$(echo "$content" | grep -oE '\b\w+\s*:' | head -1 | tr -d ':' | xargs)
      if [[ -n "$gen_label" && ! "$gen_label" =~ ^gen_ ]]; then
        add_violation "$file" "$lineno" "GENERATE_PREFIX" "Generate block '$gen_label' missing gen_ prefix: $content"
      fi
    done < <(grep -nE '^\s*\w+\s*:\s*(for|if)\b' "$file" 2>/dev/null || true)

  fi

  # Rule 7: Declaration order — module-level declarations must precede logic blocks
  # IEEE 1800 §12.5: identifiers must be declared before first use
  # Xcelium (xmvlog) strictly enforces sequential declaration visibility
  # Heuristic: flags logic/typedef/localparam at <=4 spaces indent after first assign/always
  # Known limitations: per-file (not per-module) scan; always_latch not checked (forbidden by convention)
  local first_logic_block
  first_logic_block=$(grep -nE '^\s{0,4}(assign\b|always_ff\b|always_comb\b)' "$file" 2>/dev/null | head -1 | cut -d: -f1) || true

  if [[ -n "$first_logic_block" ]]; then
    while IFS=: read -r lineno content; do
      if [[ "$lineno" -gt "$first_logic_block" ]]; then
        add_violation "$file" "$lineno" "DECL_ORDER" "Declaration after logic block — forward reference risk (IEEE 1800 §12.5): $content"
      fi
    done < <(grep -nE '^\s{0,4}(logic|typedef|localparam)\b' "$file" 2>/dev/null || true)
  fi
}

# Find all .sv/.v files
if [[ -d "$TARGET" ]]; then
  while IFS= read -r f; do
    check_file "$f"
  done < <(find "$TARGET" -name '*.sv' -o -name '*.v' | sort)
elif [[ -f "$TARGET" ]]; then
  check_file "$TARGET"
else
  echo "ERROR: Target '$TARGET' not found"
  exit 2
fi

# Report
echo "=== Convention Check Report ==="
if [[ -n "$STYLE" ]]; then
  printf 'Style: %s (project style NOT CHECKED; use project rules and configured lint)\n' "$STYLE"
else
  echo "Style: RAT default"
fi
echo "Files checked: $(if [[ -d "$TARGET" ]]; then find "$TARGET" -name '*.sv' -o -name '*.v' | wc -l; else echo 1; fi)"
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
