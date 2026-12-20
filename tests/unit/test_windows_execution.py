"""Native Windows Job Object and local EDA runner contract tests."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from tests.conftest import REPO_ROOT

pytestmark = pytest.mark.skipif(os.name != "nt", reason="native Windows execution")

sys.path.insert(0, str(REPO_ROOT / "scripts"))
from verify_evidence import process_identity  # noqa: E402


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "RAT project with spaces"
    root.mkdir()
    (root / "rat_config.json").write_text(json.dumps({"execution": {"backend": "local"}}))
    for name in ("RAT_CONTEXT_TOOL", "RAT_EXPERIMENT_ID", "RAT_REMOTE_ACTIVE",
                 "RAT_EXECUTION_LOCAL", "RAT_TOOL_TIMEOUT_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    return root


def command(root, *argv, timeout=10, stall=0):
    return [sys.executable, str(REPO_ROOT / "scripts/eda_runner.py"), "run",
            "--root", str(root), "--log", str(root / "tool.log"),
            "--timeout", str(timeout), "--stall", str(stall), "--", *map(str, argv)]


def invoke(root, *argv, timeout=10, stall=0):
    return subprocess.run(command(root, *argv, timeout=timeout, stall=stall),
                          cwd=root, capture_output=True, timeout=25)


def receipt(root):
    return json.loads((root / "tool.log.result.json").read_text())


def eventually(check, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.03)
    assert check()


def test_literal_arguments_environment_and_exit(project, monkeypatch):
    monkeypatch.setenv("RAT_TEST_VALUE", "value \u03b1 with spaces")
    (project / "rat_config.json").write_text(json.dumps({
        "execution": {"backend": "local"},
        "tools": {"lint": {"fixture": {"path": sys.executable, "license_wait_args": ["-u"]}}},
    }))
    script = ("import json,os,sys;"
              "print(json.dumps([sys.argv[1:],os.getcwd(),os.environ['RAT_TEST_VALUE'],"
              "os.environ['RAT_PROJECT_ROOT'],sys.stdin.read()]));"
              "print('stderr bytes',file=sys.stderr,flush=True);sys.exit(17)")
    args = ["a b", 'literal"quote', "tail\\", "&|<>", ""]
    result = invoke(project, "fixture", "-c", script, *args)
    assert result.returncode == 17, result.stderr
    lines = result.stdout.splitlines()
    assert json.loads(lines[0]) == [args, str(project), "value \u03b1 with spaces", str(project), ""]
    assert lines[1] == b"stderr bytes"
    assert (project / "tool.log").read_bytes() == result.stdout
    report = receipt(project)
    assert report["exit_code"] == 17 and report["termination"] == "exit"
    assert report["console_complete"] is True


def test_output_is_streamed_before_exit(project):
    runner = subprocess.Popen(command(project, sys.executable, "-u", "-c",
                                      "import time; print('first'); time.sleep(2); print('last')"),
                              cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        log = project / "tool.log"
        eventually(lambda: log.exists() and b"first" in log.read_bytes())
        assert runner.poll() is None
        stdout, stderr = runner.communicate(timeout=15)
        assert runner.returncode == 0, stderr
        assert stdout.splitlines() == [b"first", b"last"]
        assert receipt(project)["termination"] == "exit"
    finally:
        if runner.poll() is None:
            runner.kill()
        runner.communicate(timeout=10)


@pytest.mark.parametrize("mode,timeout,stall,status,termination", [
    ("silent", 1.5, 0, 124, "TIMEOUT"),
    ("closed", 1.5, 0, 124, "TIMEOUT"),
    ("continuous", 1.5, 0, 124, "TIMEOUT"),
    ("silent", 10, 0.8, 125, "STALL"),
])
def test_limits_with_or_without_output(project, mode, timeout, stall, status, termination):
    if mode == "closed":
        script = "import os,time; os.close(1); os.close(2); time.sleep(30)"
    elif mode == "continuous":
        script = "import time\nwhile True:\n print('working',flush=True)\n time.sleep(.025)"
    else:
        script = "import time; print('started',flush=True); time.sleep(30)"
    result = invoke(project, sys.executable, "-c", script, timeout=timeout, stall=stall)
    assert result.returncode == status, result.stderr
    assert ("RAT_" + termination).encode() in result.stdout
    report = receipt(project)
    assert report["exit_code"] == status and report["termination"] == termination
    assert report["elapsed_seconds"] < timeout + 6


def descendant_script(root, parent_exits):
    pidfile = root / "descendant.json"
    child = ("import os,time; os.close(1); os.close(2); time.sleep(30)")
    code = ("import os,subprocess,sys,json,time;"
            f"p=subprocess.Popen([sys.executable,'-c',{child!r}]);"
            f"open({str(pidfile)!r},'w').write(json.dumps([os.getpid(),p.pid]));"
            "print('spawned',flush=True);")
    return code + ("" if parent_exits else "time.sleep(30)")


def test_timeout_covers_descendant_after_root_exit(project):
    result = invoke(project, sys.executable, "-c", descendant_script(project, True), timeout=2.5)
    assert result.returncode == 124, result.stderr
    pids = json.loads((project / "descendant.json").read_text())
    for pid in pids:
        eventually(lambda: not process_identity(pid))
    assert receipt(project)["termination"] == "TIMEOUT"


def test_abrupt_runner_exit_closes_private_job(project):
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    runner = subprocess.Popen(command(project, sys.executable, "-c", descendant_script(project, False), timeout=20),
                              cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        pidfile = project / "descendant.json"
        eventually(lambda: pidfile.exists() and pidfile.stat().st_size > 0)
        pids = json.loads(pidfile.read_text())
        assert all(process_identity(pid) for pid in pids)
        runner.kill()
        runner.communicate(timeout=10)
        for pid in pids:
            eventually(lambda: not process_identity(pid))
        assert unrelated.poll() is None
    finally:
        for process in (runner, unrelated):
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)


@pytest.mark.parametrize("backend", ["docker", "ssh", "lsf"])
def test_unsupported_backend_does_not_launch(project, backend):
    (project / "rat_config.json").write_text(json.dumps({"execution": {"backend": backend}}))
    result = invoke(project, sys.executable, "-c", "print('unexpected execution')")
    assert result.returncode == 2
    assert b"only local executable arguments" in result.stderr
    assert b"unexpected execution" not in result.stdout
    assert not (project / "tool.log.result.json").exists()


def test_batch_and_missing_executable_fail_closed(project):
    batch = project / "do not execute.cmd"
    batch.write_text("@echo unexpected execution\n")
    for executable in (batch, project / "missing.exe"):
        result = invoke(project, executable)
        assert result.returncode == 2
        assert b"unexpected execution" not in result.stdout
        assert not (project / "tool.log.result.json").exists()


def test_job_attribute_failure_does_not_start_target(project, monkeypatch):
    import ctypes
    import rat_windows_process as native

    api = native._kernel()
    update = api.UpdateProcThreadAttribute

    def reject_job(*args):
        if args[2] == 0x2000D:
            ctypes.set_last_error(5)  # ERROR_ACCESS_DENIED
            return False
        return update(*args)

    monkeypatch.setattr(api, "UpdateProcThreadAttribute", reject_job)
    monkeypatch.setattr(native, "_kernel", lambda: api)
    sentinel = project / "unexpected-launch"
    with pytest.raises(OSError):
        native.execute_windows([sys.executable, "-c", f"open({str(sentinel)!r},'w').close()"],
                               project / "tool.log", 5, 0, cwd=project)
    assert not sentinel.exists()


def test_blocked_stdout_does_not_prevent_timeout(project):
    pidfile = project / "flood.pid"
    script = (f"import os,time; open({str(pidfile)!r},'w').write(str(os.getpid()));"
              "\nwhile True:\n os.write(1,b'x'*8192)\n time.sleep(.003)")
    runner = subprocess.Popen(command(project, sys.executable, "-c", script, timeout=2.5),
                              cwd=project, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        # Deliberately do not consume either pipe while waiting for the runner.
        assert runner.wait(timeout=12) == 124
        stdout, stderr = runner.communicate(timeout=10)
        report = receipt(project)
        assert report["exit_code"] == 124 and report["termination"] == "TIMEOUT"
        assert report["console_complete"] is False
        log = (project / "tool.log").read_bytes()
        assert b"RAT_TIMEOUT" in log
        assert len(log) > len(stdout)
        eventually(lambda: not process_identity(int(pidfile.read_text())))
    finally:
        if runner.poll() is None:
            runner.kill()
        runner.communicate(timeout=10)


def test_failed_launch_invalidates_prior_receipt(project):
    successful = invoke(project, sys.executable, "-c", "print('first run')")
    assert successful.returncode == 0, successful.stderr
    assert receipt(project)["exit_code"] == 0
    failed = invoke(project, project / "missing.exe")
    assert failed.returncode == 2, failed.stderr
    assert not (project / "tool.log.result.json").exists()


@pytest.mark.parametrize("timeout,stall", [(float("nan"), 0), (float("inf"), 0),
                                          (10, float("nan")), (10, float("inf"))])
def test_nonfinite_limits_do_not_start_tool(project, timeout, stall):
    sentinel = project / "unexpected-launch"
    result = invoke(project, sys.executable, "-c", f"open({str(sentinel)!r},'w').close()",
                    timeout=timeout, stall=stall)
    assert result.returncode == 2, result.stderr
    assert not sentinel.exists()
    assert not (project / "tool.log.result.json").exists()


def test_unowned_run_cannot_use_experiment_lock_as_log(project):
    lock = project / "experiment/.rat-locks/trial-1.lock"
    lock.parent.mkdir(parents=True)
    lock.write_bytes(b"keep lock bytes")
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/eda_runner.py"), "run",
         "--root", str(project), "--log", str(lock), "--timeout", "10",
         "--", sys.executable, "-c", "from pathlib import Path; Path('executed').touch()"],
        cwd=project, capture_output=True, timeout=25)
    assert result.returncode == 2, result.stdout + result.stderr
    assert lock.read_bytes() == b"keep lock bytes"
    assert not (project / "executed").exists()
    assert not lock.with_suffix(".lock.result.json").exists()


@pytest.mark.parametrize("linked_target", ["tool.log", "tool.log.result.json"])
def test_unowned_run_refuses_hardlinked_experiment_log_or_receipt(project, linked_target):
    owned = project / "experiment/trial-1/run.log"
    owned.parent.mkdir(parents=True)
    owned.write_bytes(b"keep owned experiment bytes")
    log = project / "tool.log"
    receipt_path = project / "tool.log.result.json"
    target = project / linked_target
    other = receipt_path if target == log else log
    other.write_bytes(b"keep existing output bytes")
    os.link(owned, target)
    assert target.samefile(owned)
    result = invoke(project, sys.executable, "-c", "from pathlib import Path; Path('executed').touch()")
    assert result.returncode == 2, result.stdout + result.stderr
    assert target.samefile(owned)
    assert owned.read_bytes() == target.read_bytes() == b"keep owned experiment bytes"
    assert other.read_bytes() == b"keep existing output bytes"
    assert not (project / "executed").exists()
