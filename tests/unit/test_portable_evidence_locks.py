"""Real subprocess tests for the regular-file portability slice.

Logs and remote records here are synthetic contract fixtures, not simulator
or native host acceptance evidence.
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
from scripts.rat_file_lock import locked_file


SCRIPTS = REPO_ROOT / "scripts"
EVIDENCE = SCRIPTS / "verify_evidence.py"
RUNNER = SCRIPTS / "eda_runner.py"
PPA = REPO_ROOT / "skills/rtl-ppa-optimize-dc/scripts/compute_delta.py"


def cli(script, *args):
    return [sys.executable, str(script), *(str(arg) for arg in args)]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(root):
    (root / ".rat/state").mkdir(parents=True)
    (root / "dut.sv").write_text("module dut; endmodule\n")
    return root / ".rat/state/verify-evidence.json"


def begin(root, number, log_text="RAT_SIM_PASS\n"):
    out = root / f"out {number}"
    out.mkdir()
    log = out / "sim.log"
    log.write_text(log_text)
    result = subprocess.run(cli(EVIDENCE, "begin", "--root", root, "--outdir", out,
                                "--tool", "fixture", "--top", "dut", "--source", "dut.sv"),
                            cwd=root, check=True, text=True, capture_output=True, timeout=15)
    snapshot = Path(result.stdout.strip())
    return snapshot, log


def finish(snapshot, log):
    return cli(EVIDENCE, "finish", "--snapshot", snapshot, "--log", log, "--exit-code", 0)


def run_contended(lock, commands):
    """All subprocesses share the actual kernel lock used by their writer."""
    processes = []
    try:
        with locked_file(lock):
            for command in commands:
                processes.append(subprocess.Popen(command, stdout=subprocess.PIPE,
                                                  stderr=subprocess.PIPE, text=True))
            for process in processes:
                with pytest.raises(subprocess.TimeoutExpired):
                    process.wait(timeout=0.15)
        for process in processes:
            output, error = process.communicate(timeout=20)
            assert process.returncode == 0, output + error
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)


def test_local_finish_and_remote_import_share_index_lock(tmp_path):
    index = fixture(tmp_path)
    snapshots = [begin(tmp_path, i) for i in range(3)]
    remote_log = tmp_path / "remote.log"
    remote_log.write_text("RAT_SIM_PASS\n")
    remote = tmp_path / "remote-index.json"
    remote.write_text(json.dumps({"runs": [{
        "run_id": "remote-fixture", "started_at": 1,
        "sources": {"/remote/workspace/dut.sv": digest(tmp_path / "dut.sv")},
        "log": "/remote/workspace/remote.log", "log_sha256": digest(remote_log),
        "outdir": "/remote/workspace", "verdict": "PASS",
    }]}))
    importer = [sys.executable, "-c",
                "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                "from eda_runner import import_remote_evidence; "
                "import_remote_evidence(Path(sys.argv[2]), Path(sys.argv[3]), '/remote/workspace', 0)",
                str(SCRIPTS), str(remote), str(tmp_path)]
    lock = index.with_suffix(".lock")
    lock.write_bytes(b"persistent lock\n")
    run_contended(lock, [*(finish(snapshot, log) for snapshot, log in snapshots),
                         importer, importer])
    records = json.loads(index.read_text())["runs"]
    ids = {json.loads(snapshot.read_text())["run_id"] for snapshot, _ in snapshots}
    assert len(records) == 4
    assert {record["run_id"] for record in records} == ids | {"remote-fixture"}
    assert all(record["verdict"] == "PASS" for record in records)
    assert lock.read_bytes() == b"persistent lock\n"
    for snapshot, log in snapshots:
        assert json.loads(snapshot.read_text())["log_sha256"] == digest(log)


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_linked_lock_refuses_publication(tmp_path, kind):
    index = fixture(tmp_path)
    snapshot, log = begin(tmp_path, 0)
    external = tmp_path / "unrelated"
    external.write_bytes(b"untouched")
    lock = index.with_suffix(".lock")
    try:
        if kind == "symlink":
            lock.symlink_to(external)
        else:
            os.link(external, lock)
    except OSError as error:
        pytest.skip(f"filesystem does not permit {kind}: {error}")
    result = subprocess.run(finish(snapshot, log), capture_output=True, text=True, timeout=15)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "lock file" in result.stderr
    assert json.loads(snapshot.read_text())["verdict"] == "RUNNING"
    assert not index.exists()
    assert not (log.parent / ".rat-build.json").exists()
    assert external.read_bytes() == b"untouched"


def test_failed_log_cannot_become_pass(tmp_path):
    index = fixture(tmp_path)
    snapshot, log = begin(tmp_path, 0, "RAT_SIM_PASS\nFATAL: synthetic failure\n")
    result = subprocess.run(finish(snapshot, log), capture_output=True, text=True, timeout=15)
    assert result.returncode == 3
    assert json.loads(index.read_text())["runs"][0]["verdict"] == "FAIL"
    assert not (log.parent / ".rat-build.json").exists()


@pytest.mark.skipif(os.name == "nt", reason="legacy POSIX flock interoperability")
def test_existing_posix_lock_is_respected(tmp_path):
    import fcntl

    index = fixture(tmp_path)
    snapshot, log = begin(tmp_path, 0)
    process = None
    try:
        with index.with_suffix(".lock").open("a+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            process = subprocess.Popen(finish(snapshot, log), stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=0.3)
            assert not index.exists()
        output, error = process.communicate(timeout=15)
        assert process.returncode == 0, output + error
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)


def test_ppa_timestamp_and_convergence_share_lock(tmp_path):
    state = tmp_path / "ppa state.json"
    state.write_text(json.dumps({"cycle": 1, "max_cycles": 4,
                                 "last_cycle_timestamp": 0, "convergence": {"history": []}}))
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"timing": {"wns_ns": -0.1}, "power": {"total_mw": 120},
                                  "area": {"total_um2": 48000}}))
    requirements = tmp_path / "requirements.json"
    requirements.write_text(json.dumps({"ppa_targets": {"timing_slack_ns": 0.1, "power_mw": 100}}))
    run_contended(str(state) + ".lock",
                  [cli(PPA, "--refresh-timestamp", state), cli(PPA, report, state, requirements)])
    updated = json.loads(state.read_text())
    assert 0 < updated["last_cycle_timestamp"] <= int(time.time())
    assert len(updated["convergence"]["history"]) == 1
    assert updated["convergence"]["history"][0]["wns_ns"] == -0.1


@pytest.mark.skipif(os.name != "nt", reason="native Windows safety boundary")
def test_windows_legacy_pending_and_runner_are_fail_closed(tmp_path):
    index = fixture(tmp_path)
    snapshot, _ = begin(tmp_path, 0)
    record = json.loads(snapshot.read_text())
    record["runner_identity"] = ""  # pre-R2a records remain untrusted
    snapshot.write_text(json.dumps(record))
    track = index.parent / "rtl-modified-files.txt"
    track.write_text("dut.sv\n")
    pending = subprocess.run(cli(EVIDENCE, "pending", "--root", tmp_path, "--track", track),
                             capture_output=True, text=True, timeout=15)
    assert pending.returncode == 1
    (tmp_path / "rat_config.json").write_text('{"execution":{"backend":"local"}}')
    sentinel = tmp_path / "unexpected-execution"
    command = cli(RUNNER, "run", "--root", tmp_path, "--shell-command",
                  subprocess.list2cmdline([sys.executable, "-c", f"from pathlib import Path; Path({str(sentinel)!r}).touch()"]))
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert result.returncode == 2
    assert "native Windows run supports only local executable arguments" in result.stderr
    assert not sentinel.exists()
