"""Real native Icarus simulation through the original Git Bash wrapper.

Run explicitly on the native Windows EDA CI job; missing required tools are
a failure, not a skipped acceptance. These projects are synthetic HDL.
"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from tests.conftest import REPO_ROOT

pytestmark = pytest.mark.skipif(os.name != "nt", reason="native Windows Icarus integration")


@pytest.fixture
def project(tmp_path, monkeypatch):
    compiler = Path(os.environ["RAT_TEST_IVERILOG"]).resolve(strict=True)
    runtime = compiler.with_name("vvp.exe")
    bash = Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"
    assert compiler.is_file() and runtime.is_file() and bash.is_file()
    root = tmp_path / "project with spaces"
    (root / ".rat/state").mkdir(parents=True)
    (root / "rtl/inc dir").mkdir(parents=True)
    (root / "rtl/nested").mkdir()
    (root / "rtl/inc dir/defs.svh").write_text(chr(96) + "define EXPECTED 8\n")
    (root / "rtl/unused.sv").write_text(
        'module unwanted; initial $fatal(1,"wrong top executed"); endmodule\n')
    (root / "rtl/files.f").write_text('+incdir+"inc dir"\n-f "nested/child list.f"\n')
    (root / "rtl/nested/child list.f").write_text("../unused.sv\n")
    (root / "rat_config.json").write_text(json.dumps({
        "execution": {"backend": "local", "timeout_seconds": 30},
        "tools": {"simulators": {"iverilog": {"path": str(compiler)}}},
    }))
    (root / ".rat/state/rtl-modified-files.txt").write_text("rtl/tb.sv\n")
    monkeypatch.setenv("RAT_PYTHON", sys.executable)
    monkeypatch.setenv("PATH", str(compiler.parent) + os.pathsep + os.environ["PATH"])
    for key in ("RAT_EXPERIMENT_ID", "RAT_CONTEXT_TOOL", "RAT_REMOTE_ACTIVE",
                "RAT_EXECUTION_LOCAL", "RAT_TOOL_TIMEOUT_SECONDS", "IVERILOG"):
        monkeypatch.delenv(key, raising=False)
    return root, bash, compiler, runtime


def bench(root, fail=False):
    include = chr(96) + 'include "defs.svh"\n'
    macro = chr(96)
    outcome = '$fatal(1,"intentional mutation");' if fail else '$display("RAT_SIM_PASS");'
    source = include + f"""module tb #(parameter WIDTH=1);
integer seed, cycles;
initial begin
{macro}ifndef ENABLE_TEST
  $fatal(1,"missing define");
{macro}endif
  if (WIDTH != {macro}EXPECTED) $fatal(1,"wrong width");
  if (!$value$plusargs("seed=%d", seed) || seed != 7) $fatal(1,"wrong seed");
  if (!$value$plusargs("timeout=%d", cycles) || cycles != 10) $fatal(1,"wrong timeout");
  {outcome}
  $finish;
end
endmodule
"""
    path = root / "rtl/tb.sv"
    path.write_text(source)
    return path


def invoke(project, *extra, wrapper=None):
    root, bash, _, _ = project
    wrapper = wrapper or REPO_ROOT / "scripts/run_sim.sh"
    return subprocess.run([str(bash), str(wrapper), "--sim", "iverilog", "--top", "tb",
                           "-f", "rtl/files.f", "--define", "ENABLE_TEST", "--param", "WIDTH=8",
                           "--seed", "7", "--timeout", "10", *extra, "rtl/tb.sv"],
                          cwd=root, capture_output=True, text=True, timeout=90)


def records(root):
    return json.loads((root / ".rat/state/verify-evidence.json").read_text())["runs"]


def pending(root, helper=REPO_ROOT / "scripts/verify_evidence.py"):
    result = subprocess.run([sys.executable, str(helper), "unverified", "--root", str(root),
                             "--track", str(root / ".rat/state/rtl-modified-files.txt")],
                            cwd=root, capture_output=True, text=True, timeout=15)
    return result.returncode


def test_native_simulation_and_mutation(project):
    root, _, compiler, runtime = project
    source = bench(root)
    result = invoke(project, "--outdir", "sim/build space")
    assert result.returncode == 0, result.stdout + result.stderr
    first = records(root)[-1]
    assert first["verdict"] == "PASS" and first["execution_platform"] == "win32"
    assert first["compile_argv"][0] == str(compiler)
    assert first["run_argv"][0] == str(runtime)
    assert "-s" in first["compile_argv"] and "tb" in first["compile_argv"]
    for path in (source, compiler, runtime, root / "rtl/files.f", root / "rtl/unused.sv",
                 root / "rtl/nested/child list.f", root / "rtl/inc dir/defs.svh"):
        assert first["sources"][str(path.resolve())] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert pending(root) == 0
    bench(root, fail=True)
    assert pending(root) == 1
    failed = invoke(project, "--outdir", "sim/build space")
    assert failed.returncode != 0
    assert records(root)[-1]["verdict"] == "FAIL"
    assert "intentional mutation" in Path(records(root)[-1]["log"]).read_text()
    assert pending(root) == 1
    bench(root)
    assert invoke(project, "--outdir", "sim/build space").returncode == 0
    assert pending(root) == 0
    assert len({record["outdir"] for record in records(root)}) == 3
    assert Path(first["log"]).is_file()


@pytest.mark.parametrize("configured_include", [False, True])
def test_include_path_with_plus_is_literal_and_bound(project, configured_include):
    old_root = project[0]
    root = old_root.with_name(old_root.name + "+tag")
    old_root.rename(root)
    project = (root, *project[1:])
    header = root / "rtl/inc dir/defs.svh"
    # This is the first unintended search directory if a resolved path is split
    # at '+'. Its incompatible macro must never replace the declared include.
    old_root.mkdir()
    decoy = old_root / "defs.svh"
    decoy.write_text(chr(96) + "define EXPECTED 7\n")
    if configured_include:
        filelist = root / "rtl/files.f"
        filelist.write_text('-f "nested/child list.f"\n')
        config_path = root / "rat_config.json"
        config = json.loads(config_path.read_text())
        config["verification"] = {"include_dirs": ["rtl/inc dir"]}
        config_path.write_text(json.dumps(config))
    bench(root)
    result = invoke(project)
    assert result.returncode == 0, result.stdout + result.stderr
    record, = records(root)
    assert record["verdict"] == "PASS"
    assert "-I" + header.parent.as_posix() in record["compile_argv"]
    assert "-I" + old_root.as_posix() not in record["compile_argv"]
    assert record["sources"][str(header.resolve())] == hashlib.sha256(header.read_bytes()).hexdigest()
    assert str(decoy.resolve()) not in record["sources"]
    assert pending(root) == 0


def test_compile_only_and_invalid_hdl(project):
    root, _, _, _ = project
    source = bench(root)
    result = invoke(project, "--compile-only")
    assert result.returncode == 0, result.stdout + result.stderr
    assert records(root)[-1]["verdict"] == "COMPILED"
    assert not (Path(records(root)[-1]["outdir"]) / "run.log").exists()
    assert pending(root) == 1
    source.write_text("module tb; invalid syntax here; endmodule\n")
    assert invoke(project).returncode != 0
    assert records(root)[-1]["verdict"] == "FAIL"
    assert pending(root) == 1


@pytest.mark.parametrize("extra", [
    ("--run-only",), ("--sim", "verilator"), ("--tool-args", "-V"),
    ("--outdir", "../outside"), ("--outdir", r"C:relative"),
])
def test_unsupported_wrapper_routes_fail_closed(project, extra):
    root, _, _, _ = project
    bench(root)
    result = invoke(project, *extra)
    assert result.returncode != 0
    assert not (root / ".rat/state/verify-evidence.json").exists()


def test_managed_template_wrapper(project):
    root, bash, _, _ = project
    installer = REPO_ROOT / "skills/rat-init-project/scripts/install_project_templates.sh"
    result = subprocess.run([str(bash), str(installer), str(root)], cwd=root,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    bench(root)
    result = invoke(project, wrapper=root / "scripts/run_sim.sh")
    assert result.returncode == 0, result.stdout + result.stderr
    assert records(root)[-1]["verdict"] == "PASS"
    assert pending(root, root / "lib/verify_evidence.py") == 0


def test_native_experiment_sequential_reuse_and_isolated_outputs(project, monkeypatch):
    """The original wrapper owns one experiment from compile through evidence."""
    root, _, _, _ = project
    bench(root)
    monkeypatch.setenv("RAT_EXPERIMENT_ID", "trial-1")
    for experiment in ("trial-1", "trial-2", "trial-1"):
        monkeypatch.setenv("RAT_EXPERIMENT_ID", experiment)
        result = invoke(project, "--outdir", "sim/build space")
        assert result.returncode == 0, result.stdout + result.stderr
        record = records(root)[-1]
        assert record["verdict"] == "PASS"
        assert record["experiment_id"] == experiment
        assert Path(record["outdir"]).is_relative_to(root / "experiment" / experiment / "sim/build space")
        assert Path(record["log"]).is_file()
    assert len({record["outdir"] for record in records(root)}) == 3
    assert not (root / "sim/build space").exists()
    assert pending(root) == 0


def test_native_experiment_contention_and_distinct_owners(project, monkeypatch):
    """Keep actual native Icarus processes alive until the test releases them."""
    root, _, _, _ = project
    source = bench(root)
    source.write_text(source.read_text().replace(
        "integer seed, cycles;", "integer seed, cycles, gate;").replace(
        '$display("RAT_SIM_PASS");',
        'gate = $fopen("owner-ready", "w"); $fclose(gate);\n'
        '  gate = 0; while (gate == 0) begin #1; gate = $fopen("release", "r"); end\n'
        '  $fclose(gate); $display("RAT_SIM_PASS");'))
    monkeypatch.setenv("RAT_TOOL_TIMEOUT_SECONDS", "90")
    processes = []
    ready = []

    def start(name):
        command = [sys.executable, str(REPO_ROOT / "scripts/eda_runner.py"),
                   "simulate-iverilog", "--root", str(root), "--sim", "iverilog",
                   "--top", "tb", "--filelist", "rtl/files.f", "--source", "rtl/tb.sv",
                   "--define", "ENABLE_TEST", "--param", "WIDTH=8", "--seed", "7",
                   "--timeout-cycles", "10", "--outdir", "sim/build"]
        process = subprocess.Popen(command, cwd=root,
                                   env={**os.environ, "RAT_EXPERIMENT_ID": name},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        processes.append(process)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            markers = list((root / "experiment" / name).rglob("owner-ready"))
            if markers:
                ready.append(markers[0].parent)
                return process
            assert process.poll() is None, process.communicate()
            time.sleep(0.05)
        pytest.fail("native Icarus did not reach the release gate")

    try:
        first = start("trial-1")
        for duplicate in ("trial-1", "TRIAL-1"):
            monkeypatch.setenv("RAT_EXPERIMENT_ID", duplicate)
            result = invoke(project, "--outdir", "sim/build")
            assert result.returncode == 2, result.stdout + result.stderr
            assert "experiment already running" in result.stderr
        second = start("trial-2")
        assert first.poll() is None and second.poll() is None
        for directory in ready:
            (directory / "release").touch()
        for process in processes:
            stdout, stderr = process.communicate(timeout=25)
            assert process.returncode == 0, stdout + stderr
        evidence = records(root)
        assert sorted(item["experiment_id"] for item in evidence) == ["trial-1", "trial-2"]
        assert all(item["verdict"] == "PASS" for item in evidence)
    finally:
        for directory in ready:
            (directory / "release").touch()
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)


@pytest.mark.parametrize("outdir", ["experiment/trial-1/sim/build", "experiment/.rat-locks"])
def test_unowned_native_output_cannot_enter_experiment_namespace(project, outdir):
    root, _, _, _ = project
    bench(root)
    result = invoke(project, "--outdir", outdir)
    assert result.returncode == 2, result.stdout + result.stderr
    assert not (root / "experiment").exists()
    assert not (root / ".rat/state/verify-evidence.json").exists()


def test_unowned_native_output_cannot_enter_experiment_through_junction(project):
    root, _, _, _ = project
    bench(root)
    target = root / "experiment" / "trial-1"
    target.mkdir(parents=True)
    alias = root / "aliased output"
    linked = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(target)],
                            capture_output=True, text=True, timeout=15)
    assert linked.returncode == 0, linked.stdout + linked.stderr
    try:
        result = invoke(project, "--outdir", str(alias / "build"))
        assert result.returncode == 2, result.stdout + result.stderr
        assert not list(target.iterdir())
        assert not (root / ".rat/state/verify-evidence.json").exists()
    finally:
        alias.rmdir()


def clean_native(root, *options):
    return subprocess.run([sys.executable, str(REPO_ROOT / "scripts/eda_runner.py"),
                           "clean", "--root", str(root), "--local", *options],
                          cwd=root, capture_output=True, text=True, timeout=30)


def test_native_cleanup_requires_drained_owner_and_keeps_lock(project, monkeypatch):
    from scripts.rat_file_lock import locked_file

    root, _, _, _ = project
    bench(root)
    monkeypatch.setenv("RAT_EXPERIMENT_ID", "done")
    result = invoke(project)
    assert result.returncode == 0, result.stdout + result.stderr
    experiment = root / "experiment/done"
    lock = root / "experiment/.rat-locks/done.lock"
    original_lock = lock.stat()
    log = Path(records(root)[-1]["log"])
    assert log.is_file()
    with locked_file(lock, blocking=False):
        busy = clean_native(root, "--experiment", "DONE")
        assert busy.returncode != 0, busy.stdout + busy.stderr
        assert log.is_file()
    unknown = root / "experiment/unknown"
    unknown.mkdir()
    (unknown / "keep.txt").write_text("no verified owner")
    partial = clean_native(root, "--all")
    assert partial.returncode != 0, partial.stdout + partial.stderr
    assert "unknown" in partial.stderr
    assert not experiment.exists(), partial.stdout + partial.stderr
    assert (unknown / "keep.txt").read_text() == "no verified owner"
    assert os.path.samestat(original_lock, lock.stat())
    assert pending(root) == 1
    rerun = invoke(project)
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert os.path.samestat(original_lock, lock.stat())
    finished = clean_native(root, "--experiment", "done")
    assert finished.returncode == 0, finished.stdout + finished.stderr
    assert not experiment.exists()
    assert lock.is_file()


def test_native_abrupt_owner_exit_preserves_uncertain_experiment(project, monkeypatch):
    root, _, _, _ = project
    source = bench(root)
    source.write_text(source.read_text().replace(
        "integer seed, cycles;", "integer seed, cycles, gate;").replace(
        '$display("RAT_SIM_PASS");',
        'gate = $fopen("owner-ready", "w"); $fclose(gate);\n'
        '  gate = 0; while (gate == 0) begin #1; gate = $fopen("release", "r"); end\n'
        '  $fclose(gate); $display("RAT_SIM_PASS");'))
    monkeypatch.setenv("RAT_EXPERIMENT_ID", "aborted")
    monkeypatch.setenv("RAT_TOOL_TIMEOUT_SECONDS", "90")
    command = [sys.executable, str(REPO_ROOT / "scripts/eda_runner.py"),
               "simulate-iverilog", "--root", str(root), "--sim", "iverilog",
               "--top", "tb", "--filelist", "rtl/files.f", "--source", "rtl/tb.sv",
               "--define", "ENABLE_TEST", "--param", "WIDTH=8", "--seed", "7",
               "--timeout-cycles", "10", "--outdir", "sim/build"]
    process = subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    experiment = root / "experiment/aborted"
    ready = []
    try:
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            ready = list(experiment.rglob("owner-ready"))
            if ready:
                break
            assert process.poll() is None, process.communicate()
            time.sleep(0.05)
        assert ready and process.poll() is None, "native simulation never reached the gate"
        process.kill()
        process.communicate(timeout=15)
        assert process.returncode != 0
        # The kernel lock is released, but that is not a drain receipt.
        bench(root)
        denied = invoke(project)
        assert denied.returncode == 2, denied.stdout + denied.stderr
        assert ready[0].is_file()
        cleaned = clean_native(root, "--experiment", "aborted")
        assert cleaned.returncode != 0, cleaned.stdout + cleaned.stderr
        assert ready[0].is_file()
        recovery = recover_native(root, "aborted")
        assert recovery.returncode != 0, recovery.stdout + recovery.stderr
        assert "process-tree drain not confirmed" in recovery.stderr
        assert ready[0].is_file()
        assert not (root / ".rat/state/verify-evidence.json").exists()
        # A distinct ID remains usable; a quarantined experiment must not block the project.
        monkeypatch.setenv("RAT_EXPERIMENT_ID", "independent")
        other = invoke(project)
        assert other.returncode == 0, other.stdout + other.stderr
        assert records(root)[-1]["experiment_id"] == "independent"
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)
        for marker in ready:
            if marker.parent.is_dir():
                (marker.parent / "release").touch()


@pytest.mark.parametrize("removed_first", [False, True])
@pytest.mark.parametrize("operation", ["clean", "run"])
def test_native_drained_receipt_does_not_authorize_replaced_namespace(
        project, monkeypatch, removed_first, operation):
    """A previous owner's drain receipt cannot authorize a different directory."""
    root, _, _, _ = project
    bench(root)
    monkeypatch.setenv("RAT_EXPERIMENT_ID", "replaced")
    first = invoke(project)
    assert first.returncode == 0, first.stdout + first.stderr
    experiment = root / "experiment/replaced"
    if removed_first:
        removed = clean_native(root, "--experiment", "replaced")
        assert removed.returncode == 0, removed.stdout + removed.stderr
        assert not experiment.exists()
    else:
        experiment.rename(root / "preserved original")
    experiment.mkdir()
    sentinel = experiment / "unowned-data.txt"
    sentinel.write_text("must not be removed or adopted")
    if operation == "clean":
        result = clean_native(root, "--experiment", "replaced")
    else:
        result = invoke(project)
    assert result.returncode != 0, result.stdout + result.stderr
    assert sentinel.read_text() == "must not be removed or adopted"
    assert list(experiment.iterdir()) == [sentinel]
    assert len(records(root)) == 1


def recover_native(root, name):
    return subprocess.run([sys.executable, str(REPO_ROOT / "scripts/eda_runner.py"),
                           "recover", "--root", str(root), "--experiment", name],
                          cwd=root, capture_output=True, text=True, timeout=30)


def test_native_recovery_of_stranded_active_receipt(project, monkeypatch):
    """Synthetic checkpoint interruption, with real EDA and kernel lock."""
    from scripts.rat_file_lock import locked_file

    root, _, _, _ = project
    bench(root)
    monkeypatch.setenv("RAT_EXPERIMENT_ID", "stranded")
    result = invoke(project)
    assert result.returncode == 0, result.stdout + result.stderr
    experiment = root / "experiment/stranded"
    lock = root / "experiment/.rat-locks/stranded.lock"
    state_path = lock.with_suffix(".state.json")
    original_lock = lock.stat()
    evidence_path = root / ".rat/state/verify-evidence.json"
    evidence = evidence_path.read_bytes()
    receipt = json.loads(state_path.read_text())
    assert receipt["state"] == "drained"
    # Model interruption after a confirmed Job Object drain, before final
    # adapter publication. Do not simulate a new process or reboot here.
    receipt["state"] = "active"
    with locked_file(lock, blocking=False):
        state_path.write_text(json.dumps(receipt))
        denied = recover_native(root, "STRANDED")
        assert denied.returncode != 0, denied.stdout + denied.stderr
        assert json.loads(state_path.read_text()) == receipt
    denied = invoke(project)
    assert denied.returncode != 0, denied.stdout + denied.stderr
    assert evidence_path.read_bytes() == evidence
    recovery = recover_native(root, "stranded")
    assert recovery.returncode == 0, recovery.stdout + recovery.stderr
    recovered = json.loads(state_path.read_text())
    assert recovered["state"] == "drained"
    assert recovered["generation"] == receipt["generation"]
    assert os.path.samestat(original_lock, lock.stat())
    assert experiment.is_dir()
    assert evidence_path.read_bytes() == evidence
    assert recover_native(root, "stranded").returncode == 0
    rerun = invoke(project)
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert len(records(root)) == 2


def test_native_recovery_rejects_replaced_directory(project, monkeypatch):
    root, _, _, _ = project
    bench(root)
    monkeypatch.setenv("RAT_EXPERIMENT_ID", "stranded")
    result = invoke(project)
    assert result.returncode == 0, result.stdout + result.stderr
    experiment = root / "experiment/stranded"
    state_path = root / "experiment/.rat-locks/stranded.state.json"
    receipt = json.loads(state_path.read_text())
    receipt["state"] = "active"
    state_path.write_text(json.dumps(receipt))
    original = state_path.read_bytes()
    experiment.rename(root / "preserved original")
    experiment.mkdir()
    sentinel = experiment / "unowned-data.txt"
    sentinel.write_text("must not be adopted")
    recovery = recover_native(root, "stranded")
    assert recovery.returncode != 0, recovery.stdout + recovery.stderr
    assert state_path.read_bytes() == original
    assert sentinel.read_text() == "must not be adopted"
    assert len(records(root)) == 1


def native_hook(project, name, payload):
    """Call the original hook with native Windows paths and a fixture payload."""
    root, bash, _, _ = project
    result = subprocess.run(
        [str(bash), str(REPO_ROOT / "hooks" / name)],
        input=json.dumps(payload), cwd=root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def native_patch_event(project, sequence, patch, change):
    """Model Codex 0.175.0 hook delivery, not a live Codex session."""
    root, _, _, _ = project
    payload = {
        "session_id": "native-hook-fixture",
        "transcript_path": None,
        "cwd": str(root),
        "permission_mode": "default",
        "tool_name": "apply_patch",
        "tool_use_id": sequence,
        "tool_input": {"command": patch},
    }
    native_hook(project, "rtl-edit-tracker.sh", {**payload, "hook_event_name": "PreToolUse"})
    change()
    return native_hook(project, "rtl-edit-tracker.sh",
                       {**payload, "hook_event_name": "PostToolUse", "tool_response": "Success"})


def native_stop(project):
    root, _, _, _ = project
    return native_hook(project, "rtl-verify-stop-gate.sh", {
        "cwd": str(root), "session_id": "native-hook-fixture",
        "hook_event_name": "Stop", "stop_hook_active": False,
        "transcript_path": None, "permission_mode": "default",
    })


def test_codex_patch_tracks_native_hdl_and_stop_uses_real_evidence(project):
    root, _, _, _ = project
    track = root / ".rat/state/rtl-modified-files.txt"
    source = bench(root)
    track.unlink()
    assert invoke(project).returncode == 0
    assert native_stop(project).get("decision") != "block"
    patch = ('*** Begin Patch\n*** Update File: rtl/tb.sv\n@@\n'
             '-  $display("RAT_SIM_PASS");\n+  $fatal(1,"intentional mutation");\n*** End Patch\n')
    native_patch_event(project, "patch-mutation", patch, lambda: bench(root, fail=True))
    assert track.is_file(), "native apply_patch lost the HDL edit"
    assert track.read_text().splitlines() == ["rtl/tb.sv"]
    blocked = native_stop(project)
    assert blocked.get("decision") == "block", blocked
    assert "RTL Verify Gate" in blocked["reason"]
    failure = invoke(project)
    assert failure.returncode != 0, failure.stdout + failure.stderr
    assert records(root)[-1]["verdict"] == "FAIL"
    assert pending(root) == 1
    repair = ('*** Begin Patch\n*** Update File: rtl/tb.sv\n@@\n'
              '-  $fatal(1,"intentional mutation");\n+  $display("RAT_SIM_PASS");\n*** End Patch\n')
    native_patch_event(project, "patch-repair", repair, lambda: bench(root))
    result = invoke(project)
    assert result.returncode == 0, result.stdout + result.stderr
    assert records(root)[-1]["verdict"] == "PASS"
    assert native_stop(project).get("decision") != "block"
    assert not track.exists() or not track.read_text().strip()
    assert source.is_file()


def test_codex_patch_marks_phase_document_stale_without_hdl_edit(project):
    root, _, _, _ = project
    source = bench(root)
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    track = root / ".rat/state/rtl-modified-files.txt"
    track.unlink()
    doc = root / "docs/phase-3-uarch/port contract.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("data_o: 8 bits\n")
    patch = ("*** Begin Patch\n*** Update File: docs/phase-3-uarch/port contract.md\n@@\n"
             "-data_o: 8 bits\n+data_o: 9 bits\n*** End Patch\n")
    marker = root / ".rat/state/spec-cascade-stale-p3"
    native_patch_event(project, "patch-doc-noop", patch, lambda: None)
    assert not marker.exists()
    result = native_patch_event(project, "patch-doc", patch, lambda: doc.write_text("data_o: 9 bits\n"))
    assert marker.is_file(), result
    assert "SPEC CASCADE" in result["hookSpecificOutput"]["additionalContext"]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
    assert not track.exists()


def test_codex_validation_report_requires_fresh_measured_change(project):
    """Report payloads model a validator result; this is not semantic validation."""
    root, _, _, _ = project
    bench(root)
    report = root / "reviews/cross-phase-contract-validation.md"
    report.parent.mkdir()
    report.write_text("# Cross-Phase Contract Validation\n- Verdict: PASS\n")
    os.utime(report, (1000000, 1000000))
    doc = root / "docs/phase-3-uarch/port contract.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("data_o: 8 bits\n")
    native_patch_event(project, "validation-spec",
                       "*** Begin Patch\n*** Update File: docs/phase-3-uarch/port contract.md\n@@\n-data_o: 8 bits\n+data_o: 9 bits\n*** End Patch\n",
                       lambda: doc.write_text("data_o: 9 bits\n"))
    marker = root / ".rat/state/spec-cascade-stale-p3"
    assert marker.is_file()
    rel = "reviews/cross-phase-contract-validation.md"
    patch = ("*** Begin Patch\n*** Update File: " + rel +
             "\n@@\n-- Verdict: PASS\n+- Verdict: PASS\n*** End Patch\n")
    native_patch_event(project, "validation-noop", patch, lambda: None)
    assert marker.is_file(), "unchanged old PASS must not clear staleness"
    # Backdate marker in the fixture to avoid relying on the filesystem's
    # timestamp resolution or wall-clock sleeps in the freshness comparison.
    os.utime(marker, (1000001, 1000001))
    # A new timestamp alone is not a measured write of validation evidence.
    os.utime(report, (1000002, 1000002))
    native_patch_event(project, "validation-fresh-noop", patch, lambda: None)
    assert marker.is_file(), "touching an unchanged PASS must not resolve a paired edit"
    payload = {"cwd": str(root), "session_id": "native-hook-fixture",
               "tool_name": "Write", "tool_use_id": "validation-missing-pre",
               "hook_event_name": "PostToolUse", "tool_input": {"file_path": str(report)}}
    native_hook(project, "rtl-edit-tracker.sh", payload)
    assert marker.is_file(), "a paired report event without its pre snapshot must not resolve"
    failed = "# Cross-Phase Contract Validation\n- Verdict: FAIL\n"
    native_patch_event(project, "validation-fail",
                       patch.replace("+- Verdict: PASS", "+- Verdict: FAIL"),
                       lambda: report.write_text(failed))
    assert marker.is_file(), "FAIL must preserve staleness"
    good = "# Cross-Phase Contract Validation\n- Verdict: PASS\n- Evidence: revised contract\n"
    repaired = patch.replace("-- Verdict: PASS", "-- Verdict: FAIL").replace(
        "+- Verdict: PASS", "+- Verdict: PASS\n+- Evidence: revised contract")
    result = native_patch_event(project, "validation-pass", repaired, lambda: report.write_text(good))
    assert not marker.exists(), result
    assert "SPEC CASCADE RESOLVED" in result["hookSpecificOutput"]["additionalContext"]


def test_codex_mixed_spec_and_report_patch_does_not_resolve_staleness(project):
    root, _, _, _ = project
    bench(root)
    doc = root / "docs/phase-3-uarch/port contract.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("data_o: 8 bits\n")
    report = root / "reviews/cross-phase-contract-validation.md"
    report.parent.mkdir()
    report.write_text("- Verdict: FAIL\n")
    patch = ("*** Begin Patch\n*** Update File: docs/phase-3-uarch/port contract.md\n@@\n"
             "-data_o: 8 bits\n+data_o: 9 bits\n"
             "*** Update File: reviews/cross-phase-contract-validation.md\n@@\n"
             "-- Verdict: FAIL\n+- Verdict: PASS\n*** End Patch\n")

    def change():
        doc.write_text("data_o: 9 bits\n")
        report.write_text("- Verdict: PASS\n")

    result = native_patch_event(project, "validation-mixed", patch, change)
    assert (root / ".rat/state/spec-cascade-stale-p3").is_file(), result
    assert "SPEC CASCADE RESOLVED" not in result.get("hookSpecificOutput", {}).get("additionalContext", "")


def native_spawn_payload(root, call_id, role):
    """Codex 0.175.0 V1 function-tool hook fixture; no worker is actually launched."""
    return {
        "cwd": str(root),
        "session_id": "native-spawn-fixture",
        "transcript_path": None,
        "permission_mode": "default",
        "tool_name": "spawn_agent",
        "tool_use_id": call_id,
        "tool_input": {"agent_type": role, "message": "Synthetic RTL implementation task",
                       "fork_context": False},
    }


def test_native_codex_spawn_context_and_success_audit(project):
    root, _, _, _ = project
    sid = "native-spawn-fixture"
    native_hook(project, "rtl-audit-init.sh", {
        "cwd": str(root), "session_id": sid, "hook_event_name": "SessionStart",
        "source": "startup", "transcript_path": None, "permission_mode": "default",
    })
    audit = root / ".rat/audit" / sid
    trace = audit / "trace.jsonl"
    initial = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [entry["event"] for entry in initial] == ["session_start"]
    manifest = root / ".rat/state/spawn-context.json"
    call = native_spawn_payload(root, "spawn-rtl-001", "rtl-agent-team:p4-implement-orchestrator")
    native_hook(project, "rtl-spawn-context.sh", {**call, "hook_event_name": "PreToolUse"})
    assert manifest.is_file(), "native agent_type did not initialize spawn context"
    context = json.loads(manifest.read_text())
    assert context["pipeline"]["current_phase"] == 4
    assert context["pipeline"]["skill_invoked"] == "rtl-p4-implement"
    assert Path(context["project_root"]).resolve() == root.resolve()
    start = [json.loads(line) for line in trace.read_text().splitlines()][-1]
    assert start["event"] == "spawn_start"
    assert start["agent"] == "p4-implement-orchestrator"
    assert start["status"] == "started"
    assert start["tool_use_id"] == call["tool_use_id"]
    assert any("Synthetic RTL implementation task" in prompt.read_text()
               for prompt in (audit / "prompts").glob("*.md"))
    result = native_hook(project, "rtl-audit-spawn-complete.sh", {
        **call, "hook_event_name": "PostToolUse",
        "tool_response": json.dumps({"agent_id": "00000000-0000-4000-8000-000000000001",
                                     "nickname": "fixture"}),
    })
    assert result["hookSpecificOutput"]["additionalContext"] == "[SPAWN OK] p4-implement-orchestrator"
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [event["event"] for event in events] == ["session_start", "spawn_start", "spawn_complete"]
    assert [event["seq"] for event in events] == [1, 2, 3]
    assert events[-1]["agent"] == start["agent"]
    assert events[-1]["status"] == "success"
    assert events[-1]["tool_use_id"] == start["tool_use_id"]
    assert events[-1]["agent_id"] == "00000000-0000-4000-8000-000000000001"
    assert start["spawn_api"] == events[-1]["spawn_api"] == "v1"
    assert "task_name" not in events[-1]
    before = trace.read_bytes()
    # A replay or a successful-looking result without the corresponding start
    # must not create another success receipt.
    for call_id in (call["tool_use_id"], "orphan-success"):
        replay = native_hook(project, "rtl-audit-spawn-complete.sh", {
            **call, "tool_use_id": call_id, "hook_event_name": "PostToolUse",
            "tool_response": json.dumps({"agent_id": "00000000-0000-4000-8000-000000000001"}),
        })
        assert "SPAWN OK" not in replay.get("hookSpecificOutput", {}).get("additionalContext", "")
        assert trace.read_bytes() == before


def test_native_codex_spawn_does_not_invent_rat_attribution_or_success(project):
    root, _, _, _ = project
    sid = "native-spawn-fixture"
    native_hook(project, "rtl-audit-init.sh", {
        "cwd": str(root), "session_id": sid, "hook_event_name": "SessionStart",
        "source": "startup", "transcript_path": None, "permission_mode": "default",
    })
    trace = root / ".rat/audit" / sid / "trace.jsonl"
    original = trace.read_bytes()
    manifest = root / ".rat/state/spawn-context.json"
    for role in ("default", "other-plugin:p4-implement-orchestrator", "p4-implement-orchestrator",
                 "rtl-agent-team:nonexistent-fixture-role"):
        call = native_spawn_payload(root, "unrelated-" + role.replace(":", "-"), role)
        # Native tool events must not use a Claude-only field to spoof attribution.
        call["tool_input"]["subagent_type"] = "rtl-agent-team:p4-implement-orchestrator"
        native_hook(project, "rtl-spawn-context.sh", {**call, "hook_event_name": "PreToolUse"})
        native_hook(project, "rtl-audit-spawn-complete.sh", {
            **call, "hook_event_name": "PostToolUse",
            "tool_response": json.dumps({"agent_id": "00000000-0000-4000-8000-000000000002",
                                         "nickname": None}),
        })
        assert not manifest.exists(), role
        assert trace.read_bytes() == original, role
    failed = native_spawn_payload(root, "spawn-failed", "rtl-agent-team:rtl-coder")
    # Failure text is a conservative negative control; the real host may omit
    # PostToolUse on a failed spawn entirely.
    result = native_hook(project, "rtl-audit-spawn-complete.sh", {
        **failed, "hook_event_name": "PostToolUse",
        "tool_response": "collab spawn failed: fixture failure",
    })
    assert "SPAWN OK" not in result.get("hookSpecificOutput", {}).get("additionalContext", "")
    assert trace.read_bytes() == original


@pytest.mark.parametrize("with_nickname", [False, True])
def test_native_codex_v2_spawn_uses_task_identity(project, with_nickname):
    """Default-namespace Codex 0.175.0 V2 event fixture, not live delegation."""
    root, _, _, _ = project
    sid = "native-spawn-fixture"
    native_hook(project, "rtl-audit-init.sh", {
        "cwd": str(root), "session_id": sid, "hook_event_name": "SessionStart",
        "source": "startup", "transcript_path": None, "permission_mode": "default",
    })
    trace = root / ".rat/audit" / sid / "trace.jsonl"
    call = native_spawn_payload(root, "spawn-v2-001", "rtl-agent-team:p4-implement-orchestrator")
    call["tool_input"].pop("fork_context")
    call["tool_input"].update(task_name="rtl_impl", fork_turns="none")
    native_hook(project, "rtl-spawn-context.sh", {**call, "hook_event_name": "PreToolUse"})
    manifest = root / ".rat/state/spawn-context.json"
    assert manifest.is_file(), "native V2 role must initialize context"
    assert json.loads(manifest.read_text())["pipeline"]["current_phase"] == 4
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [entry["event"] for entry in events] == ["session_start", "spawn_start"]
    assert events[-1]["spawn_api"] == "v2"
    assert events[-1]["requested_task_name"] == "rtl_impl"
    before = trace.read_bytes()

    def complete(response, **overrides):
        return native_hook(project, "rtl-audit-spawn-complete.sh", {
            **call, "hook_event_name": "PostToolUse", **overrides,
            "tool_response": json.dumps(response),
        })

    # Wrong returned task, mismatched V1 result, and orphan receipt must not
    # consume the pending start or manufacture success.
    for invalid in (
        {"task_name": "/root/unrelated"},
        {"task_name": "rtl_impl"},
        {"task_name": "/root/root/rtl_impl"},
        {"task_name": "/root/../rtl_impl"},
        {"agent_id": "00000000-0000-4000-8000-000000000001"},
        {"task_name": "/root/rtl_impl", "agent_id": "00000000-0000-4000-8000-000000000001"},
    ):
        result = complete(invalid)
        assert "SPAWN OK" not in result.get("hookSpecificOutput", {}).get("additionalContext", "")
        assert trace.read_bytes() == before
    # Even well-formed responses cannot change the pending request or API.
    for modified_input, invalid_response in (
        ({**call["tool_input"], "task_name": "other"}, {"task_name": "/root/other"}),
        ({"agent_type": call["tool_input"]["agent_type"],
          "message": call["tool_input"]["message"], "fork_context": False},
         {"agent_id": "00000000-0000-4000-8000-000000000001"}),
    ):
        result = complete(invalid_response, tool_input=modified_input)
        assert "SPAWN OK" not in result.get("hookSpecificOutput", {}).get("additionalContext", "")
        assert trace.read_bytes() == before

    canonical_task = "/root/parent/rtl_impl" if with_nickname else "/root/rtl_impl"
    response = {"task_name": canonical_task}
    if with_nickname:
        response["nickname"] = "fixture"
    orphan = complete(response, tool_use_id="v2-orphan")
    assert "SPAWN OK" not in orphan.get("hookSpecificOutput", {}).get("additionalContext", "")
    assert trace.read_bytes() == before

    result = complete(response)
    assert result.get("hookSpecificOutput", {}).get("additionalContext") == (
        "[SPAWN OK] p4-implement-orchestrator"
    )
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [entry["event"] for entry in events] == ["session_start", "spawn_start", "spawn_complete"]
    assert [entry["seq"] for entry in events] == [1, 2, 3]
    assert events[-1]["agent"] == "p4-implement-orchestrator"
    assert events[-1]["tool_use_id"] == call["tool_use_id"]
    assert events[-1]["task_name"] == canonical_task
    assert events[-1]["spawn_api"] == "v2"
    assert events[-1]["requested_task_name"] == "rtl_impl"
    assert events[-1]["status"] == "success"
    assert "agent_id" not in events[-1]
    completed = trace.read_bytes()
    replay = complete(response)
    assert "SPAWN OK" not in replay.get("hookSpecificOutput", {}).get("additionalContext", "")
    assert trace.read_bytes() == completed


def test_native_windows_explicit_phase_entry(project, monkeypatch):
    """Run the actual entry command in Git Bash, not a live Codex delegation."""
    root, bash, _, _ = project
    sid = "00000000-0000-4000-8000-000000000003"
    monkeypatch.setenv("CODEX_THREAD_ID", sid)
    monkeypatch.setenv("RAT_PROJECT_ROOT", str(root))
    monkeypatch.setenv("HOME", str(root / "fixture home"))
    monkeypatch.setenv("RTL_FORCE_PYTHON_PARSER", "1")
    monkeypatch.delenv("RTL_FORCE_JSON_FALLBACK", raising=False)
    monkeypatch.setenv("RAT_STOP_BLOCK_LIMIT", "3")
    marker = root / ".claude/rules/rtl-coding-conventions.md"
    marker.parent.mkdir(parents=True)
    marker.write_text("# Fixture conventions\n", encoding="utf-8")
    state = root / ".rat/state"
    prior = state / "compliance-report.json"
    prior.write_text('{"verdict":"PASS","phase":"previous"}', encoding="utf-8")
    native_hook(project, "rtl-audit-init.sh", {
        "cwd": str(root), "session_id": sid, "hook_event_name": "SessionStart",
        "source": "startup", "transcript_path": None, "permission_mode": "default",
    })
    trace = root / ".rat/audit" / sid / "trace.jsonl"

    def enter(skill):
        return subprocess.run(
            [str(bash), str(REPO_ROOT / "hooks/rtl-skill-expansion.sh"),
             "--native-entry", "rtl-agent-team:" + skill],
            cwd=root, input="", text=True, capture_output=True, timeout=30,
        )

    snapshot = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
    before = trace.read_bytes()
    denied = enter("rtl-p5b-silicon-validation")
    assert denied.returncode != 0, denied.stdout + denied.stderr
    assert "P5A" in denied.stdout + denied.stderr
    assert {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()} == snapshot
    assert trace.read_bytes() == before

    accepted = enter("rtl-p4-rapid-impl")
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    output = json.loads(accepted.stdout)
    assert output["hookSpecificOutput"]["hookEventName"] == "RatExplicitSkillEntry"
    assert "[RTL Skill Completion Loop ACTIVATED]" in output["hookSpecificOutput"]["additionalContext"]
    assert not prior.exists()
    assert (state / "p4-state.json").is_file()
    assert json.loads((state / "compliance-state.json").read_text())["phase"] == "rtl-p4-rapid-impl"
    manifest = json.loads((state / "spawn-context.json").read_text())
    assert manifest["pipeline"]["current_phase"] == 4
    assert manifest["pipeline"]["skill_invoked"] == "rtl-p4-rapid-impl"
    assert Path(manifest["project_root"]).resolve() == root.resolve()
    active = state / "skill-active.json"
    completion = json.loads(active.read_text())
    assert completion["skill"] == "rtl-p4-rapid-impl"
    assert completion["all_complete"] is False
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert [entry["event"] for entry in events] == ["session_start", "skill_entry"]
    assert events[-1]["agent"] == "rtl-p4-rapid-impl"
    assert events[-1]["phase"] == 4

    stop = native_hook(project, "rtl-skill-completion-gate.sh", {
        "cwd": str(root), "session_id": sid, "turn_id": "entry-fixture-turn",
        "hook_event_name": "Stop", "stop_hook_active": False,
        "transcript_path": None, "permission_mode": "default",
    })
    assert stop.get("decision") == "block", stop
    assert "remaining criteria" in stop["reason"]
    assert active.is_file(), "pending completion state must remain active"


def test_native_windows_spawn_manifest_owner_and_trace_isolation(project):
    root, _, _, _ = project
    owner = "00000000-0000-4000-8000-000000000001"
    other = "00000000-0000-4000-8000-000000000002"
    state = root / ".rat/state"
    for sid in (owner, other):
        native_hook(project, "rtl-audit-init.sh", {
            "cwd": str(root), "session_id": sid, "hook_event_name": "SessionStart",
            "source": "startup", "transcript_path": None, "permission_mode": "default",
        })
    active = state / "skill-active.json"
    active.write_text(json.dumps({"skill": "rtl-p4-rapid-impl", "owner_session_id": owner,
                                  "active": True, "all_complete": False, "iteration": 3}))
    manifest = state / "spawn-context.json"
    manifest.write_text('{"fixture":"owner manifest"}')
    owner_trace = root / ".rat/audit" / owner / "trace.jsonl"
    foreign_trace = root / ".rat/audit" / other / "trace.jsonl"

    def snapshot():
        return {p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in (root / ".rat").rglob("*") if p.is_file()}

    call = {**native_spawn_payload(root, "shared-call", "rtl-agent-team:p4-rtl-sanity-orchestrator"),
            "hook_event_name": "PreToolUse", "session_id": owner}
    before = snapshot()
    denied = native_hook(project, "rtl-spawn-context.sh", {**call, "session_id": other})
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert snapshot() == before
    accepted = native_hook(project, "rtl-spawn-context.sh", call)
    assert accepted == {"continue": True}
    assert json.loads(manifest.read_text())["pipeline"]["skill_invoked"] == "rtl-p4-rapid-impl"
    after = snapshot()
    replay = native_hook(project, "rtl-spawn-context.sh", call)
    assert replay["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert snapshot() == after
    response = {"hook_event_name": "PostToolUse", "tool_response": json.dumps({
        "agent_id": "00000000-0000-4000-8000-000000000003",
    })}
    orphan = native_hook(project, "rtl-audit-spawn-complete.sh",
                         {**call, **response, "session_id": other})
    assert "SPAWN OK" not in orphan.get("hookSpecificOutput", {}).get("additionalContext", "")
    assert snapshot() == after
    worker = {**native_spawn_payload(root, "shared-call", "rtl-agent-team:rtl-coder"),
              "hook_event_name": "PreToolUse", "session_id": other}
    assert native_hook(project, "rtl-spawn-context.sh", worker) == {"continue": True}
    assert "SPAWN OK" in native_hook(
        project, "rtl-audit-spawn-complete.sh", {**worker, **response},
    )["hookSpecificOutput"]["additionalContext"]
    assert owner_trace.read_bytes() == after[owner_trace.relative_to(root)][0]
    assert (manifest.read_bytes(), manifest.stat().st_mtime_ns) == after[manifest.relative_to(root)]
    assert "SPAWN OK" in native_hook(
        project, "rtl-audit-spawn-complete.sh", {**call, **response},
    )["hookSpecificOutput"]["additionalContext"]
    for trace in (owner_trace, foreign_trace):
        assert [json.loads(line)["event"] for line in trace.read_text().splitlines()] == [
            "session_start", "spawn_start", "spawn_complete",
        ]
    assert not (root / ".rat/phase-entry.lock").exists()


@pytest.mark.parametrize("alias", ["hardlink", "junction"])
def test_native_windows_audit_rejects_physical_alias(project, alias):
    root, _, _, _ = project
    owner = "00000000-0000-4000-8000-000000000001"
    other = "00000000-0000-4000-8000-000000000002"
    for sid in (owner, other):
        native_hook(project, "rtl-audit-init.sh", {
            "cwd": str(root), "session_id": sid, "hook_event_name": "SessionStart",
            "source": "startup", "transcript_path": None, "permission_mode": "default",
        })
    call = {**native_spawn_payload(root, "hardlink-call", "rtl-agent-team:rtl-coder"),
            "hook_event_name": "PreToolUse", "session_id": owner}
    assert native_hook(project, "rtl-spawn-context.sh", call) == {"continue": True}
    audit = root / ".rat/audit"
    original = audit / owner / "trace.jsonl"
    foreign = audit / other
    before = original.read_bytes()
    if alias == "hardlink":
        (foreign / "trace.jsonl").unlink()
        os.link(original, foreign / "trace.jsonl")
    else:
        import shutil
        shutil.rmtree(foreign)
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(foreign), str(original.parent)],
                                capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
    response = {**call, "hook_event_name": "PostToolUse", "tool_response": json.dumps({
        "agent_id": "00000000-0000-4000-8000-000000000003",
    })}
    try:
        result = native_hook(project, "rtl-audit-spawn-complete.sh", {**response, "session_id": other})
        assert "SPAWN OK" not in result.get("hookSpecificOutput", {}).get("additionalContext", "")
        assert original.read_bytes() == before
    finally:
        if alias == "hardlink":
            (foreign / "trace.jsonl").unlink()
        else:
            os.rmdir(foreign)
    result = native_hook(project, "rtl-audit-spawn-complete.sh", response)
    assert "SPAWN OK" in result["hookSpecificOutput"]["additionalContext"]
