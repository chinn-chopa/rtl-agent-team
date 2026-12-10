"""Exercise real cross-process regular-file locks and the review CLI."""

from pathlib import Path
import subprocess
import sys
import time

import pytest

from tests.conftest import REPO_ROOT

from scripts.rat_file_lock import exclusive_file_lock


CHILD = """
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from rat_file_lock import exclusive_file_lock

mode, path, ready = sys.argv[2:]
with open(path, 'a+b') as stream:
    if mode == 'wait':
        Path(ready).touch()
    try:
        with exclusive_file_lock(stream, blocking=mode != 'try'):
            if mode == 'hold':
                Path(ready).touch()
                sys.stdin.read()
    except BlockingIOError:
        sys.exit(75)
"""


def command(mode, path, ready=""):
    return [sys.executable, "-c", CHILD, str(REPO_ROOT / "scripts"), mode, str(path), str(ready)]


def try_lock(path):
    return subprocess.run(command("try", path), capture_output=True, text=True, timeout=10)


def wait_ready(process, ready):
    deadline = time.monotonic() + 10
    while not ready.exists():
        assert process.poll() is None, "lock worker exited before signalling readiness"
        assert time.monotonic() < deadline, "lock worker did not signal readiness"
        time.sleep(0.02)


@pytest.mark.parametrize("contents", [b"", b"persistent lock\n"])
def test_nonblocking_contention_and_release(tmp_path, contents):
    path = tmp_path / "shared lock"
    path.write_bytes(contents)
    with path.open("a+b") as stream:
        with exclusive_file_lock(stream, blocking=False):
            busy = try_lock(path)
            assert busy.returncode == 75, busy.stderr
            independent = try_lock(tmp_path / "independent lock")
            assert independent.returncode == 0, independent.stderr
        released = try_lock(path)
        assert released.returncode == 0, released.stderr
    assert path.read_bytes() == contents


def test_blocking_waits_for_owner(tmp_path):
    path, ready = tmp_path / "shared lock", tmp_path / "waiting"
    process = None
    try:
        with path.open("a+b") as stream, exclusive_file_lock(stream):
            process = subprocess.Popen(command("wait", path, ready), stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
            wait_ready(process, ready)
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=0.25)
        _, errors = process.communicate(timeout=10)
        assert process.returncode == 0, errors
    finally:
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)


def test_release_after_exception(tmp_path):
    path = tmp_path / "shared lock"
    with path.open("a+b") as stream:
        with pytest.raises(RuntimeError, match="test failure"):
            with exclusive_file_lock(stream):
                raise RuntimeError("test failure")
        released = try_lock(path)
        assert released.returncode == 0, released.stderr


def test_kernel_releases_after_process_death(tmp_path):
    path, ready = tmp_path / "shared lock", tmp_path / "held"
    process = subprocess.Popen(command("hold", path, ready), stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        wait_ready(process, ready)
        busy = try_lock(path)
        assert busy.returncode == 75, busy.stderr
        process.kill()
        process.communicate(timeout=10)
        released = try_lock(path)
        assert released.returncode == 0, released.stderr
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


def test_read_only_file_is_rejected(tmp_path):
    path = tmp_path / "read only"
    path.touch()
    with path.open("rb") as stream, pytest.raises(ValueError, match="read/write regular"):
        with exclusive_file_lock(stream):
            pytest.fail("entered critical section with invalid descriptor")


def review(root, action, *args):
    script = REPO_ROOT / "skills/codex-cross-review/scripts/review.py"
    return subprocess.run([sys.executable, str(script), action, "--root", str(root), *args],
                          capture_output=True, text=True, timeout=10)


def test_review_enabled_cli(tmp_path):
    result = review(tmp_path, "enabled", "--phase", "3", "--choice", "on")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "on"
    assert not (tmp_path / ".rat").exists()


def test_contended_review_does_not_change_phase_marker(tmp_path):
    phase = tmp_path / ".rat/cross-review/phase-3"
    phase.mkdir(parents=True)
    (phase / "prompt-round-1.txt").write_text("Review this synthetic phase.\n")
    marker = tmp_path / ".rat/state/cross-review-phase-3-done"
    marker.parent.mkdir()
    marker.write_text("previous completion")
    with (phase / ".review.lock").open("a+b") as stream, exclusive_file_lock(stream):
        result = review(tmp_path, "run", "--phase", "3", "--choice", "on")
        assert result.returncode != 0
        assert "another review owns this phase" in result.stderr
        assert marker.read_text() == "previous completion"
        assert not (phase / "round-1.json").exists()
        assert not (phase / "round-1-log.txt").exists()
