r"""Tests for check_conventions.sh -- RTL naming convention checker.

Bug History:
- BUG-001: FIXED. ``set -euo pipefail`` + ``((VIOLATIONS++))`` previously caused
  silent exit when VIOLATIONS was 0 (post-increment returns 0, treated as failure
  by set -e). Fixed by replacing ``((VIOLATIONS++))`` with
  ``VIOLATIONS=$((VIOLATIONS + 1))``.
- BUG-002: FIXED. Rule 5 (INSTANCE_PREFIX) ``grep -n`` produced line-number prefixed
  output (``N:module``), but the ``-vE`` exclude filter expected ``^\s*(module|...)``.
  Fixed by updating the exclude pattern to ``^[0-9]+:\s*(module|...)``.
"""

import subprocess
from pathlib import Path

import pytest

from tests.conftest import SKILLS_DIR, run_script

CHECK_CONVENTIONS = SKILLS_DIR / "rtl-lint-check" / "scripts" / "check_conventions.sh"


class TestCheckConventions:
    """Tests for check_conventions.sh."""

    def test_clean_file_passes(self, sample_sv_clean):
        """Clean SV file with proper conventions should pass all checks."""
        result = run_script(CHECK_CONVENTIONS, str(sample_sv_clean))
        assert result.returncode == 0

    def test_nonexistent_target(self):
        result = run_script(CHECK_CONVENTIONS, "/nonexistent/path")
        assert result.returncode == 2

    def test_directory_scan_runs(self, tmp_path):
        """Verify directory mode doesn't crash."""
        sv = tmp_path / "a.sv"
        sv.write_text("module a;\n  logic l;\nendmodule\n")
        result = run_script(CHECK_CONVENTIONS, str(tmp_path))
        assert result.returncode == 0

    def test_no_reg_wire_rule_exists(self, tmp_path):
        """Verify that wire/reg IS detected (even if script exits early via BUG-001)."""
        sv = tmp_path / "test.sv"
        sv.write_text("module m;\n  wire [7:0] w_data;\nendmodule\n")
        result = run_script(CHECK_CONVENTIONS, str(sv))
        assert result.returncode == 1

    def test_port_suffix_detected(self, tmp_path):
        """Port suffix _i/_o should trigger violation."""
        sv = tmp_path / "test.sv"
        sv.write_text("module m (\n  input logic data_i,\n  output logic result_o\n);\nendmodule\n")
        result = run_script(CHECK_CONVENTIONS, str(sv))
        assert result.returncode == 1

    def test_clock_naming_detected(self, tmp_path):
        sv = tmp_path / "test.sv"
        sv.write_text("module m (\n  input logic clk_i,\n  input logic i_data\n);\nendmodule\n")
        result = run_script(CHECK_CONVENTIONS, str(sv))
        assert result.returncode == 1

    def test_reset_naming_detected(self, tmp_path):
        sv = tmp_path / "test.sv"
        sv.write_text("module m (\n  input logic rst_ni,\n  input logic i_data\n);\nendmodule\n")
        result = run_script(CHECK_CONVENTIONS, str(sv))
        assert result.returncode == 1

    def test_valid_instance_prefix_passes(self, tmp_path):
        """Module with properly u_ prefixed instances should pass Rule 5."""
        sv = tmp_path / "test.sv"
        sv.write_text("""\
module m (
  input logic clk,
  input logic rst_n
);
  sub_mod u_sub (
    .clk(clk)
  );
endmodule
""")
        result = run_script(CHECK_CONVENTIONS, str(sv))
        assert result.returncode == 0

    def test_file_without_module_decl(self, tmp_path):
        """A file with only preprocessor directives and no violations should pass."""
        sv = tmp_path / "assigns.sv"
        sv.write_text("""\
// Just some assignments, no module declaration
`ifndef GUARD
`define GUARD
`endif
""")
        result = run_script(CHECK_CONVENTIONS, str(sv))
        assert result.returncode == 0
        assert "PASS" in result.stdout

    def test_report_format_on_pass(self, tmp_path):
        """When no violations occur, report format should be correct."""
        sv = tmp_path / "empty.sv"
        sv.write_text("// empty file\n")
        result = run_script(CHECK_CONVENTIONS, str(sv))
        assert result.returncode == 0
        assert "Convention Check Report" in result.stdout
        assert "VERDICT: PASS" in result.stdout

    def test_decl_order_forward_ref_detected(self, tmp_path):
        """Rule 7: Declaration after logic block should trigger DECL_ORDER violation.
        IEEE 1800 §12.5 requires identifiers to be declared before first use."""
        sv = tmp_path / "fwd_ref.sv"
        sv.write_text("""\
  logic [7:0] data_q;

  assign o_result = data_q;

  logic [7:0] late_decl;
""")
        result = run_script(CHECK_CONVENTIONS, str(sv))
        assert result.returncode == 1
        assert "DECL_ORDER" in result.stdout

    def test_decl_order_clean_no_violation(self, tmp_path):
        """Rule 7: Declarations before logic blocks should not trigger DECL_ORDER."""
        sv = tmp_path / "no_fwd_ref.sv"
        sv.write_text("""\
  logic [7:0] data_q;
  logic [7:0] intermediate;

  assign intermediate = data_q;
  assign o_result = intermediate;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) data_q <= '0;
    else        data_q <= i_data;
  end
""")
        result = run_script(CHECK_CONVENTIONS, str(sv))
        # No DECL_ORDER violation expected
        assert "DECL_ORDER" not in result.stdout


class TestInstancePrefixRule:
    """Rule 5 (INSTANCE_PREFIX) -- see BUG-003."""

    def _run(self, tmp_path, body):
        sv = tmp_path / "dut.sv"
        sv.write_text(body)
        return run_script(CHECK_CONVENTIONS, str(sv))

    def test_unique_case_is_not_an_instance(self, tmp_path):
        """`unique case (x)` leads with a qualifier, not the `case` keyword."""
        result = self._run(tmp_path, (
            "module m;\n"
            "  always_comb begin\n"
            "    unique case (i_a)\n"
            "      default: o_b = 1'b0;\n"
            "    endcase\n"
            "  end\n"
            "endmodule\n"
        ))
        assert "INSTANCE_PREFIX" not in result.stdout, result.stdout
        assert result.returncode == 0

    def test_interface_and_modport_are_not_instances(self, tmp_path):
        result = self._run(tmp_path, (
            "interface my_if (input logic sys_clk);\n"
            "  modport DRV (input sys_clk);\n"
            "  modport MON (input sys_clk);\n"
            "endinterface\n"
        ))
        assert "INSTANCE_PREFIX" not in result.stdout, result.stdout
        assert result.returncode == 0

    def test_plain_instance_without_prefix_is_flagged(self, tmp_path):
        result = self._run(tmp_path, (
            "module m;\n"
            "  sub_block bad_inst (.sys_clk(sys_clk), .i_a(i_a));\n"
            "endmodule\n"
        ))
        assert "bad_inst" in result.stdout, result.stdout
        assert result.returncode == 1

    def test_parameterized_instance_without_prefix_is_flagged(self, tmp_path):
        """`#` is not a word character -- the pre-BUG-003 pattern skipped these."""
        result = self._run(tmp_path, (
            "module m;\n"
            "  sub_block #(.W(8), .D(16)) bad_param (.sys_clk(sys_clk));\n"
            "endmodule\n"
        ))
        assert "bad_param" in result.stdout, result.stdout
        assert result.returncode == 1

    def test_correctly_prefixed_instances_pass(self, tmp_path):
        result = self._run(tmp_path, (
            "module m;\n"
            "  sub_block u_good (.sys_clk(sys_clk));\n"
            "  sub_block #(.W(8)) u_good_param (.sys_clk(sys_clk));\n"
            "endmodule\n"
        ))
        assert "INSTANCE_PREFIX" not in result.stdout, result.stdout
        assert result.returncode == 0


class TestProjectStyle:
    """The project owns style; the RAT-only scan is not semantic lint."""

    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        root = tmp_path / "project with spaces"
        (root / "rtl").mkdir(parents=True)
        (root / "RTL style.md").write_text(
            "Use clk_i, rst_ni, data_i, data_o; instance names end in _inst.\n",
            encoding="utf-8",
        )
        source = root / "rtl/dut.sv"
        source.write_text(
            "module dut (\n"
            "  input logic clk_i,\n"
            "  input logic rst_ni,\n"
            "  input logic [7:0] data_i,\n"
            "  output logic [7:0] data_o\n"
            ");\n"
            "  always_ff @(posedge clk_i or negedge rst_ni)\n"
            "    if (!rst_ni) data_o <= '0;\n"
            "    else data_o <= data_i;\n"
            "endmodule\n",
            encoding="utf-8",
        )
        monkeypatch.delenv("RAT_PROJECT_ROOT", raising=False)
        return root, source

    def _run(self, project, config=None, directory=False, env=None):
        root, source = project
        if config is not None:
            (root / "rat_config.json").write_text(config, encoding="utf-8")
        return run_script(CHECK_CONVENTIONS, str(source.parent if directory else source),
                          cwd=root.parent, env=env)

    def test_project_style_preserves_existing_interface(self, project):
        root, source = project
        before = source.read_bytes()
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}')
        assert result.returncode == 0, result.stdout + result.stderr
        assert "project style NOT CHECKED" in result.stdout
        assert "RTL style.md" in result.stdout
        assert "PORT_SUFFIX" not in result.stdout
        assert "CLOCK_NAME" not in result.stdout
        assert "RESET_NAME" not in result.stdout
        assert source.read_bytes() == before

    @pytest.mark.parametrize("config", [None, "{}", '{"project":{}}'])
    def test_missing_setting_keeps_rat_fallback(self, project, config):
        result = self._run(project, config)
        assert result.returncode == 1, result.stdout + result.stderr
        for rule in ("PORT_SUFFIX", "CLOCK_NAME", "RESET_NAME"):
            assert rule in result.stdout

    @pytest.mark.parametrize("config", [
        '{"project":{"rtl_style":null}}',
        '{"project":{"rtl_style":""}}',
        '{"project":{"rtl_style":true}}',
        '{"project":{"rtl_style":"missing.md"}}',
        '{"project":{"rtl_style":"../outside.md"}}',
        '{"project":{"rtl_style":"RTL style.md","rtl_style":"missing.md"}}',
        '{"project":{"rtl_style":"RTL style.md"},"project":{}}',
        '{"project":[]}',
        '{invalid',
    ])
    def test_invalid_or_conflicting_project_config_is_error(self, project, config):
        result = self._run(project, config)
        assert result.returncode == 2, result.stdout + result.stderr
        assert "rtl_style" in result.stderr or "rat_config.json" in result.stderr
        assert "VERDICT: PASS" not in result.stdout

    def test_project_style_does_not_skip_declaration_order(self, project):
        _, source = project
        source.write_text(
            "module dut;\n"
            "  assign data_o = data_i;\n"
            "  logic data_i;\n"
            "endmodule\n",
            encoding="utf-8",
        )
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}', directory=True)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "DECL_ORDER" in result.stdout

    def test_explicit_root_cannot_select_another_project(self, project):
        root, _ = project
        other = root.parent / "other"
        other.mkdir()
        (other / "rat_config.json").write_text("{}", encoding="utf-8")
        result = self._run(project, env={"RAT_PROJECT_ROOT": str(other)})
        assert result.returncode == 2, result.stdout + result.stderr


    def test_project_style_disables_only_rat_style_heuristics(self, project):
        _, source = project
        source.write_text(
            "module dut;\n"
            "  wire data_i;\n"
            "  sub_block fifo_inst (.clk_i(data_i));\n"
            "  custom_label: if (1) begin\n"
            "  end\n"
            "endmodule\n",
            encoding="utf-8",
        )
        result = self._run(project)
        assert result.returncode == 1, result.stdout + result.stderr
        for rule in ("NO_REG_WIRE", "PORT_SUFFIX", "INSTANCE_PREFIX", "GENERATE_PREFIX"):
            assert rule in result.stdout
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}')
        assert result.returncode == 0, result.stdout + result.stderr
        assert "project style NOT CHECKED" in result.stdout
        assert "declaration-order scan only" in result.stdout
        for rule in ("NO_REG_WIRE", "PORT_SUFFIX", "INSTANCE_PREFIX", "GENERATE_PREFIX"):
            assert rule not in result.stdout

    def test_nested_config_requires_separate_project_scan(self, project):
        root, _ = project
        nested = root / "rtl/subproject"
        nested.mkdir()
        (nested / "rat_config.json").write_text("{}", encoding="utf-8")
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}', directory=True)
        assert result.returncode == 2, result.stdout + result.stderr
        assert "nested rat_config.json" in result.stderr

    def test_explicit_root_agrees_with_target_project(self, project):
        root, _ = project
        result = self._run(
            project, '{"project":{"rtl_style":"RTL style.md"}}',
            env={"RAT_PROJECT_ROOT": str(root)},
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "project style NOT CHECKED" in result.stdout

    def test_empty_style_document_is_not_a_valid_selection(self, project):
        root, _ = project
        (root / "RTL style.md").write_text(" \n", encoding="utf-8")
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}')
        assert result.returncode == 2, result.stdout + result.stderr

    def test_style_document_cannot_escape_through_symlink(self, project):
        root, _ = project
        outside = root.parent / "outside.md"
        outside.write_text("external rules\n", encoding="utf-8")
        link = root / "external.md"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            pytest.skip("symlink creation unavailable")
        result = self._run(project, '{"project":{"rtl_style":"external.md"}}')
        assert result.returncode == 2, result.stdout + result.stderr


    @pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
    @pytest.mark.parametrize("nested", [False, True])
    def test_nonstandard_json_constants_fail_closed(self, project, constant, nested):
        value = "[" + constant + "]" if nested else constant
        result = self._run(
            project, '{"project":{"rtl_style":"RTL style.md"},"other":' + value + "}",
        )
        assert result.returncode == 2, result.stdout + result.stderr
        assert "rat_config.json" in result.stderr
        assert "VERDICT: PASS" not in result.stdout

    @staticmethod
    def _link(link, target, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError):
            pytest.skip("symlink creation unavailable")

    def test_directory_scan_rejects_foreign_source_link(self, project):
        root, source = project
        foreign = root.parent / "foreign"
        foreign.mkdir()
        (foreign / "rat_config.json").write_text("{}", encoding="utf-8")
        outside = foreign / "outside.sv"
        outside.write_text(
            "module outside;\n  assign marker = 1;\n  logic FOREIGN_RTL_MARKER;\nendmodule\n",
            encoding="utf-8",
        )
        self._link(source.parent / "outside.sv", outside)
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}',
                           directory=True, env={"RAT_PROJECT_ROOT": str(root)})
        assert result.returncode == 2, result.stdout + result.stderr
        assert "FOREIGN_RTL_MARKER" not in result.stdout + result.stderr
        assert "VERDICT: PASS" not in result.stdout
        for env in ({"RAT_PROJECT_ROOT": str(root)}, None):
            direct = run_script(CHECK_CONVENTIONS, str(source.parent / "outside.sv"),
                                cwd=root.parent, env=env)
            assert direct.returncode == 2, direct.stdout + direct.stderr
            assert "FOREIGN_RTL_MARKER" not in direct.stdout + direct.stderr

    def test_directory_target_alias_scans_canonical_target(self, project):
        root, source = project
        source.write_text(
            "module dut;\n  assign data_o = data_i;\n  logic data_i;\nendmodule\n",
            encoding="utf-8",
        )
        (root / "rat_config.json").write_text(
            '{"project":{"rtl_style":"RTL style.md"}}', encoding="utf-8")
        alias = root / "rtl alias"
        self._link(alias, source.parent, directory=True)
        for target in (source.parent, alias):
            result = run_script(CHECK_CONVENTIONS, str(target), cwd=root.parent,
                                env={"RAT_PROJECT_ROOT": str(root)})
            assert result.returncode == 1, result.stdout + result.stderr
            assert "Files checked: 1" in result.stdout
            assert "DECL_ORDER" in result.stdout

    def test_directory_scan_rejects_foreign_directory_link(self, project):
        root, source = project
        foreign = root.parent / "foreign"
        foreign.mkdir()
        (foreign / "rat_config.json").write_text("{}", encoding="utf-8")
        (foreign / "outside.sv").write_text("module outside; endmodule\n", encoding="utf-8")
        self._link(source.parent / "linked_dir", foreign, directory=True)
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}',
                           directory=True, env={"RAT_PROJECT_ROOT": str(root)})
        assert result.returncode == 2, result.stdout + result.stderr
        assert "VERDICT: PASS" not in result.stdout

    def test_directory_scan_rejects_link_to_nested_project(self, project):
        root, source = project
        nested = root / "other_project"
        nested.mkdir()
        (nested / "rat_config.json").write_text("{}", encoding="utf-8")
        outside = nested / "outside.sv"
        outside.write_text("module outside; endmodule\n", encoding="utf-8")
        self._link(source.parent / "outside.sv", outside)
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}',
                           directory=True, env={"RAT_PROJECT_ROOT": str(root)})
        assert result.returncode == 2, result.stdout + result.stderr

    def test_empty_directory_does_not_pass(self, project):
        root, source = project
        source.unlink()
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}',
                           directory=True)
        assert result.returncode == 2, result.stdout + result.stderr
        assert "VERDICT: PASS" not in result.stdout

    def test_directory_named_as_source_is_not_a_regular_file(self, project):
        _, source = project
        (source.parent / "not_a_file.sv").mkdir()
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}',
                           directory=True)
        assert result.returncode == 2, result.stdout + result.stderr
        assert "VERDICT: PASS" not in result.stdout

    def test_directory_scan_handles_newline_in_source_name(self, project):
        import os

        if os.name == "nt":
            pytest.skip("Windows does not permit newline in a filename")
        _, source = project
        unusual = source.parent / "with\nnewline.sv"
        unusual.write_text(
            "module unusual;\n  assign late = 1;\n  logic late;\nendmodule\n",
            encoding="utf-8",
        )
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}',
                           directory=True)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Files checked: 2" in result.stdout
        assert "DECL_ORDER" in result.stdout

    @pytest.mark.parametrize("directory", [False, True])
    def test_unreadable_scan_scope_is_error(self, project, directory):
        import os

        _, source = project
        inaccessible = source.parent / "private" if directory else source
        if directory:
            inaccessible.mkdir()
            (inaccessible / "hidden.sv").write_text("module hidden; endmodule\n")
        original_mode = inaccessible.stat().st_mode
        try:
            inaccessible.chmod(0)
            if os.access(inaccessible, os.R_OK):
                pytest.skip("cannot make fixture unreadable on this host")
            result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}',
                               directory=True)
            assert result.returncode == 2, result.stdout + result.stderr
            assert "VERDICT: PASS" not in result.stdout
        finally:
            inaccessible.chmod(original_mode)

    def test_in_project_source_alias_counted_once(self, project):
        _, source = project
        source.write_text(
            "module dut;\n  assign data_o = data_i;\n  logic data_i;\nendmodule\n",
            encoding="utf-8",
        )
        self._link(source.parent / "alias.sv", source)
        result = self._run(project, '{"project":{"rtl_style":"RTL style.md"}}',
                           directory=True)
        assert result.returncode == 1, result.stdout + result.stderr
        assert "Files checked: 1" in result.stdout
        assert "DECL_ORDER" in result.stdout
