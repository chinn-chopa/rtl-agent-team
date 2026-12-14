"""Real native Windows cocotb/Icarus campaign and evidence acceptance."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from tests.conftest import REPO_ROOT

pytestmark = pytest.mark.skipif(os.name != "nt", reason="native Windows cocotb integration")


@pytest.fixture
def project(tmp_path, monkeypatch):
    compiler = Path(os.environ["RAT_TEST_IVERILOG"]).resolve(strict=True)
    runtime = compiler.with_name("vvp.exe")
    bash = Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"
    assert compiler.is_file() and runtime.is_file() and bash.is_file()
    root = tmp_path / "cocotb project with spaces"
    (root / ".rat/state").mkdir(parents=True)
    (root / "rtl/inc dir").mkdir(parents=True)
    (root / "sim").mkdir()
    (root / "rtl/inc dir/defs.svh").write_text(chr(96) + "define WIDTH 8\n")
    (root / "rtl/files.f").write_text('+incdir+"inc dir"\ndut.sv\n')
    source = root / "rtl/dut.sv"
    source.write_text(chr(96) + "timescale 1ns/1ps\n" + chr(96) + 'include "defs.svh"\n'
                      "module dut(input logic [" + chr(96) + "WIDTH-1:0] data_i,\n"
                      "output logic [" + chr(96) + "WIDTH-1:0] data_o);\n"
                      "assign data_o = data_i + 1'b1;\nendmodule\n")
    test = root / "sim/test_dut.py"
    test.write_text(
        "import os\nimport random\nimport cocotb\nfrom cocotb.triggers import Timer\n"
        "@cocotb.test()\nasync def check(dut):\n"
        "    for _ in range(16):\n"
        "        value = random.randrange(256)\n"
        "        dut.data_i.value = value\n"
        "        await Timer(1, unit='ns')\n"
        "        assert int(dut.data_o.value) == (value + 1) % 256\n"
        "    assert os.getenv('RAT_TEST_FAIL_SEED') != os.environ['COCOTB_RANDOM_SEED']\n")
    (root / "rat_config.json").write_text(json.dumps({
        "execution": {"backend": "local", "timeout_seconds": 30},
        "preferences": {"simulator": "iverilog"},
        "tools": {"simulators": {"iverilog": {"path": str(compiler)}}},
    }))
    (root / ".rat/state/rtl-modified-files.txt").write_text("rtl/dut.sv\n")
    monkeypatch.setenv("RAT_PYTHON", sys.executable)
    monkeypatch.setenv("PATH", str(compiler.parent) + os.pathsep + os.environ["PATH"])
    for key in ("RAT_EXPERIMENT_ID", "RAT_CONTEXT_TOOL", "RAT_REMOTE_ACTIVE",
                "RAT_EXECUTION_LOCAL", "RAT_TOOL_TIMEOUT_SECONDS", "RAT_RUNTIME_LIB",
                "RAT_TEST_FAIL_SEED", "TESTCASE", "COCOTB_TESTCASE", "COCOTB_TEST_FILTER",
                "COCOTB_LIST_TESTS", "PARALLEL", "MODE", "RESULTS_DIR", "SEEDS", "SIM", "TB_DIR", "IVERILOG"):
        monkeypatch.delenv(key, raising=False)
    return root, bash, compiler, runtime


def invoke(project, *options, wrapper=None):
    root, bash, _, _ = project
    wrapper = wrapper or REPO_ROOT / "skills/rtl-p5s-func-verify/scripts/run_regression.sh"
    return subprocess.run([str(bash), str(wrapper), "--native-filelist", "rtl/files.f", "--top", "dut",
                           "--test-module", "test_dut", "--no-coverage", "--parallel", "1",
                           "--seeds", "1 2", "--max-fail-rate", "100", *options],
                          cwd=root, capture_output=True, text=True, timeout=120)


def records(root):
    return json.loads((root / ".rat/state/verify-evidence.json").read_text())["runs"]


def pending(root, helper=REPO_ROOT / "scripts/verify_evidence.py"):
    result = subprocess.run([sys.executable, str(helper), "unverified", "--root", str(root),
                             "--track", str(root / ".rat/state/rtl-modified-files.txt")],
                            cwd=root, capture_output=True, text=True, timeout=15)
    assert result.returncode in (0, 1), result.stderr
    return result.returncode


def test_real_multiseed_and_missing_xml(project):
    root, _, compiler, runtime = project
    result = invoke(project)
    assert result.returncode == 0, result.stdout + result.stderr
    record, = records(root)
    assert record["verdict"] == "PASS"
    assert record["seeds"] == ["1", "2"] and record["cocotb_version"] == "2.1.0"
    assert record["compile_argv"][0] == str(compiler)
    assert all(argv[0] == str(runtime) for argv in record["seed_argv"].values())
    assert len(record["seed_log_sizes"]) == 2
    for seed, item in record["seed_results"].items():
        assert item["tests"] == 1
        xml = ET.parse(item["path"])
        assert xml.find(".//property[@name='random_seed']").get("value") == seed
    assert str((root / "sim/test_dut.py").resolve()) in record["sources"]
    assert str((root / "rtl/inc dir/defs.svh").resolve()) in record["sources"]
    assert pending(root) == 0
    Path(record["seed_results"]["1"]["path"]).unlink()
    assert pending(root) == 1


def test_cocotb_include_path_with_plus_is_literal_and_bound(project):
    old_root = project[0]
    root = old_root.with_name(old_root.name + "+tag")
    old_root.rename(root)
    project = (root, *project[1:])
    header = root / "rtl/inc dir/defs.svh"
    old_root.mkdir()
    decoy = old_root / "defs.svh"
    decoy.write_text(chr(96) + "define WIDTH 4\n")
    result = invoke(project, "--seeds", "1")
    assert result.returncode == 0, result.stdout + result.stderr
    record, = records(root)
    assert record["verdict"] == "PASS"
    assert "-I" + header.parent.as_posix() in record["compile_argv"]
    assert "-I" + old_root.as_posix() not in record["compile_argv"]
    assert record["sources"][str(header.resolve())] == hashlib.sha256(header.read_bytes()).hexdigest()
    assert str(decoy.resolve()) not in record["sources"]
    assert pending(root) == 0


def test_seed_failure_and_exact_rerun(project, monkeypatch):
    root, _, _, _ = project
    monkeypatch.setenv("RAT_TEST_FAIL_SEED", "2")
    result = invoke(project)
    assert result.returncode != 0
    failed, = records(root)
    assert failed["verdict"] == "FAIL" and failed["failed_seeds"] == ["2"]
    assert pending(root) == 1
    monkeypatch.delenv("RAT_TEST_FAIL_SEED")
    result = invoke(project, "--seeds", "1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert pending(root) == 1
    result = invoke(project, "--seeds", "2")
    assert result.returncode == 0, result.stdout + result.stderr
    assert pending(root) == 0
    assert len({record["outdir"] for record in records(root)}) == 3


def test_rtl_mutation_and_early_stop(project):
    root, _, _, _ = project
    source = root / "rtl/dut.sv"
    source.write_text(source.read_text().replace("+ 1'b1", "+ 1'b0"))
    result = invoke(project, "--max-fail-rate", "0")
    assert result.returncode != 0
    record, = records(root)
    assert record["verdict"] == "FAIL"
    assert set(record["seed_argv"]) == {"1"}
    report, = Path(record["outdir"]).glob("results_*.json")
    assert json.loads(report.read_text())["not_run"] == 1
    assert pending(root) == 1


@pytest.mark.parametrize("options", [
    ("--seeds", "1 1"), ("--seeds", "01 2"), ("--parallel", "2"),
    ("--test-module", "missing"), ("--mode", "aws-batch"), ("--sim", "verilator"),
    ("--native-filelist", ""), ("--max-fail-rate", "101"),
])
def test_unsupported_routes_no_evidence(project, options):
    root, _, _, _ = project
    result = invoke(project, *options)
    assert result.returncode != 0
    assert not (root / ".rat/state/verify-evidence.json").exists()


def test_managed_regression_wrapper(project):
    root, bash, _, _ = project
    installer = REPO_ROOT / "skills/rat-init-project/scripts/install_project_templates.sh"
    installed = subprocess.run([str(bash), str(installer), str(root)], cwd=root,
                               capture_output=True, text=True, timeout=60)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    result = invoke(project, wrapper=root / "sim/scripts/run_regression.sh")
    assert result.returncode == 0, result.stdout + result.stderr
    assert records(root)[-1]["verdict"] == "PASS"
    assert pending(root, root / "lib/verify_evidence.py") == 0


def test_execution_exception_does_not_count_attempt_as_pass(project, monkeypatch):
    # The compile is real. Inject an execution error at the first seed's
    # native process boundary to exercise the campaign's accounting.
    import argparse
    from contextlib import ExitStack

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import eda_runner

    root, _, _, _ = project
    execute = eda_runner.execute

    def fail_seed(argv, *args, **kwargs):
        if Path(argv[0]).stem.lower() == "vvp":
            raise OSError("injected seed launch error")
        return execute(argv, *args, **kwargs)

    monkeypatch.setattr(eda_runner, "execute", fail_seed)
    options = argparse.Namespace(sim="icarus", top="dut", module="top", test_module="test_dut",
                                 seeds="1 2", max_fail_rate=100, tb_dir="sim",
                                 outdir="sim/regression", filelist="rtl/files.f")
    with ExitStack() as cleanup:
        assert eda_runner.regress_cocotb_windows(options, root, eda_runner.configuration(root), cleanup) != 0
    record, = records(root)
    assert record["verdict"] == "FAIL"
    report_path, = Path(record["outdir"]).glob("results_*.json")
    report = json.loads(report_path.read_text())
    assert (report["attempted"], report["passed"], report["failed"], report["not_run"]) == (1, 0, 1, 1)
    assert report["failed_seeds"] == [1]
    assert pending(root) == 1


def test_unowned_cocotb_output_cannot_enter_experiment_namespace(project, monkeypatch):
    root, _, _, _ = project
    monkeypatch.setenv("RESULTS_DIR", "experiment/trial-1/regression")
    result = invoke(project)
    assert result.returncode == 2, result.stdout + result.stderr
    assert not (root / "experiment").exists()
    assert not (root / ".rat/state/verify-evidence.json").exists()


def test_native_cocotb_experiment_ownership(project, monkeypatch):
    from scripts.rat_file_lock import locked_file

    root, bash, _, _ = project
    monkeypatch.setenv("RAT_EXPERIMENT_ID", "trial-1")
    monkeypatch.setenv("RAT_TEST_FAIL_SEED", "2")
    failed = invoke(project)
    assert failed.returncode != 0, failed.stdout + failed.stderr
    assert (root / ".rat/state/verify-evidence.json").is_file(), failed.stdout + failed.stderr
    record, = records(root)
    assert record["verdict"] == "FAIL" and record["failed_seeds"] == ["2"]
    assert record["experiment_id"] == "trial-1"
    assert Path(record["outdir"]).is_relative_to(root / "experiment/trial-1/sim/regression")
    assert pending(root) == 1
    assert not (root / "sim/regression").exists()
    lock = root / "experiment/.rat-locks/trial-1.lock"
    assert lock.is_file()
    monkeypatch.delenv("RAT_TEST_FAIL_SEED")
    with locked_file(lock, blocking=False):
        denied = invoke(project)
        assert denied.returncode == 2, denied.stdout + denied.stderr
        assert "experiment already running" in denied.stderr
        assert len(records(root)) == 1
    installer = REPO_ROOT / "skills/rat-init-project/scripts/install_project_templates.sh"
    installed = subprocess.run([str(bash), str(installer), str(root)], cwd=root,
                               capture_output=True, text=True, timeout=60)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    # Match the original runner path/hash for a failed-case rerun. A managed
    # installation has a different bound runner path and is checked separately.
    result = invoke(project, "--seeds", "2")
    assert result.returncode == 0, result.stdout + result.stderr
    repaired = records(root)[-1]
    assert repaired["experiment_id"] == "trial-1"
    assert repaired["verdict"] == "PASS"
    assert Path(repaired["outdir"]).is_relative_to(root / "experiment/trial-1/sim/regression")
    assert Path(repaired["seed_results"]["2"]["path"]).is_file()
    assert pending(root) == 0
    assert Path(record["log"]).is_file()
    result = invoke(project, "--seeds", "1", wrapper=root / "sim/scripts/run_regression.sh")
    assert result.returncode == 0, result.stdout + result.stderr
    managed = records(root)[-1]
    assert managed["experiment_id"] == "trial-1" and managed["verdict"] == "PASS"
    assert Path(managed["outdir"]).is_relative_to(root / "experiment/trial-1/sim/regression")
    assert pending(root, root / "lib/verify_evidence.py") == 0
