"""Real native slang lint through the original Git Bash project wrapper."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tests.conftest import REPO_ROOT

pytestmark = pytest.mark.skipif(os.name != "nt", reason="native Windows slang integration")


@pytest.fixture
def project(tmp_path, monkeypatch):
    executable = Path(os.environ["RAT_TEST_SLANG"]).resolve(strict=True)
    bash = Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"
    assert executable.is_file() and bash.is_file()
    root = tmp_path / "lint project with spaces"
    (root / ".rat/state").mkdir(parents=True)
    (root / "rtl/inc dir").mkdir(parents=True)
    (root / "rtl/nested").mkdir()
    (root / "rtl/inc dir/defs.svh").write_text(chr(96) + "define WIDTH 8\n")
    (root / "rtl/nested/list with spaces.f").write_text("../dut.sv\n")
    (root / "rtl/files.f").write_text(
        '+incdir+"inc dir"\n+define+FEATURE=1\n-f "nested/list with spaces.f"\n')
    (root / "rat_config.json").write_text(json.dumps({
        "execution": {"backend": "local", "timeout_seconds": 30},
        "preferences": {"lint": "slang"},
        "tools": {"lint": {"slang": {"path": str(executable)}}},
    }))
    track = root / ".rat/state/rtl-modified-files.txt"
    track.write_text("rtl/dut.sv\n")
    monkeypatch.setenv("RAT_PYTHON", sys.executable)
    for name in ("RAT_EXPERIMENT_ID", "RAT_CONTEXT_TOOL", "RAT_REMOTE_ACTIVE",
                 "RAT_EXECUTION_LOCAL", "RAT_TOOL_TIMEOUT_SECONDS", "RAT_RUNTIME_LIB",
                 "SLANG"):
        monkeypatch.delenv(name, raising=False)
    return root, bash, executable


def write_rtl(root, broken=False):
    macro = chr(96)
    source = (macro + 'include "defs.svh"\n'
              "module dut(input logic [" + macro + "WIDTH-1:0] data_i,\n"
              "           output logic [" + macro + "WIDTH-1:0] data_o);\n"
              "assign data_o = " + ("undeclared_name" if broken else
                                    "data_i + " + macro + "FEATURE") + ";\nendmodule\n")
    path = root / "rtl/dut.sv"
    path.write_text(source)
    return path


def invoke(project, *options, wrapper=None):
    root, bash, _ = project
    wrapper = wrapper or REPO_ROOT / "skills/rat-init-project/templates/run_lint.sh"
    return subprocess.run([str(bash), str(wrapper), "--tool", "slang", "--outdir",
                           "lint/report space", *options],
                          cwd=root, capture_output=True, text=True, timeout=60)


def receipts(root):
    return [json.loads(path.read_text()) for path in
            (root / "lint/report space").glob("slang_lint_*.log.result.json")]


def assert_not_verified(root):
    assert not (root / ".rat/state/verify-evidence.json").exists()
    assert (root / ".rat/state/rtl-modified-files.txt").read_text() == "rtl/dut.sv\n"


def test_real_slang_lint_and_semantic_error(project):
    root, _, executable = project
    source = write_rtl(root)
    passed = invoke(project, "--top", "dut", "-f", "rtl/files.f")
    assert passed.returncode == 0, passed.stdout + passed.stderr
    first, = receipts(root)
    assert first["exit_code"] == 0 and first["termination"] == "exit"
    assert first["argv"][0] == str(executable)
    assert "-Weverything" in first["argv"]
    assert "--allow-dup-initial-drivers" not in first["argv"]
    assert "-I" + (root / "rtl/inc dir").as_posix() in first["argv"]
    assert "-DFEATURE=1" in first["argv"]
    assert source.as_posix() in first["argv"]
    assert first["argv"][first["argv"].index("--top") + 1] == "dut"
    original_log = Path(first["log"]).read_bytes()
    assert "Mode: RTL strict" in passed.stdout
    assert_not_verified(root)
    write_rtl(root, broken=True)
    failed = invoke(project, "--top", "dut", "-f", "rtl/files.f")
    assert failed.returncode != 0
    reports = receipts(root)
    assert len(reports) == 2
    error, = [report for report in reports if report["exit_code"] != 0]
    assert error["termination"] == "exit"
    assert "undeclared_name" in Path(error["log"]).read_text(errors="replace")
    assert Path(first["log"]).read_bytes() == original_log
    assert_not_verified(root)


def test_tb_uses_existing_relaxed_mode_and_auto_config(project):
    root, _, _ = project
    (root / "sim").mkdir()
    tb = root / "sim/bench with spaces.sv"
    tb.write_text("module tb; initial begin $display(1); $finish; end endmodule\n")
    result = invoke(project, "--tool", "auto", "--top", "tb", tb)
    assert result.returncode == 0, result.stdout + result.stderr
    report, = receipts(root)
    assert "--allow-dup-initial-drivers" in report["argv"]
    assert "-Weverything" not in report["argv"]
    assert tb.as_posix() in report["argv"]
    assert_not_verified(root)


@pytest.mark.parametrize("options", [
    ("--tool", "verilator"), ("--tool", "spyglass"), ("--script", "site.tcl"),
    ("--waiver", "waiver.rules"), ("--outdir", "../outside"),
    ("--outdir", r"C:relative"),
])
def test_unsupported_routes_do_not_publish_report(project, options):
    root, _, _ = project
    source = write_rtl(root)
    result = invoke(project, *options, source)
    assert result.returncode != 0, result.stdout + result.stderr
    assert not receipts(root)
    assert_not_verified(root)


def test_reject_ambiguous_filelist_and_remote_backend(project):
    root, _, _ = project
    write_rtl(root)
    (root / "rtl/files.f").write_text("rtl\\dut.sv\n")
    result = invoke(project, "-f", "rtl/files.f")
    assert result.returncode != 0 and "forward slashes" in result.stderr
    assert not receipts(root)
    (root / "rat_config.json").write_text('{"execution":{"backend":"ssh"}}')
    result = invoke(project, root / "rtl/dut.sv")
    assert result.returncode != 0 and "only local execution" in result.stderr
    assert not receipts(root)
    assert_not_verified(root)


def test_managed_lint_template(project):
    root, bash, _ = project
    installer = REPO_ROOT / "skills/rat-init-project/scripts/install_project_templates.sh"
    result = subprocess.run([str(bash), str(installer), str(root)], cwd=root,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    write_rtl(root)
    result = invoke(project, "--top", "dut", "-f", "rtl/files.f",
                    wrapper=root / "lint/scripts/run_lint.sh")
    assert result.returncode == 0, result.stdout + result.stderr
    report, = receipts(root)
    assert report["exit_code"] == 0
    assert_not_verified(root)


def test_unowned_lint_output_cannot_enter_experiment_namespace(project):
    root, _, _ = project
    write_rtl(root)
    result = invoke(project, "--outdir", "experiment/trial-1/lint", "-f", "rtl/files.f")
    assert result.returncode == 2, result.stdout + result.stderr
    assert not (root / "experiment").exists()
    assert_not_verified(root)


def test_native_lint_experiment_ownership(project, monkeypatch):
    from scripts.rat_file_lock import locked_file

    root, bash, _ = project
    write_rtl(root)
    monkeypatch.setenv("RAT_EXPERIMENT_ID", "trial-1")
    result = invoke(project, "--top", "dut", "-f", "rtl/files.f")
    assert result.returncode == 0, result.stdout + result.stderr
    reports = root / "experiment/trial-1/lint/report space"
    first, = reports.glob("slang_lint_*.log.result.json")
    assert json.loads(first.read_text())["exit_code"] == 0
    assert not (root / "lint/report space").exists()
    lock = root / "experiment/.rat-locks/trial-1.lock"
    assert lock.is_file()
    with locked_file(lock, blocking=False):
        result = invoke(project, "--top", "dut", "-f", "rtl/files.f")
        assert result.returncode == 2, result.stdout + result.stderr
        assert "experiment already running" in result.stderr
        assert list(reports.glob("slang_lint_*.log.result.json")) == [first]
        monkeypatch.setenv("RAT_EXPERIMENT_ID", "trial-2")
        result = invoke(project, "--top", "dut", "-f", "rtl/files.f")
        assert result.returncode == 0, result.stdout + result.stderr
        other, = (root / "experiment/trial-2/lint/report space").glob("slang_lint_*.log.result.json")
        assert json.loads(other.read_text())["exit_code"] == 0
    installer = REPO_ROOT / "skills/rat-init-project/scripts/install_project_templates.sh"
    result = subprocess.run([str(bash), str(installer), str(root)], cwd=root,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    monkeypatch.setenv("RAT_EXPERIMENT_ID", "trial-1")
    result = invoke(project, "--top", "dut", "-f", "rtl/files.f",
                    wrapper=root / "lint/scripts/run_lint.sh")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(list(reports.glob("slang_lint_*.log.result.json"))) == 2
    assert_not_verified(root)
