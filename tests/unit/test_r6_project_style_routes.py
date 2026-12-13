"""Guard the actual R6 runtime prompts against the reviewed naming regressions.

These are static prompt-contract checks, not a claim of native LLM adherence.
The public checker and native EDA behavioral tests remain separate.
"""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


@pytest.mark.parametrize(("skill", "agent", "policy", "forbidden", "retained"), [
    (
        "rtl-p4s-bugfix", "p4s-bugfix-orchestrator", "rtl-p4s-bugfix-policy",
        ("Follow coding conventions: i_/o_", "Signal naming: dut.sys_clk",
         "- " + "\x60dut.sys_clk\x60, \x60dut.sys_rst_n\x60", "- " + "\x60dut.i_*\x60, \x60dut.o_*\x60"),
        ("verilator --lint-only -Wall", "Verification-done marker created"),
    ),
    (
        "rtl-p4s-unit-test", "p4s-unit-test-orchestrator", "rtl-p4s-unit-test-policy",
        ("Use sys_clk/sys_rst_n, i_/o_", "NOT " + "\x60clk_i\x60", "NOT " + "\x60rst_ni\x60",
         "All testbenches use " + "\x60i_\x60/\x60o_\x60", "must rewrite before simulation"),
        ("Gate: all unit tests pass AND reference comparison has zero mismatches",
         "Zero mismatches between RTL and reference model"),
    ),
    (
        "rtl-p5s-integration-test", "p5s-integration-orchestrator", "rtl-p5s-integration-test-policy",
        ("reset propagation — sys_rst_n", "Use sys_clk/sys_rst_n, i_/o_",
         "NOT " + "\x60clk_i\x60", "NOT " + "\x60rst_ni\x60", "cocotb signals: " + "\x60dut.sys_clk\x60"),
        ("On connectivity failure → rtl-coder must fix before simulation proceeds.",
         "end-to-end reference comparison"),
    ),
])
def test_invocable_verification_routes_do_not_impose_rat_names(skill, agent, policy, forbidden, retained):
    skill_text = read(f"skills/{skill}/SKILL.md")
    assert f'Task(subagent_type="rtl-agent-team:{agent}"' in skill_text
    manifest = json.loads(read("plugin_docs/agent-lib/policy-manifest.json"))
    assert policy in manifest[agent]
    canonical = read(f"plugin_docs/agent-lib/policies/{policy}.md").strip()
    runtime = read(f"agents/{agent}.md")
    assert canonical in runtime
    for fragment in forbidden:
        assert fragment not in runtime, f"{agent}: unconditional RAT instruction {fragment!r}"
    for fragment in retained:
        assert fragment in runtime, f"{agent}: verification requirement removed: {fragment}"


@pytest.mark.parametrize(("path", "forbidden", "retained"), [
    ("agents/cdc-checker.md", ("When identifying clock domains, expect",),
     ("clock domains", "CDC")),
    ("agents/rtl-explorer.md", ("module_name u_name", 'module_name\\s\\+u_'),
     ("Read each module's port list", "Map parameter flow")),
    ("agents/integration-verifier.md",
     ("i_/o_ convention preserved across hierarchy", "signal naming consistent across interconnect",
      r'^\s*\w\+ \+u_'),
     ("Use slang AST analysis or Yosys hierarchy analysis", "Verify reset signal polarity and domain match")),
    ("agents/code-quality-reviewer.md", ("        - No CamelCase",),
     ("Every metric must be backed by actual measurement", "FAIL if >0 against applicable project rules")),
    ("skills/systemverilog-assertion/SKILL.md",
     ("Port names match RTL (i_/o_, sys_clk, sys_rst_n)", "Label naming: " + "\x60a_\x60"),
     ("Verify assertion reachability with cover properties", "failure message")),
    ("skills/uvm/SKILL.md", ("## 2. m_/u_ Prefix Boundary\n\n- UVM",),
     ("Port names match actual RTL and clock/reset semantics", "config_db")),
    ("skills/rtl-p5s-perf-verify/references/perf-verify-conventions.md",
     ("per project convention | see",), ("10% — flag as FAIL",)),
    ("skills/rtl-p5s-integration-test/references/integration-test-conventions.md",
     ("per project convention | see", "| Reset naming | " + "\x60{domain}_rst_n\x60 (active-low async)"),
     ("Do not skip the static connectivity check", "Do not report PASS")),
    ("skills/rtl-ip-instantiate/SKILL.md",
     ("logic" + "\x60 types only, \x60u_{ip_name}\x60", "Instantiate {ip_name} as u_{ip_name}"),
     ("all ports connected or", "// TIED:", "// PARAM:", "fix all errors before delivering")),
])
def test_reviewed_runtime_checks_are_not_unconditional_rat_style(path, forbidden, retained):
    runtime = read(path)
    for fragment in forbidden:
        assert fragment not in runtime, f"{path}: unconditional RAT instruction {fragment!r}"
    for fragment in retained:
        assert fragment in runtime, f"{path}: verification requirement removed: {fragment}"
