"""Codex patch events go through the same RTL verification gate as Claude edits."""

import json
import subprocess

from tests.conftest import HOOKS_DIR, run_hook


def patch_event(project, event, patch):
    payload = {
        "cwd": str(project), "session_id": "codex", "tool_use_id": "patch-1",
        "hook_event_name": event, "tool_name": "apply_patch", "tool_input": {"command": patch},
    }
    # Trace only this synthetic fixture. On failure expose the snapshot/dispatch
    # boundary rather than a bare missing-file exception. Do not print the
    # process environment or arbitrary hook payloads.
    result = subprocess.run(
        ["sh", "-x", str(HOOKS_DIR / "rtl-edit-tracker.sh")],
        input=json.dumps(payload), capture_output=True, text=True, timeout=20,
    )
    markers = ("RAT_DIR=", "CWD=", "rat_select_python", "rtl_change_snapshot.py",
               "HOOK_EVENT=", "TOOL_NAME=", "TOOL_USE_ID=", "CHANGED_FILES=",
               "HDL_FILES=", "PENDING_FILES=", "_changed_rel=", "_RNP_",
               "_track_and_invalidate", "_TI_FILES=", "_ti_f=", "TRACK_FILE=",
               "Traceback", "Error:", "not found", "syntax error")
    diagnostic = "\n".join(line for line in result.stderr.splitlines()
                           if any(marker in line for marker in markers))[-14000:]
    assert result.returncode == 0, diagnostic
    assert json.loads(result.stdout).get("continue") is True, diagnostic
    return diagnostic


def test_multifile_patch_tracks_changes_and_blocks_stop(tmp_project):
    rtl = tmp_project / "rtl"
    rtl.mkdir()
    for name in ("dut.sv", "old name.sv", "removed.v", "comment.svh"):
        (rtl / name).write_text("wire a;\n")
    patch = """*** Begin Patch
*** Update File: rtl/dut.sv
@@
-wire a;
+wire b;
*** Add File: rtl/helper.v
+wire b;
*** Update File: rtl/old name.sv
*** Move to: rtl/new name.sv
@@
-wire a;
+wire b;
*** Delete File: rtl/removed.v
*** Update File: rtl/comment.svh
@@
-wire a;
+wire a; // unchanged
*** Add File: syn/generated.v
+wire b;
*** End Patch"""
    state = tmp_project / ".rat/state"
    (state / "rtl-verify-waiver").touch()
    pre_trace = patch_event(tmp_project, "PreToolUse", patch)
    snapshots = list((state / "rtl-tool-snapshots").glob("*.json"))
    assert len(snapshots) == 1, "PreToolUse failed to retain a snapshot:\n" + pre_trace
    before = json.loads(snapshots[0].read_text())
    assert set(before) == {"rtl/dut.sv", "rtl/old name.sv", "rtl/removed.v", "rtl/comment.svh"}, pre_trace
    for name in ("dut.sv", "helper.v"):
        (rtl / name).write_text("wire b;\n")
    (rtl / "old name.sv").rename(rtl / "new name.sv")
    (rtl / "new name.sv").write_text("wire b;\n")
    (rtl / "removed.v").unlink()
    (rtl / "comment.svh").write_text("wire a; // unchanged\n")
    (tmp_project / "syn").mkdir()
    (tmp_project / "syn/generated.v").write_text("wire b;\n")
    post_trace = patch_event(tmp_project, "PostToolUse", patch)
    track = state / "rtl-modified-files.txt"
    assert track.is_file(), (
        "PostToolUse failed to record tracking; "
        f"snapshot retained={snapshots[0].exists()}, "
        f"state files={sorted(item.name for item in state.iterdir())}\n"
        "PreToolUse:\n" + pre_trace + "\nPostToolUse:\n" + post_trace
    )
    tracked = track.read_text().splitlines()
    assert set(tracked) == {"rtl/dut.sv", "rtl/helper.v", "rtl/old name.sv", "rtl/new name.sv", "rtl/removed.v"}
    assert not (state / "rtl-verify-waiver").exists()
    stop = run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh", {"cwd": str(tmp_project)})
    assert stop["decision"] == "block"
    for name in ("rtl/dut.sv", "rtl/helper.v", "rtl/new name.sv"):
        assert name in stop["reason"]
    for name in ("rtl/removed.v", "rtl/old name.sv"):
        assert name not in stop["reason"]
