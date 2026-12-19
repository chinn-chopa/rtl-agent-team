"""Native Windows verify-run contracts using trusted synthetic project runners."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tests.conftest import REPO_ROOT

pytestmark = pytest.mark.skipif(os.name != "nt", reason="native Windows verify-run")


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project with spaces"
    (root / ".rat/state").mkdir(parents=True)
    (root / "rtl/nested").mkdir(parents=True)
    (root / "rtl/header files").mkdir()
    (root / "rtl/top.sv").write_text(chr(96) + 'include "defs.svh"\nmodule dut; endmodule\n')
    (root / "rtl/header files/defs.svh").write_text("\n")
    (root / "rtl/files.f").write_text('+incdir+"header files"\n-f "nested/child list.f"\n')
    (root / "rtl/nested/child list.f").write_text(f'"{(root / "rtl/top.sv").as_posix()}"\n')
    (root / "rat_config.json").write_text(json.dumps({"execution": {"backend": "local"}}))
    (root / ".rat/state/rtl-modified-files.txt").write_text("rtl/top.sv\n")
    for name in ("RAT_CONTEXT_TOOL", "RAT_EXPERIMENT_ID", "RAT_REMOTE_ACTIVE", "RAT_EXECUTION_LOCAL",
                 "RAT_TOOL_TIMEOUT_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    return root


def script(root, body):
    path = root / "regression script.py"
    path.write_text(body, encoding="utf-8")
    return path


def verify(root, *argv, options=(), inputs=("-f", "rtl/files.f")):
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/eda_runner.py"), "verify-run",
         "--root", str(root), *inputs, *options, "--", *map(str, argv)],
        cwd=root, capture_output=True, text=True, timeout=30,
    )


def index(root):
    return root / ".rat/state/verify-evidence.json"


def record(root):
    return json.loads(index(root).read_text())["runs"][-1]


def pending(root):
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"), "unverified",
         "--root", str(root), "--track", str(root / ".rat/state/rtl-modified-files.txt")],
        cwd=root, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode in (0, 1), result.stderr
    return result.returncode


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_windows_verify_run_binds_actual_executable_and_inputs(project, monkeypatch):
    runner = script(project, "import sys\nfrom pathlib import Path\n"
                    "assert sys.argv[1:] == ['suite with spaces', 'a\"b', '']\n"
                    "assert 'module dut;' in Path('rtl/top.sv').read_text()\n"
                    "print('RAT_SIM_PASS')\n")
    executable = Path(sys.executable).resolve()
    monkeypatch.setenv("PATH", str(executable.parent) + os.pathsep + os.environ["PATH"])
    (project / executable.name).write_bytes(b"not the executable on PATH")
    result = verify(project, executable.name, "-u", runner.name, "suite with spaces", 'a"b', "")
    assert result.returncode == 0, result.stdout + result.stderr
    saved = record(project)
    assert saved["verdict"] == "PASS"
    assert saved["execution_platform"] == "win32"
    assert saved["argv"] == [str(executable), "-u", runner.name, "suite with spaces", 'a"b', ""]
    assert saved["requested_argv"][0] == executable.name
    assert saved["runner_executable"] == str(executable)
    assert saved["runner_files"] == [runner.name]
    for path in (executable, runner, project / "rtl/top.sv", project / "rtl/files.f",
                 project / "rtl/nested/child list.f", project / "rtl/header files/defs.svh"):
        assert saved["sources"][str(path.resolve())] == digest(path)
    assert str((project / executable.name).resolve()) not in saved["sources"]
    assert pending(project) == 0

    incomplete = json.loads(index(project).read_text())
    del incomplete["runs"][0]["sources"][str(executable)]
    index(project).write_text(json.dumps(incomplete))
    assert pending(project) == 1
    index(project).write_text(json.dumps({"schema_version": 1, "runs": [saved]}))
    runner.write_text(runner.read_text() + "# revised runner\n")
    assert pending(project) == 1


@pytest.mark.parametrize("body,expected,verdict", [
    ("print('RAT_SIM_PASS')\nraise SystemExit(7)\n", 7, "FAIL"),
    ("print('PASS')\n", 3, "INCONCLUSIVE"),
    ("print('FATAL: synthetic regression failure')\nprint('RAT_SIM_PASS')\n", 3, "FAIL"),
    ("from pathlib import Path\nPath('rtl/top.sv').write_text('module changed; endmodule\\n')\n"
     "print('RAT_SIM_PASS')\n", 3, "INCONCLUSIVE"),
    ("from pathlib import Path\nPath('rtl/header files/new.vh').write_text('// new include\\n')\n"
     "print('RAT_SIM_PASS')\n", 3, "INCONCLUSIVE"),
])
def test_windows_verdict_and_input_mutation(project, body, expected, verdict):
    result = verify(project, sys.executable, script(project, body))
    assert result.returncode == expected, result.stdout + result.stderr
    assert record(project)["verdict"] == verdict
    assert pending(project) == 1


@pytest.mark.parametrize("limits,status,verdict", [
    (("--timeout", "1.5"), 124, "TIMEOUT"),
    (("--timeout", "10", "--stall", "0.8"), 125, "STALL"),
])
def test_timeout_or_stall_cannot_pass(project, limits, status, verdict):
    runner = script(project, "import time\nprint('RAT_SIM_PASS', flush=True)\ntime.sleep(30)\n")
    result = verify(project, sys.executable, runner, options=limits)
    assert result.returncode == status, result.stdout + result.stderr
    assert record(project)["verdict"] == verdict
    assert pending(project) == 1


def test_failed_case_then_matching_rerun(project, monkeypatch):
    runner = script(project, "import os\n"
                    "if os.environ.get('RAT_TEST_FAILURE') == '1':\n"
                    "    print('FATAL: synthetic failure')\n    raise SystemExit(4)\n"
                    "print('RAT_SIM_PASS')\n")
    monkeypatch.setenv("RAT_TEST_FAILURE", "1")
    assert verify(project, sys.executable, runner).returncode == 4
    assert pending(project) == 1
    monkeypatch.setenv("RAT_TEST_FAILURE", "0")
    result = verify(project, sys.executable, runner)
    assert result.returncode == 0, result.stdout + result.stderr
    assert pending(project) == 0


def test_summary_must_be_new_and_private_copy_survives(project):
    runner = script(project, "from pathlib import Path\n"
                    "Path('launched').touch()\n"
                    "Path('summary log.txt').write_text('RAT_SIM_PASS\\n')\n")
    summary = project / "summary log.txt"
    summary.write_text("RAT_SIM_PASS\n")
    result = verify(project, sys.executable, runner, options=("--log", summary))
    assert result.returncode == 2
    assert "new, nonexistent summary" in result.stderr
    assert summary.read_text() == "RAT_SIM_PASS\n"
    assert not (project / "launched").exists()
    assert not index(project).exists()
    summary.unlink()
    result = verify(project, sys.executable, runner, options=("--log", summary))
    assert result.returncode == 0, result.stdout + result.stderr
    saved = record(project)
    assert saved["verdict"] == "PASS"
    copy = Path(saved["runtime_log"]["path"])
    assert copy != summary and copy.read_text() == "RAT_SIM_PASS\n"
    summary.write_text("overwritten later\n")
    assert pending(project) == 0


@pytest.mark.parametrize("body,verdict", [
    ("print('RAT_SIM_PASS')\n", "INCONCLUSIVE"),
    ("from pathlib import Path\nimport os,time\n"
     "Path('summary.txt').write_text('RAT_SIM_PASS\\n')\n"
     "os.utime('summary.txt',(time.time()-3600, time.time()-3600))\n", "INCONCLUSIVE"),
    ("from pathlib import Path\n"
     "Path('summary.txt').write_text('RAT_SIM_PASS\\n')\n"
     "print('FATAL: synthetic console failure')\n", "FAIL"),
])
def test_missing_stale_or_conflicting_summary(project, body, verdict):
    result = verify(project, sys.executable, script(project, body), options=("--log", "summary.txt"))
    assert result.returncode == 3, result.stdout + result.stderr
    assert record(project)["verdict"] == verdict
    assert pending(project) == 1


def test_windows_direct_source_path_and_launch_failure(project):
    # A real CreateProcessW rejection of an invalid executable, after binding
    # its inputs, must finalize rather than leave a RUNNING record.
    (project / "rat_config.json").write_text(json.dumps({
        "execution": {"backend": "local"}, "verification": {"include_dirs": ["rtl/header files"]},
    }))
    invalid = project / "invalid.exe"
    invalid.write_bytes(b"not a PE executable")
    result = verify(project, invalid, inputs=("--source", r"rtl\top.sv",
                    "--source", r"rtl\header files\defs.svh"))
    assert result.returncode == 2, result.stdout + result.stderr
    assert record(project)["verdict"] == "FAIL"
    assert record(project)["runner_executable"] == str(invalid.resolve())
    assert record(project)["sources"][str(invalid.resolve())] == digest(invalid)
    assert pending(project) == 1


def test_ambiguous_filelist_is_refused_before_launch(project):
    runner = script(project, "from pathlib import Path\nPath('launched').touch()\nprint('RAT_SIM_PASS')\n")
    (project / "rtltop.sv").write_text("module wrong; endmodule\n")
    (project / "rtl/files.f").write_text(r"rtl\top.sv" + "\n")
    result = verify(project, sys.executable, runner)
    assert result.returncode == 2
    assert "forward slashes" in result.stderr
    assert not (project / "launched").exists()
    assert not index(project).exists()


@pytest.mark.parametrize("launcher", ["inline", "external", "remote", "docker"])
def test_unbound_or_unsupported_runner_refused(project, launcher):
    runner = script(project, "from pathlib import Path\nPath('launched').touch()\nprint('RAT_SIM_PASS')\n")
    argv = [sys.executable, str(runner)]
    options = ()
    if launcher == "inline":
        argv = [sys.executable, "-c", runner.read_text()]
    elif launcher == "external":
        outside = project.parent / "outside.py"
        outside.write_text(runner.read_text())
        argv = [sys.executable, str(outside)]
    elif launcher == "remote":
        options = ("--remote-host", "fixture.invalid", "--remote-root", "/work")
    else:
        (project / "rat_config.json").write_text('{"execution":{"backend":"docker"}}')
    result = verify(project, *argv, options=options)
    assert result.returncode == 2, result.stdout + result.stderr
    assert not (project / "launched").exists()
    assert not index(project).exists()


@pytest.mark.parametrize("spelling", ["root-relative", "drive-relative"])
def test_ambiguous_executable_path_is_refused(project, spelling):
    runner = script(project, "from pathlib import Path\nPath('launched').touch()\nprint('RAT_SIM_PASS')\n")
    executable = Path(sys.executable).resolve()
    if spelling == "root-relative":
        command = str(executable)[len(executable.drive):]
    else:
        command = executable.drive + executable.name
    result = verify(project, command, runner)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "invalid Windows executable path" in result.stderr
    assert not (project / "launched").exists()
    assert not index(project).exists()


def test_unowned_verify_run_cannot_write_experiment_summary(project):
    runner = script(project, "from pathlib import Path\nPath('executed').touch()\n"
                             "print('RAT_SIM_PASS')\n")
    summary = project / "experiment/trial-1/summary.log"
    result = verify(project, sys.executable, runner.name, options=("--log", str(summary)))
    assert result.returncode == 2, result.stdout + result.stderr
    assert not (project / "executed").exists()
    assert not (project / "experiment").exists()
    assert not index(project).exists()
