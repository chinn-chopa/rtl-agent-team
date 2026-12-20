"""Verify read-only process identity and the real pending-run CLI contract."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import verify_evidence as evidence  # noqa: E402


@pytest.mark.parametrize("mode,expected", [
    ("live", "win32:42:0000000100000002"),
    ("denied", ""),
    ("times-failed", ""),
    ("exited", ""),
    ("wait-failed", ""),
    ("zero-creation", ""),
])
def test_probe_contract(monkeypatch, mode, expected):
    handle = 0x100000123

    def times(h, creation, *args):
        assert h == handle
        if mode != "zero-creation":
            creation._obj.dwHighDateTime = 1
            creation._obj.dwLowDateTime = 2
        return mode != "times-failed"

    kernel = SimpleNamespace(
        OpenProcess=Mock(return_value=None if mode == "denied" else handle),
        GetProcessTimes=Mock(side_effect=times),
        WaitForSingleObject=Mock(return_value={"exited": 0, "wait-failed": 0xFFFFFFFF}.get(mode, 258)),
        CloseHandle=Mock(return_value=True),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: kernel, raising=False)
    assert evidence._windows_process_identity(42) == expected
    kernel.OpenProcess.assert_called_once_with(0x101000, False, 42)
    assert kernel.OpenProcess.restype is wintypes.HANDLE
    if mode == "denied":
        kernel.CloseHandle.assert_not_called()
        kernel.GetProcessTimes.assert_not_called()
    else:
        kernel.CloseHandle.assert_called_once_with(handle)
    if mode not in ("denied", "times-failed"):
        kernel.WaitForSingleObject.assert_called_once_with(handle, 0)
    else:
        kernel.WaitForSingleObject.assert_not_called()


@pytest.mark.parametrize("pid", [0, -1, True, None, "12", 1.5, 2**32 + os.getpid()])
def test_invalid_pids_never_probe(monkeypatch, pid):
    monkeypatch.setattr(os, "kill", Mock(side_effect=AssertionError("unsafe process probe")))
    monkeypatch.setattr(evidence, "_windows_process_identity",
                        Mock(side_effect=AssertionError("invalid DWORD PID")))
    assert evidence.process_identity(pid) == ""


def cli(*args):
    return subprocess.run([sys.executable, str(REPO_ROOT / "scripts/verify_evidence.py"),
                           *(str(arg) for arg in args)],
                          capture_output=True, text=True, timeout=15)


def test_pending_live_process_identity(tmp_path, monkeypatch):
    root = tmp_path / "project with spaces"
    state = root / ".rat/state"
    state.mkdir(parents=True)
    source = root / "dut.sv"
    source.write_text("module dut; endmodule\n")
    track = state / "rtl-modified-files.txt"
    track.write_text("dut.sv\n")
    out = root / "sim output"
    out.mkdir()
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(259)"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        started = cli("begin", "--root", root, "--outdir", out, "--tool", "fixture",
                      "--top", "dut", "--source", "dut.sv", "--runner-pid", child.pid)
        assert started.returncode == 0, started.stderr
        snapshot = Path(started.stdout.strip())
        record = json.loads(snapshot.read_text())
        token = record["runner_identity"]
        assert token and token == evidence.process_identity(child.pid)
        assert record["runner_pid"] == child.pid
        if os.name == "nt":
            assert token.startswith(f"win32:{child.pid}:")
            with monkeypatch.context() as patch:
                patch.setattr(os, "kill", Mock(side_effect=AssertionError("Windows must not send a signal")))
                assert evidence.running_cover(root, {str(source.resolve())}, snapshot.parent)
        pending = cli("pending", "--root", root, "--track", track)
        assert pending.returncode == 0, pending.stderr
        assert child.poll() is None
        assert cli("unverified", "--root", root, "--track", track).returncode == 1
        assert track.read_text() == "dut.sv\n"
        assert not (state / "verify-evidence.json").exists()
        assert record["verdict"] == "RUNNING"

        invalid = [
            {"runner_identity": ""},
            {"runner_identity": token + "-stale"},
            {"runner_pid": -1},
            {"runner_pid": child.pid + 2**32},
            {"host": "different-host.example.invalid"},
            {"compile_only": True},
            {"verdict": "PASS"},
        ]
        if os.name == "nt":
            invalid += [{"runner_identity": f"pid:{child.pid}"},
                        {"runner_identity": evidence.process_identity(os.getpid())}]
        for changes in invalid:
            snapshot.write_text(json.dumps({**record, **changes}))
            result = cli("pending", "--root", root, "--track", track)
            assert result.returncode == 1, (changes, result.stdout, result.stderr)
            assert child.poll() is None
        snapshot.write_text(json.dumps(record))
        source.write_text("module dut(input logic a); endmodule\n")
        assert cli("pending", "--root", root, "--track", track).returncode == 1
        source.write_text("module dut; endmodule\n")
        assert cli("pending", "--root", root, "--track", track).returncode == 0

        child.communicate(timeout=10)
        # 259 is STILL_ACTIVE for GetExitCodeProcess, but a valid real exit code.
        assert child.returncode == (259 if os.name == "nt" else 3)
        assert evidence.process_identity(child.pid) == ""
        assert cli("pending", "--root", root, "--track", track).returncode == 1
        assert track.is_file()
        assert not (state / "verify-evidence.json").exists()
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=10)
