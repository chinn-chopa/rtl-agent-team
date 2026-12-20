"""Tests for audit logging infrastructure.

Validates:
- audit-util.sh: session init, trace append, prompt save, prune
- rtl-audit-init.sh: SessionStart hook behavior
- rtl-audit-subagent.sh: SubagentStart/Stop diagnostic capture
- rtl-audit-spawn-complete.sh: PostToolUse:Agent trace
- Hook trace extensions in spawn-context, edit-tracker, skill-activation
"""

import hashlib
import json
import os
from pathlib import Path

import pytest

from tests.conftest import HOOKS_DIR, REPO_ROOT, run_hook


# ── audit-util.sh tests ─────────────────────────────────────────────────────


class TestAuditUtil:
    """Tests for hooks/lib/audit-util.sh utility functions."""

    def _source_and_run(self, tmp_project, script, env=None):
        """Source audit-util.sh and run a shell snippet, return stdout."""
        import subprocess

        preamble = f"""
SCRIPT_DIR="{HOOKS_DIR}"
. "{HOOKS_DIR}/lib/json-util.sh"
jsonu_detect_parser
. "{HOOKS_DIR}/lib/flock-util.sh"
. "{HOOKS_DIR}/lib/rat-dir-util.sh"
. "{HOOKS_DIR}/lib/audit-util.sh"
"""
        merged_env = {**os.environ, **(env or {})}
        result = subprocess.run(
            ["sh", "-c", preamble + script],
            capture_output=True,
            text=True,
            env=merged_env,
            timeout=10,
        )
        return result.stdout.strip(), result.stderr.strip(), result.returncode

    def test_init_session_creates_directory(self, tmp_project):
        stdout, _, rc = self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}" && echo OK',
        )
        assert "OK" in stdout
        audit_dir = tmp_project / ".rat" / "audit"
        assert audit_dir.exists()

    def test_init_session_creates_session_id_file(self, tmp_project):
        self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}"',
        )
        sid_file = tmp_project / ".rat" / "audit" / "session-id.txt"
        assert sid_file.exists()
        assert len(sid_file.read_text().strip()) > 0

    @pytest.mark.parametrize("env, expected", [
        ({"CLAUDE_CODE_SESSION_ID": "test-session-123"}, "test-session-123"),
        ({"CLAUDE_SESSION_ID": "legacy-456"}, "legacy-456"),
        ({"CLAUDE_CODE_SESSION_ID": "test-session-123", "CLAUDE_SESSION_ID": "legacy-456"},
         "test-session-123"),
    ])
    def test_init_session_uses_the_session_id_from_the_env(self, tmp_project, env, expected):
        self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}"',
            env=env,
        )
        sid_file = tmp_project / ".rat" / "audit" / "session-id.txt"
        assert sid_file.read_text().strip() == expected

    def test_init_session_creates_prompts_dir(self, tmp_project):
        self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}"',
            env={"CLAUDE_CODE_SESSION_ID": "sess-001"},
        )
        prompts = tmp_project / ".rat" / "audit" / "sess-001" / "prompts"
        assert prompts.is_dir()

    def test_init_session_rejects_non_rtl_project(self, tmp_path):
        """Should return 1 for directories without RTL markers."""
        stdout, _, rc = self._source_and_run(
            tmp_path,
            f'audit_init_session "{tmp_path}" && echo OK || echo SKIP',
        )
        assert "SKIP" in stdout

    def test_session_id_cached(self, tmp_project):
        stdout, _, _ = self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}" && '
            f'ID1=$(audit_session_id "{tmp_project}") && '
            f'ID2=$(audit_session_id "{tmp_project}") && '
            f'[ "$ID1" = "$ID2" ] && echo MATCH || echo MISMATCH',
        )
        assert "MATCH" in stdout

    def test_trace_append_creates_jsonl(self, tmp_project):
        self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}" && '
            f'audit_trace_append "{tmp_project}" '
            f'\'{{"event":"test","agent":"tester","status":"started"}}\'',
            env={"CLAUDE_CODE_SESSION_ID": "trace-test"},
        )
        trace = tmp_project / ".rat" / "audit" / "trace-test" / "trace.jsonl"
        assert trace.exists()
        line = json.loads(trace.read_text().strip())
        assert line["event"] == "test"
        assert line["agent"] == "tester"
        assert line["seq"] == 1
        assert "ts" in line

    def test_trace_append_increments_seq(self, tmp_project):
        self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}" && '
            f'audit_trace_append "{tmp_project}" \'{{"event":"e1","agent":"a"}}\' >/dev/null && '
            f'audit_trace_append "{tmp_project}" \'{{"event":"e2","agent":"a"}}\' >/dev/null && '
            f'audit_trace_append "{tmp_project}" \'{{"event":"e3","agent":"a"}}\'',
            env={"CLAUDE_CODE_SESSION_ID": "seq-test"},
        )
        trace = tmp_project / ".rat" / "audit" / "seq-test" / "trace.jsonl"
        lines = [json.loads(l) for l in trace.read_text().strip().splitlines()]
        assert len(lines) == 3
        assert [l["seq"] for l in lines] == [1, 2, 3]
        assert [l["event"] for l in lines] == ["e1", "e2", "e3"]

    def test_trace_append_returns_seq(self, tmp_project):
        stdout, _, _ = self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}" && '
            f'SEQ=$(audit_trace_append "{tmp_project}" \'{{"event":"x","agent":"a"}}\') && '
            f'echo "SEQ=$SEQ"',
            env={"CLAUDE_CODE_SESSION_ID": "ret-test"},
        )
        assert "SEQ=1" in stdout

    @pytest.mark.parametrize("mode", ["", "native-spawn"])
    @pytest.mark.parametrize("aged", [False, True])
    def test_trace_writers_never_bypass_existing_lock(self, tmp_project, mode, aged):
        sid = "trace-lock"
        trace = tmp_project / ".rat/audit" / sid / "trace.jsonl"
        trace.parent.mkdir(parents=True)
        trace.write_text('{"event":"session_start","seq":1}\n')
        lock = trace.with_name("trace.jsonl.lock")
        lock.mkdir()
        (lock / "pid").write_text(str(os.getpid()))
        if aged:
            os.utime(lock, (1, 1))
        before = trace.read_bytes()
        event = json.dumps({
            "event": "spawn_start", "agent": "rtl-coder", "status": "started",
            "tool_use_id": "call-a", "spawn_api": "v1",
        })
        stdout, _, rc = self._source_and_run(
            tmp_project, f'audit_trace_append "{tmp_project}" \'{event}\' "{mode}"',
            env={"CLAUDE_CODE_SESSION_ID": sid, "FLOCK_TIMEOUT": "0", "FLOCK_STALE_AGE": "30"},
        )
        assert rc != 0, stdout
        assert trace.read_bytes() == before
        assert lock.is_dir()
        assert (lock / "pid").read_text() == str(os.getpid())

    @pytest.mark.parametrize("kind", ["trace", "session", "lock"])
    def test_trace_append_refuses_linked_paths(self, tmp_project, kind):
        sid = "trace-link"
        trace = tmp_project / ".rat/audit" / sid / "trace.jsonl"
        trace.parent.mkdir(parents=True)
        outside = tmp_project / "outside"
        outside.mkdir()
        target = outside / "trace.jsonl"
        target.write_text('{"event":"outside","seq":1}\n')
        original = target.read_bytes()
        if kind == "trace":
            trace.symlink_to(target)
        elif kind == "session":
            trace.parent.rmdir()
            trace.parent.symlink_to(outside, target_is_directory=True)
        else:
            trace.write_text('{"event":"session_start","seq":1}\n')
            trace.with_name("trace.jsonl.lock").symlink_to(outside, target_is_directory=True)
        stdout, _, rc = self._source_and_run(
            tmp_project, f'audit_trace_append "{tmp_project}" \'{{"event":"test"}}\'',
            env={"CLAUDE_CODE_SESSION_ID": sid, "FLOCK_TIMEOUT": "0"},
        )
        assert rc != 0, stdout
        assert target.read_bytes() == original
        if kind == "lock":
            assert trace.with_name("trace.jsonl.lock").is_symlink()
            assert trace.read_text() == '{"event":"session_start","seq":1}\n'

    def test_trace_serializes_concurrent_writers(self, tmp_project):
        from concurrent.futures import ThreadPoolExecutor

        sid = "concurrent-trace"
        trace = tmp_project / ".rat/audit" / sid / "trace.jsonl"
        trace.parent.mkdir(parents=True)
        trace.write_text('{"event":"session_start","seq":1}\n')

        def append(index):
            event = json.dumps({"event": "artifact_write", "detail": f"fixture-{index}"})
            return self._source_and_run(
                tmp_project, f'audit_trace_append "{tmp_project}" \'{event}\'',
                env={"CLAUDE_CODE_SESSION_ID": sid, "FLOCK_TIMEOUT": "5"},
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(append, range(4)))
        assert all(rc == 0 for _, _, rc in results), results
        rows = [json.loads(line) for line in trace.read_text().splitlines()]
        assert [row["seq"] for row in rows] == [1, 2, 3, 4, 5]
        assert {row["detail"] for row in rows[1:]} == {f"fixture-{i}" for i in range(4)}
        assert not trace.with_name("trace.jsonl.lock").exists()

    def test_save_prompt(self, tmp_project):
        self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}" && '
            f'audit_save_prompt "{tmp_project}" "1" "spec-analyst" "Analyze the spec"',
            env={"CLAUDE_CODE_SESSION_ID": "prompt-test"},
        )
        prompt_file = (
            tmp_project
            / ".rat"
            / "audit"
            / "prompt-test"
            / "prompts"
            / "001_spec-analyst.md"
        )
        assert prompt_file.exists()
        assert "Analyze the spec" in prompt_file.read_text()

    def test_save_prompt_zero_pads_seq(self, tmp_project):
        self._source_and_run(
            tmp_project,
            f'audit_init_session "{tmp_project}" && '
            f'audit_save_prompt "{tmp_project}" "42" "agent-x" "content"',
            env={"CLAUDE_CODE_SESSION_ID": "pad-test"},
        )
        files = list(
            (tmp_project / ".rat" / "audit" / "pad-test" / "prompts").glob(
                "*.md"
            )
        )
        assert any("042_agent-x.md" in f.name for f in files)

    def test_validate_session_id_rejects_path_traversal(self, tmp_project):
        """Path traversal attempts like ../../etc, .., a/b/c should be sanitized."""
        for bad_id in ["../../etc", "..", "a/b/c", "../passwd"]:
            stdout, _, rc = self._source_and_run(
                tmp_project,
                f'RESULT=$(_audit_validate_session_id "{bad_id}") && '
                f'[ "$RESULT" != "{bad_id}" ] && echo REJECTED || echo ACCEPTED',
            )
            assert "REJECTED" in stdout, (
                f"Path traversal ID {bad_id!r} was not rejected"
            )

    def test_validate_session_id_rejects_hidden(self, tmp_project):
        """Hidden directory names like .hidden should be sanitized."""
        stdout, _, rc = self._source_and_run(
            tmp_project,
            'RESULT=$(_audit_validate_session_id ".hidden") && '
            '[ "$RESULT" != ".hidden" ] && echo REJECTED || echo ACCEPTED',
        )
        assert "REJECTED" in stdout

    def test_validate_session_id_rejects_empty(self, tmp_project):
        """Empty string should be sanitized to a generated fallback."""
        stdout, _, rc = self._source_and_run(
            tmp_project,
            'RESULT=$(_audit_validate_session_id "") && '
            '[ -n "$RESULT" ] && echo NONEMPTY || echo EMPTY',
        )
        assert "NONEMPTY" in stdout

    def test_validate_session_id_accepts_valid(self, tmp_project):
        """Normal alphanumeric IDs should pass through unchanged."""
        for valid_id in ["abc-123", "session_2024", "test-run-42", "A1B2C3"]:
            stdout, _, rc = self._source_and_run(
                tmp_project,
                f'RESULT=$(_audit_validate_session_id "{valid_id}") && '
                f'[ "$RESULT" = "{valid_id}" ] && echo PASS || echo FAIL',
            )
            assert "PASS" in stdout, (
                f"Valid session ID {valid_id!r} was not accepted"
            )

    def test_prune_removes_old_sessions(self, tmp_project):
        audit_dir = tmp_project / ".rat" / "audit"
        audit_dir.mkdir(parents=True, exist_ok=True)
        # Create 12 session dirs with deterministic mtimes
        base_time = 1000000000  # fixed epoch
        for i in range(12):
            d = audit_dir / f"session-{i:03d}"
            d.mkdir()
            (d / "trace.jsonl").write_text(json.dumps({"seq": i, "event": "session_end"}) + "\n")
            os.utime(str(d), (base_time + i * 10, base_time + i * 10))

        self._source_and_run(
            tmp_project,
            f'audit_prune "{tmp_project}" 10',
        )
        remaining = [d for d in audit_dir.iterdir() if d.is_dir()]
        assert len(remaining) <= 10


# ── rtl-audit-init.sh tests ─────────────────────────────────────────────────


    @pytest.mark.parametrize("kind", ["hardlink", "symlink"])
    def test_prompt_write_refuses_physical_alias(self, tmp_project, kind):
        target = tmp_project / "outside.txt"
        target.write_text("unchanged")
        prompts = tmp_project / ".rat/audit/prompt-alias/prompts"
        prompts.mkdir(parents=True)
        managed = prompts / "001_rtl-coder.md"
        if kind == "hardlink":
            os.link(target, managed)
        else:
            managed.symlink_to(target)
        _, _, rc = self._source_and_run(
            tmp_project, f'audit_save_prompt "{tmp_project}" 1 rtl-coder "fixture"',
            env={"CLAUDE_CODE_SESSION_ID": "prompt-alias"},
        )
        assert rc != 0
        assert target.read_text() == "unchanged"

    @pytest.mark.parametrize("limit", ["count", "size"])
    @pytest.mark.parametrize("case", ["held", "pending", "unknown", "open", "closed"])
    def test_prune_preserves_active_locked_and_pending_traces(self, tmp_project, limit, case):
        import subprocess

        audit = tmp_project / ".rat/audit"
        old = audit / "old"
        new = audit / "new"
        old.mkdir(parents=True)
        new.mkdir()
        trace = old / "trace.jsonl"
        rows = [{"event": "session_start", "seq": 1,
                 "detail": "x" * (1_100_000 if limit == "size" else 1)}]
        if case == "pending":
            rows.append({"event": "spawn_start", "tool_use_id": "pending", "agent": "rtl-coder",
                         "status": "started", "spawn_api": "v1"})
        if case != "unknown":
            rows.append({"event": "session_end"})
        trace.write_text("".join(json.dumps(row) + "\n" for row in rows))
        (new / "trace.jsonl").write_text('{"event":"session_start"}\n')
        if case == "open":
            (old / "session-open").touch()
        holder = None
        lock = trace.with_name("trace.jsonl.lock")
        if case == "held":
            holder = subprocess.Popen(
                ["sh", "-c", '. "$1"; acquire_lock "$2" strict || exit 1; '
                 'echo READY; read -r line; release_lock "$2"',
                 "sh", str(HOOKS_DIR / "lib/flock-util.sh"), str(trace)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            )
            assert holder.stdout.readline().strip() == "READY"
        os.utime(old, (1, 1))
        os.utime(new, (2, 2))
        before = trace.read_bytes()
        try:
            _, _, rc = self._source_and_run(
                tmp_project, f'audit_prune "{tmp_project}" {1 if limit == "count" else 10}',
                env={"CLAUDE_CODE_SESSION_ID": "new", "AUDIT_MAX_SIZE_MB": "1" if limit == "size" else "50",
                     "FLOCK_TIMEOUT": "0"},
            )
            assert rc == 0
            if case == "closed":
                assert not old.exists()
            else:
                assert trace.read_bytes() == before
                if holder is not None:
                    assert holder.poll() is None and lock.is_dir()
        finally:
            if holder is not None:
                holder.communicate("\n", timeout=5)
        assert new.is_dir()


class TestAuditInitHook:
    """Tests for hooks/rtl-audit-init.sh SessionStart hook."""

    HOOK = HOOKS_DIR / "rtl-audit-init.sh"

    def test_creates_audit_dir_for_rtl_project(self, tmp_project):
        run_hook(self.HOOK, {"cwd": str(tmp_project)})
        audit_dir = tmp_project / ".rat" / "audit"
        assert audit_dir.exists()

    def test_creates_session_id_file(self, tmp_project):
        run_hook(self.HOOK, {"cwd": str(tmp_project)})
        sid_file = tmp_project / ".rat" / "audit" / "session-id.txt"
        assert sid_file.exists()

    def test_logs_session_start_event(self, tmp_project):
        run_hook(
            self.HOOK,
            {"cwd": str(tmp_project)},
            env={"CLAUDE_CODE_SESSION_ID": "init-test"},
        )
        trace = (
            tmp_project / ".rat" / "audit" / "init-test" / "trace.jsonl"
        )
        assert trace.exists()
        line = json.loads(trace.read_text().strip().splitlines()[0])
        assert line["event"] == "session_start"

    def test_skips_non_rtl_project(self, tmp_path):
        """Non-RTL directories should not get audit initialized."""
        result = run_hook(self.HOOK, {"cwd": str(tmp_path)})
        audit_dir = tmp_path / ".rat" / "audit"
        assert not audit_dir.exists()

    def test_silent_output(self, tmp_project):
        """SessionStart audit hook must not inject any additionalContext.

        Since v0.10.2 the hook emits a minimal valid SessionStart envelope
        ``{"hookSpecificOutput":{"hookEventName":"SessionStart"}}`` to satisfy
        Claude Code's hook output schema (bare ``{}`` is now rejected with
        ``hookSpecificOutput is missing required field "hookEventName"``). The
        envelope intentionally carries no ``additionalContext`` so nothing is
        surfaced to the user — preserving the original "silent" intent.
        """
        result = run_hook(self.HOOK, {"cwd": str(tmp_project)})
        # Legacy outputs (raw stdout / empty {}) remain acceptable.
        if "raw_stdout" in result or result == {}:
            return
        hso = result.get("hookSpecificOutput", {})
        assert hso.get("hookEventName") == "SessionStart", (
            f"audit-init JSON output must declare hookEventName=SessionStart; got {result!r}"
        )
        assert "additionalContext" not in hso, (
            f"audit-init must not inject additionalContext on SessionStart; got {result!r}"
        )


# ── rtl-audit-subagent.sh tests ──────────────────────────────────────────────


class TestAuditSubagentHook:
    """Tests for hooks/rtl-audit-subagent.sh diagnostic hook."""

    HOOK = HOOKS_DIR / "rtl-audit-subagent.sh"

    def test_logs_to_diagnostic_file(self, tmp_project):
        (tmp_project / ".rat" / "audit").mkdir(parents=True, exist_ok=True)
        sid_file = tmp_project / ".rat" / "audit" / "session-id.txt"
        sid_file.write_text("subagent-test")
        (tmp_project / ".rat" / "audit" / "subagent-test").mkdir()

        run_hook(self.HOOK, {"cwd": str(tmp_project), "agent_type": "rtl-agent-team:spec-analyst"})
        diag = (
            tmp_project
            / ".rat"
            / "audit"
            / "subagent-test"
            / "subagent-debug.jsonl"
        )
        assert diag.exists()
        line = json.loads(diag.read_text().strip().splitlines()[0])
        assert "ts" in line
        assert "raw_input" in line

    @pytest.mark.parametrize("busy", ["storage", "diagnostic"])
    def test_diagnostic_respects_locks(self, tmp_project, busy):
        audit = tmp_project / ".rat" / "audit"
        session = audit / "subagent-test"
        session.mkdir(parents=True)
        diag = session / "subagent-debug.jsonl"
        lock = audit / ".storage.lock" if busy == "storage" else session / "subagent-debug.jsonl.lock"
        lock.mkdir()
        (lock / "pid").write_text(str(os.getpid()))
        run_hook(self.HOOK, {"cwd": str(tmp_project), "session_id": "subagent-test"})
        assert not diag.exists()
        assert lock.is_dir()

    def test_diagnostic_refuses_hardlinked_target(self, tmp_project):
        session = tmp_project / ".rat" / "audit" / "subagent-test"
        session.mkdir(parents=True)
        target = tmp_project / "outside.txt"
        target.write_text("unchanged")
        os.link(target, session / "subagent-debug.jsonl")
        run_hook(self.HOOK, {"cwd": str(tmp_project), "session_id": "subagent-test"})
        assert target.read_text() == "unchanged"

    def test_skips_without_audit_dir(self, tmp_path):
        """No audit dir → no-op (no crash)."""
        run_hook(self.HOOK, {"cwd": str(tmp_path)})
        # Should not crash — just exit silently


# ── rtl-audit-spawn-complete.sh tests ────────────────────────────────────────


class TestAuditSpawnComplete:
    """Tests for hooks/rtl-audit-spawn-complete.sh PostToolUse:Agent."""

    HOOK = HOOKS_DIR / "rtl-audit-spawn-complete.sh"

    def _setup_audit(self, tmp_project, sid="spawn-complete-test"):
        audit_dir = tmp_project / ".rat" / "audit"
        audit_dir.mkdir(parents=True, exist_ok=True)
        (audit_dir / "session-id.txt").write_text(sid)
        (audit_dir / sid).mkdir(exist_ok=True)

    def test_agent_cwd_does_not_move_the_session_project(self, tmp_project, tmp_path_factory):
        # The Agent tool's full input schema has a cwd for the spawned agent; the audit
        # trail stays with the session that spawned it.
        self._setup_audit(tmp_project)
        elsewhere = tmp_path_factory.mktemp("agent-cwd")
        result = run_hook(self.HOOK, {
            "cwd": str(tmp_project),
            "hook_event_name": "PostToolUse",
            "tool_name": "Agent",
            "tool_input": {"subagent_type": "rtl-agent-team:spec-analyst", "cwd": str(elsewhere)},
        })
        assert "[SPAWN OK] spec-analyst" in result["hookSpecificOutput"]["additionalContext"]
        assert (tmp_project / ".rat" / "audit" / "spawn-complete-test" / "trace.jsonl").exists()

    def test_logs_spawn_complete_for_rtl_agent(self, tmp_project):
        self._setup_audit(tmp_project)
        result = run_hook(
            self.HOOK,
            {"cwd": str(tmp_project), "subagent_type": "rtl-agent-team:spec-analyst"},
        )
        assert result["continue"] is True
        ctx = result.get("hookSpecificOutput", {}).get("additionalContext", "")
        assert "SPAWN OK" in ctx
        assert "spec-analyst" in ctx

        trace = (
            tmp_project
            / ".rat"
            / "audit"
            / "spawn-complete-test"
            / "trace.jsonl"
        )
        assert trace.exists()
        line = json.loads(trace.read_text().strip())
        assert line["event"] == "spawn_complete"
        assert line["agent"] == "spec-analyst"

    def test_ignores_non_rtl_agent(self, tmp_project):
        result = run_hook(
            self.HOOK,
            {"cwd": str(tmp_project), "subagent_type": "oh-my-claudecode:executor"},
        )
        assert result["continue"] is True
        assert "hookSpecificOutput" not in result

    def test_ignores_missing_subagent_type(self, tmp_project):
        result = run_hook(self.HOOK, {"cwd": str(tmp_project)})
        assert result["continue"] is True

    def test_graceful_without_audit_session(self, tmp_project):
        result = run_hook(
            self.HOOK,
            {"cwd": str(tmp_project), "subagent_type": "rtl-agent-team:rtl-coder"},
        )
        assert result["continue"] is True

    @pytest.mark.parametrize("name", ['spec"analyst', "spec\\analyst"])
    def test_spawn_ok_context_escapes_the_agent_name(self, tmp_project, name):
        """The agent name goes into a JSON string, so the output must stay valid JSON."""
        self._setup_audit(tmp_project)
        result = run_hook(self.HOOK, {"cwd": str(tmp_project), "subagent_type": f"rtl-agent-team:{name}"})
        assert result["hookSpecificOutput"]["additionalContext"] == f"[SPAWN OK] {name}"

    @pytest.mark.parametrize("agent_type", ["general-purpose", "other-plugin:spec-analyst"])
    def test_real_agent_tool_payload_ignores_other_agents(self, tmp_project, agent_type):
        """PostToolUse:Agent runs on every spawn. With an audit session open, only an
        rtl-agent-team: agent is logged."""
        self._setup_audit(tmp_project)
        result = run_hook(
            self.HOOK,
            {
                "cwd": str(tmp_project),
                "hook_event_name": "PostToolUse",
                "tool_name": "Agent",
                "tool_input": {"subagent_type": agent_type, "prompt": "analyze"},
            },
        )
        assert result == {"continue": True}
        assert not (tmp_project / ".rat" / "audit" / "spawn-complete-test" / "trace.jsonl").exists()


# ── Trace extension tests ────────────────────────────────────────────────────


class TestSpawnContextProjectRootTrace:
    """v0.13.x: rtl-spawn-context.sh honors RAT_PROJECT_ROOT — the manifest
    (with its project_root field) and the spawn_start audit trace land under
    the override root, not the external driver's session cwd."""

    HOOK = HOOKS_DIR / "rtl-spawn-context.sh"

    def test_override_routes_manifest_and_trace(
        self, tmp_project, tmp_path_factory
    ):
        sid = "sctx-root-test"
        audit_dir = tmp_project / ".rat" / "audit"
        audit_dir.mkdir(parents=True, exist_ok=True)
        (audit_dir / "session-id.txt").write_text(sid)
        (audit_dir / sid).mkdir(exist_ok=True)

        elsewhere = tmp_path_factory.mktemp("driver-cwd")
        result = run_hook(
            self.HOOK,
            {
                "cwd": str(elsewhere),
                "subagent_type": "rtl-agent-team:p4-implement-orchestrator",
            },
            env={"RAT_PROJECT_ROOT": str(tmp_project)},
        )
        assert result["continue"] is True

        manifest = tmp_project / ".rat" / "state" / "spawn-context.json"
        assert manifest.exists(), "manifest must land under the override root"
        m = json.loads(manifest.read_text())
        assert m["project_root"] == str(tmp_project)

        trace = audit_dir / sid / "trace.jsonl"
        assert trace.exists(), "spawn_start trace must land under override root"
        line = json.loads(trace.read_text().splitlines()[0])
        assert line["event"] == "spawn_start"
        assert line["agent"] == "p4-implement-orchestrator"

        assert not (elsewhere / ".rat").exists()

    def test_no_override_uses_cwd(self, tmp_project):
        """Without RAT_PROJECT_ROOT (empty == unset), manifest project_root
        equals the session cwd — legacy behavior unchanged."""
        result = run_hook(
            self.HOOK,
            {
                "cwd": str(tmp_project),
                "subagent_type": "rtl-agent-team:p4-implement-orchestrator",
            },
            env={"RAT_PROJECT_ROOT": ""},
        )
        assert result["continue"] is True
        manifest = tmp_project / ".rat" / "state" / "spawn-context.json"
        assert manifest.exists()
        m = json.loads(manifest.read_text())
        assert m["project_root"] == str(tmp_project)

    def test_real_agent_tool_payload_writes_manifest(self, tmp_project):
        """PreToolUse:Agent delivers subagent_type inside tool_input."""
        result = run_hook(
            HOOKS_DIR / "rtl-spawn-context.sh",
            {
                "cwd": str(tmp_project),
                "hook_event_name": "PreToolUse",
                "tool_name": "Agent",
                "tool_input": {
                    "subagent_type": "rtl-agent-team:p4-implement-orchestrator",
                    "prompt": "implement",
                },
            },
        )
        assert result["continue"] is True
        assert (tmp_project / ".rat" / "state" / "spawn-context.json").exists()

    @pytest.mark.parametrize("agent_type", [
        "general-purpose",
        "p4-implement-orchestrator",
        "other-plugin:p4-implement-orchestrator",
    ])
    def test_real_agent_tool_payload_ignores_other_agents(self, tmp_project, agent_type):
        """The hook now runs on every Agent spawn. Only an rtl-agent-team: agent
        refreshes the manifest, even when another agent shares an orchestrator's name."""
        result = run_hook(
            HOOKS_DIR / "rtl-spawn-context.sh",
            {
                "cwd": str(tmp_project),
                "hook_event_name": "PreToolUse",
                "tool_name": "Agent",
                "tool_input": {"subagent_type": agent_type, "prompt": "implement"},
            },
        )
        assert result == {"continue": True}
        assert not (tmp_project / ".rat" / "state" / "spawn-context.json").exists()

    @pytest.mark.parametrize("parser_env", [{}, {"RTL_FORCE_PYTHON_PARSER": "1"},
                                            {"RTL_FORCE_JSON_FALLBACK": "1"}],
                             ids=["default", "python", "sed"])
    def test_agent_cwd_does_not_move_the_session_project(self, tmp_project, tmp_path_factory,
                                                         parser_env):
        """The Agent tool's full input schema has a cwd for the spawned agent. The
        manifest still belongs to the project of the session that spawns it."""
        elsewhere = tmp_path_factory.mktemp("agent-cwd")
        result = run_hook(
            HOOKS_DIR / "rtl-spawn-context.sh",
            {
                "cwd": str(tmp_project),
                "hook_event_name": "PreToolUse",
                "tool_name": "Agent",
                "tool_input": {"subagent_type": "rtl-agent-team:p4-implement-orchestrator",
                               "prompt": "implement", "cwd": str(elsewhere)},
            },
            env=parser_env,
        )
        assert result == {"continue": True}
        manifest = tmp_project / ".rat" / "state" / "spawn-context.json"
        assert json.loads(manifest.read_text())["project_root"] == str(tmp_project)


class TestEditTrackerArtifactTrace:
    """Tests for artifact_write trace in rtl-edit-tracker.sh."""

    HOOK = HOOKS_DIR / "rtl-edit-tracker.sh"

    def _setup_audit(self, tmp_project, sid="artifact-test"):
        audit_dir = tmp_project / ".rat" / "audit"
        audit_dir.mkdir(parents=True, exist_ok=True)
        (audit_dir / "session-id.txt").write_text(sid)
        (audit_dir / sid).mkdir(exist_ok=True)

    def test_docs_file_logs_artifact_trace(self, tmp_project):
        self._setup_audit(tmp_project)
        result = run_hook(
            self.HOOK,
            {"cwd": str(tmp_project), "file_path": f"{tmp_project}/docs/phase-1-research/spec.md"},
        )
        assert result["continue"] is True
        trace = (
            tmp_project / ".rat" / "audit" / "artifact-test" / "trace.jsonl"
        )
        assert trace.exists()
        line = json.loads(trace.read_text().strip())
        assert line["event"] == "artifact_write"
        assert "spec.md" in line["detail"]

    def test_reviews_file_logs_artifact_trace(self, tmp_project):
        self._setup_audit(tmp_project)
        result = run_hook(
            self.HOOK,
            {"cwd": str(tmp_project), "file_path": f"{tmp_project}/reviews/phase-6-review/design-note.md"},
        )
        assert result["continue"] is True
        trace = (
            tmp_project / ".rat" / "audit" / "artifact-test" / "trace.jsonl"
        )
        assert trace.exists()

    def test_rtl_file_does_not_log_artifact_trace(self, tmp_project):
        """RTL files should go through the RTL tracking path, not artifact trace."""
        self._setup_audit(tmp_project)
        run_hook(
            self.HOOK,
            {"cwd": str(tmp_project), "file_path": "rtl/module/top.sv"},
        )
        trace = (
            tmp_project / ".rat" / "audit" / "artifact-test" / "trace.jsonl"
        )
        # RTL files should NOT create artifact_write trace
        if trace.exists():
            content = trace.read_text().strip()
            if content:
                line = json.loads(content)
                assert line["event"] != "artifact_write"

    def test_random_file_no_artifact_trace(self, tmp_project):
        self._setup_audit(tmp_project)
        run_hook(
            self.HOOK,
            {"cwd": str(tmp_project), "file_path": "src/utils.py"},
        )
        trace = (
            tmp_project / ".rat" / "audit" / "artifact-test" / "trace.jsonl"
        )
        assert not trace.exists()


class TestSkillActivationTrace:
    """Tests for skill_invoke trace in rtl-skill-activation.sh."""

    HOOK = HOOKS_DIR / "rtl-skill-activation.sh"

    def _setup(self, tmp_project, sid="skill-trace-test"):
        # Setup marker
        rules = tmp_project / ".claude" / "rules"
        rules.mkdir(parents=True, exist_ok=True)
        (rules / "rtl-coding-conventions.md").touch()
        # Setup audit
        audit_dir = tmp_project / ".rat" / "audit"
        audit_dir.mkdir(parents=True, exist_ok=True)
        (audit_dir / "session-id.txt").write_text(sid)
        (audit_dir / sid).mkdir(exist_ok=True)

    def test_skill_invoke_logged_when_criteria_present(self, tmp_project):
        self._setup(tmp_project)
        # Create criteria file
        criteria = {"arch-review": "review_report_complete"}
        (tmp_project / "skill-completion-criteria.json").write_text(
            json.dumps(criteria)
        )

        result = run_hook(
            self.HOOK,
            {"cwd": str(tmp_project), "hook_event_name": "PostToolUse",
             "skill": "rtl-agent-team:arch-review"},
            env={"CLAUDE_PLUGIN_ROOT": str(tmp_project)},
        )
        assert result["continue"] is True
        ctx = result.get("hookSpecificOutput", {}).get("additionalContext", "")
        assert "ACTIVATED" in ctx

        trace = (
            tmp_project
            / ".rat"
            / "audit"
            / "skill-trace-test"
            / "trace.jsonl"
        )
        assert trace.exists()
        line = json.loads(trace.read_text().strip())
        assert line["event"] == "skill_invoke"
        assert line["agent"] == "arch-review"

    def test_no_trace_without_criteria(self, tmp_project):
        self._setup(tmp_project)
        # rtl-p7-exploration has no completion criteria → no activation → no trace
        result = run_hook(
            self.HOOK,
            {"cwd": str(tmp_project), "hook_event_name": "PostToolUse",
             "skill": "rtl-agent-team:rtl-p7-exploration"},
            env={"CLAUDE_PLUGIN_ROOT": str(REPO_ROOT)},
        )
        trace = (
            tmp_project
            / ".rat"
            / "audit"
            / "skill-trace-test"
            / "trace.jsonl"
        )
        # If no criteria for this skill, no trace should be written
        if trace.exists():
            for line_str in trace.read_text().strip().splitlines():
                line = json.loads(line_str)
                assert line["event"] != "skill_invoke" or line["agent"] != "rtl-p7-exploration"


# ── Audit file structure tests ───────────────────────────────────────────────


class TestAuditFileStructure:
    """Verify audit infrastructure files exist and are well-formed."""

    def test_audit_util_exists(self):
        assert (HOOKS_DIR / "lib" / "audit-util.sh").exists()

    def test_audit_init_hook_exists(self):
        assert (HOOKS_DIR / "rtl-audit-init.sh").exists()

    def test_audit_subagent_hook_exists(self):
        assert (HOOKS_DIR / "rtl-audit-subagent.sh").exists()

    def test_audit_spawn_complete_hook_exists(self):
        assert (HOOKS_DIR / "rtl-audit-spawn-complete.sh").exists()

    def test_audit_util_has_required_functions(self):
        content = (HOOKS_DIR / "lib" / "audit-util.sh").read_text()
        for func in [
            "audit_init_session",
            "audit_trace_append",
            "audit_save_prompt",
            "audit_session_id",
            "audit_prune",
        ]:
            assert func in content, f"Missing function: {func}"

    def test_audit_util_sources_dependencies(self):
        """audit-util.sh should be designed to work with json-util and flock-util."""
        content = (HOOKS_DIR / "lib" / "audit-util.sh").read_text()
        # It references flock functions
        assert "acquire_lock" in content
        assert "release_lock" in content

    def test_show_audit_script_exists(self):
        script = REPO_ROOT / "scripts" / "show-audit.sh"
        assert script.exists()

    def test_generate_audit_summary_script_exists(self):
        script = REPO_ROOT / "scripts" / "generate-audit-summary.sh"
        assert script.exists()

    def test_hooks_json_registers_audit_hooks(self):
        hooks = json.loads((HOOKS_DIR / "hooks.json").read_text())
        # SessionStart includes audit-init
        ss_commands = [
            h["command"]
            for h in hooks["hooks"]["SessionStart"][0]["hooks"]
        ]
        assert any("rtl-audit-init.sh" in c for c in ss_commands)

        # SubagentStart/Stop registered
        assert "SubagentStart" in hooks["hooks"]
        assert "SubagentStop" in hooks["hooks"]

        # PostToolUse:Agent has spawn-complete
        tc_matchers = [e for e in hooks["hooks"]["PostToolUse"] if e["matcher"] == "Agent"]
        assert len(tc_matchers) == 1
        tc_commands = [h["command"] for h in tc_matchers[0]["hooks"]]
        assert any("rtl-audit-spawn-complete.sh" in c for c in tc_commands)


_NATIVE_OWNER = "00000000-0000-4000-8000-000000000001"
_NATIVE_OTHER = "00000000-0000-4000-8000-000000000002"


def _native_spawn_event(root, sid=_NATIVE_OWNER, role="p4-rtl-sanity-orchestrator"):
    return {
        "cwd": str(root), "session_id": sid, "hook_event_name": "PreToolUse",
        "tool_name": "spawn_agent", "tool_use_id": "shared-call",
        "tool_input": {"agent_type": "rtl-agent-team:" + role, "message": "fixture",
                       "fork_context": False},
    }


def _native_audit_sessions(root):
    for sid in (_NATIVE_OWNER, _NATIVE_OTHER):
        run_hook(HOOKS_DIR / "rtl-audit-init.sh", {
            "cwd": str(root), "session_id": sid, "hook_event_name": "SessionStart",
            "source": "startup", "transcript_path": None, "permission_mode": "default",
        })
    return root / ".rat/audit"


def _native_spawn_snapshot(root):
    return {p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in (root / ".rat").rglob("*") if p.is_file()}


def test_native_v2_role_body_correlates_without_agent_type(tmp_project):
    audit = _native_audit_sessions(tmp_project)
    role = "p4-rtl-sanity-orchestrator"
    task = "rat_p4_rtl_sanity_orchestrator__fixture"
    role_source = (REPO_ROOT / "agents" / f"{role}.md").read_text(encoding="utf-8")
    body = role_source.split("\n---\n", 1)[1].strip("\n")
    message = f"RAT-ROLE: rtl-agent-team:{role}\n{body}\n\nRAT-TASK:\nRead-only fixture task."
    event = _native_spawn_event(tmp_project)
    event["tool_input"] = {"task_name": task, "message": message,
                           "model": "gpt-6.3-astra", "fork_turns": "none"}
    spawn = HOOKS_DIR / "rtl-spawn-context.sh"
    complete = HOOKS_DIR / "rtl-audit-spawn-complete.sh"
    state = tmp_project / ".rat/state"
    active = {"skill": "rtl-p4-rapid-impl", "owner_session_id": _NATIVE_OTHER,
              "active": True, "all_complete": False}
    (state / "skill-active.json").write_text(json.dumps(active), encoding="utf-8")

    before = _native_spawn_snapshot(tmp_project)
    for fields in ({"task_name": "generic"}, {"task_name": "rat_rtl_coder"},
                   {"task_name": "rat_unknown_role", "message": message.replace(role, "unknown-role")},
                   {"message": f"RAT-ROLE: rtl-agent-team:{role}\nRAT-TASK:\nNo body"},
                   {"message": message.replace(body, body + " altered")},
                   {"agent_type": None}, {"agent_type": "worker"}):
        invalid = {**event, "tool_input": {**event["tool_input"], **fields}}
        assert run_hook(spawn, invalid) == {"continue": True}
        assert _native_spawn_snapshot(tmp_project) == before
    result = run_hook(spawn, event)
    assert result.get("hookSpecificOutput", {}).get("permissionDecision") == "deny", result
    assert _native_spawn_snapshot(tmp_project) == before

    active["owner_session_id"] = _NATIVE_OWNER
    (state / "skill-active.json").write_text(json.dumps(active), encoding="utf-8")
    assert run_hook(spawn, event) == {"continue": True}
    assert (state / "spawn-context.json").is_file()
    before = _native_spawn_snapshot(tmp_project)
    post = {**event, "hook_event_name": "PostToolUse",
            "tool_response": json.dumps({"task_name": f"/root/{task}"})}
    for fields in ({"session_id": _NATIVE_OTHER}, {"tool_use_id": "other-call"},
                   {"tool_response": json.dumps({"task_name": f"/root/other_{task}"})},
                   {"tool_response": json.dumps({"task_name": f"/root/{task}", "error": "failed"})},
                   {"hook_event_name": "PostToolUseFailure"},
                   {"tool_input": {**event["tool_input"], "message": message + " Changed."}},
                   {"tool_input": {**event["tool_input"], "agent_type": f"rtl-agent-team:{role}"}}):
        assert run_hook(complete, {**post, **fields}) == {"continue": True}
        assert _native_spawn_snapshot(tmp_project) == before
    assert run_hook(spawn, event)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert _native_spawn_snapshot(tmp_project) == before
    assert "SPAWN OK" in run_hook(complete, post)["hookSpecificOutput"]["additionalContext"]
    after = _native_spawn_snapshot(tmp_project)
    assert run_hook(complete, post) == {"continue": True}
    assert _native_spawn_snapshot(tmp_project) == after
    trace = audit / _NATIVE_OWNER / "trace.jsonl"
    events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert [entry["event"] for entry in events] == ["session_start", "spawn_start", "spawn_complete"]
    for entry in events[1:]:
        assert entry["agent"] == role
        assert entry["tool_use_id"] == event["tool_use_id"]
        assert entry["spawn_api"] == "v2"
        assert entry["requested_task_name"] == task
        assert entry["requested_role_body_sha256"] == hashlib.sha256(body.encode()).hexdigest()
        assert entry["requested_message_sha256"] == hashlib.sha256(message.encode()).hexdigest()
    assert events[2]["task_name"] == f"/root/{task}"
    assert events[2]["status"] == "success"


def test_native_v2_opaque_collaboration_requires_opt_in_and_correlates_by_task(tmp_project, monkeypatch):
    audit = _native_audit_sessions(tmp_project)
    task = "rat_test_plan_writer__pr15"
    event = _native_spawn_event(tmp_project)
    event["tool_name"] = "collaborationspawn_agent"
    event["tool_input"] = {
        "task_name": task,
        "message": "gAAAAABopaque-codex-v2-payload",
        "fork_turns": "none",
    }
    spawn = HOOKS_DIR / "rtl-spawn-context.sh"
    complete = HOOKS_DIR / "rtl-audit-spawn-complete.sh"
    assert run_hook(spawn, event) == {"continue": True}
    monkeypatch.setenv("RAT_ALLOW_OPAQUE_V2", "1")
    assert run_hook(spawn, event) == {"continue": True}
    post = {**event, "hook_event_name": "PostToolUse",
            "tool_response": json.dumps({"task_name": f"/root/{task}"})}
    assert run_hook(complete, post)["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    trace = audit / _NATIVE_OWNER / "trace.jsonl"
    events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert [entry["event"] for entry in events] == ["session_start", "spawn_start", "spawn_complete"]
    assert events[1]["agent"] == "opaque-v2"
    assert events[1]["handoff_mode"] == "opaque-v2"
    assert events[1]["role_identity"] == "UNVERIFIED"
    assert events[2]["task_name"] == f"/root/{task}"


@pytest.mark.parametrize("case", [
    "foreign", "phase", "same-phase-other-skill", "child", "legacy",
    "invalid-owner", "unowned-loop", "completed", "busy", "missing-audit", "replay",
])
def test_native_orchestrator_spawn_refusal_preserves_context(tmp_project, case):
    state = tmp_project / ".rat/state"
    audit = _native_audit_sessions(tmp_project)
    active = {"skill": "rtl-p4-rapid-impl", "owner_session_id": _NATIVE_OWNER,
              "active": True, "all_complete": False, "iteration": 3, "pending": "fixture"}
    if case == "invalid-owner":
        active["owner_session_id"] = None
    if case == "unowned-loop":
        active.pop("owner_session_id")
    if case == "completed":
        active["all_complete"] = True
    if case not in {"missing-audit", "replay"}:
        (state / "skill-active.json").write_text(json.dumps(active))
    manifest = state / "spawn-context.json"
    manifest.write_text('{"fixture":"owner manifest"}')
    lock = tmp_project / ".rat/phase-entry.lock"
    if case == "busy":
        lock.mkdir()
        (lock / "pid").write_text(str(os.getpid()))
        os.utime(lock, (1, 1))
    event = _native_spawn_event(tmp_project)
    if case == "foreign":
        event["session_id"] = _NATIVE_OTHER
    elif case == "phase":
        event["tool_input"]["agent_type"] = "rtl-agent-team:p5-verify-orchestrator"
    elif case == "same-phase-other-skill":
        event["tool_input"]["agent_type"] = "rtl-agent-team:p4-implement-orchestrator"
    elif case == "child":
        event["agent_id"] = _NATIVE_OTHER
    elif case == "legacy":
        event.update(tool_name="Agent", tool_input={
            "subagent_type": "rtl-agent-team:p4-rtl-sanity-orchestrator", "prompt": "fixture",
        })
    elif case == "missing-audit":
        event["session_id"] = "uninitialized-native-session"
    elif case == "replay":
        trace = audit / _NATIVE_OWNER / "trace.jsonl"
        with trace.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"event": "spawn_start", "tool_use_id": event["tool_use_id"],
                                     "status": "started", "agent": "p4-rtl-sanity-orchestrator",
                                     "spawn_api": "v1"}) + "\n")
    before = _native_spawn_snapshot(tmp_project)
    result = run_hook(HOOKS_DIR / "rtl-spawn-context.sh", event, env={"FLOCK_TIMEOUT": "0"})
    assert result["hookSpecificOutput"]["permissionDecision"] == "deny", result
    assert _native_spawn_snapshot(tmp_project) == before
    assert lock.exists() == (case == "busy")


def test_native_spawn_correlates_in_own_session_before_refresh(tmp_project):
    audit = _native_audit_sessions(tmp_project)
    state = tmp_project / ".rat/state"
    (state / "skill-active.json").write_text(json.dumps({
        "skill": "rtl-p4-rapid-impl", "owner_session_id": _NATIVE_OWNER,
        "active": True, "all_complete": False,
    }))
    event = _native_spawn_event(tmp_project)
    spawn = HOOKS_DIR / "rtl-spawn-context.sh"
    complete = HOOKS_DIR / "rtl-audit-spawn-complete.sh"
    assert run_hook(spawn, event) == {"continue": True}
    manifest = state / "spawn-context.json"
    assert json.loads(manifest.read_text())["pipeline"]["skill_invoked"] == "rtl-p4-rapid-impl"
    trace_a = audit / _NATIVE_OWNER / "trace.jsonl"
    trace_b = audit / _NATIVE_OTHER / "trace.jsonl"
    before = _native_spawn_snapshot(tmp_project)
    response = {"hook_event_name": "PostToolUse", "tool_response": json.dumps({
        "agent_id": "00000000-0000-4000-8000-000000000003",
    })}
    foreign = run_hook(complete, {**event, **response, "session_id": _NATIVE_OTHER})
    assert "SPAWN OK" not in foreign.get("hookSpecificOutput", {}).get("additionalContext", "")
    assert _native_spawn_snapshot(tmp_project) == before
    # A worker in a different session may have the same call ID, but it does
    # not refresh the shared manifest or consume the owner's pending receipt.
    worker = _native_spawn_event(tmp_project, _NATIVE_OTHER, "rtl-coder")
    assert run_hook(spawn, worker) == {"continue": True}
    assert "SPAWN OK" in run_hook(complete, {**worker, **response})["hookSpecificOutput"]["additionalContext"]
    assert trace_a.read_bytes() == before[trace_a.relative_to(tmp_project)][0]
    assert (manifest.read_bytes(), manifest.stat().st_mtime_ns) == before[manifest.relative_to(tmp_project)]
    assert "SPAWN OK" in run_hook(complete, {**event, **response})["hookSpecificOutput"]["additionalContext"]
    for trace, role in [(trace_a, "p4-rtl-sanity-orchestrator"), (trace_b, "rtl-coder")]:
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        assert [x["event"] for x in events] == ["session_start", "spawn_start", "spawn_complete"]
        assert [x["agent"] for x in events[1:]] == [role, role]
        assert [x["tool_use_id"] for x in events[1:]] == ["shared-call", "shared-call"]


def test_native_completion_refuses_linked_foreign_audit(tmp_project):
    import shutil

    audit = _native_audit_sessions(tmp_project)
    event = _native_spawn_event(tmp_project)
    assert run_hook(HOOKS_DIR / "rtl-spawn-context.sh", event) == {"continue": True}
    original = audit / _NATIVE_OWNER
    foreign = audit / _NATIVE_OTHER
    shutil.rmtree(foreign)
    foreign.symlink_to(original, target_is_directory=True)
    trace = original / "trace.jsonl"
    before = trace.read_bytes()
    response = {**event, "hook_event_name": "PostToolUse", "tool_response": json.dumps({
        "agent_id": "00000000-0000-4000-8000-000000000003",
    })}
    result = run_hook(HOOKS_DIR / "rtl-audit-spawn-complete.sh",
                      {**response, "session_id": _NATIVE_OTHER})
    assert "SPAWN OK" not in result.get("hookSpecificOutput", {}).get("additionalContext", "")
    assert trace.read_bytes() == before
    result = run_hook(HOOKS_DIR / "rtl-audit-spawn-complete.sh", response)
    assert "SPAWN OK" in result["hookSpecificOutput"]["additionalContext"]


def test_native_completion_refuses_hardlinked_foreign_trace(tmp_project):
    audit = _native_audit_sessions(tmp_project)
    event = _native_spawn_event(tmp_project)
    assert run_hook(HOOKS_DIR / "rtl-spawn-context.sh", event) == {"continue": True}
    original = audit / _NATIVE_OWNER / "trace.jsonl"
    foreign = audit / _NATIVE_OTHER / "trace.jsonl"
    foreign.unlink()
    os.link(original, foreign)
    before = original.read_bytes()
    response = {**event, "hook_event_name": "PostToolUse", "tool_response": json.dumps({
        "agent_id": "00000000-0000-4000-8000-000000000003",
    })}
    lock = original.with_name("trace.jsonl.lock")
    lock.mkdir()
    (lock / "pid").write_text(str(os.getpid()))
    result = run_hook(HOOKS_DIR / "rtl-audit-spawn-complete.sh",
                      {**response, "session_id": _NATIVE_OTHER})
    assert "SPAWN OK" not in result.get("hookSpecificOutput", {}).get("additionalContext", "")
    assert original.read_bytes() == before
    assert (lock / "pid").read_text() == str(os.getpid())
    foreign.unlink()
    (lock / "pid").unlink()
    lock.rmdir()
    result = run_hook(HOOKS_DIR / "rtl-audit-spawn-complete.sh", response)
    assert "SPAWN OK" in result["hookSpecificOutput"]["additionalContext"]


def test_session_end_and_reopen_retention(tmp_project):
    hook = HOOKS_DIR / "rtl-audit-init.sh"

    def event(sid, kind, **env):
        return run_hook(hook, {"cwd": str(tmp_project), "session_id": sid,
                               "hook_event_name": kind}, env=env)

    event(_NATIVE_OWNER, "SessionStart")
    audit = tmp_project / ".rat/audit"
    owner = audit / _NATIVE_OWNER
    assert (owner / "session-open").is_file()
    event(_NATIVE_OWNER, "SessionEnd")
    assert not (owner / "session-open").exists()
    assert json.loads((owner / "trace.jsonl").read_text().splitlines()[-1])["event"] == "session_end"
    # A resumed thread is open again, even if its SessionStart record is delayed.
    event(_NATIVE_OWNER, "SessionStart")
    event(_NATIVE_OTHER, "SessionStart", AUDIT_MAX_SESSIONS="1")
    assert (owner / "session-open").is_file()
    event(_NATIVE_OWNER, "SessionEnd")
    event(_NATIVE_OTHER, "SessionStart", AUDIT_MAX_SESSIONS="1")
    assert not owner.exists()
    assert (audit / _NATIVE_OTHER / "session-open").is_file()


@pytest.mark.parametrize("trace_content", [None, "{broken\n"])
def test_session_end_reports_incomplete_trace_and_keeps_open_receipt(tmp_project, trace_content):
    session = tmp_project / ".rat/audit" / _NATIVE_OWNER
    session.mkdir(parents=True)
    marker = session / "session-open"
    marker.touch()
    trace = session / "trace.jsonl"
    if trace_content is not None:
        trace.write_text(trace_content, encoding="utf-8")

    outcome = run_hook(HOOKS_DIR / "rtl-audit-init.sh", {
        "cwd": str(tmp_project), "session_id": _NATIVE_OWNER, "hook_event_name": "SessionEnd",
    })

    assert outcome.get("rc") == 1
    assert "session remains open" in outcome["stderr"]
    assert marker.is_file()
    if trace_content is None:
        assert not trace.exists()
    else:
        assert trace.read_text(encoding="utf-8") == trace_content
