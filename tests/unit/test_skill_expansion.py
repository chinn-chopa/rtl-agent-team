"""Direct slash commands must obey the same prerequisites and completion state."""

import json
import os
import subprocess

import pytest

from tests.conftest import HOOKS_DIR, REPO_ROOT, run_hook


@pytest.fixture(params=[{}, {"RTL_FORCE_PYTHON_PARSER": "1"}, {"RTL_FORCE_JSON_FALLBACK": "1"}])
def expansion_env(request, tmp_project):
    marker = tmp_project / ".claude/rules/rtl-coding-conventions.md"
    marker.parent.mkdir(parents=True)
    marker.write_text("# project conventions\n")
    return {"HOME": str(tmp_project / "home"), "CLAUDE_PLUGIN_ROOT": str(REPO_ROOT), **request.param}


def expand(project, env, command="rtl-agent-team:rtl-p4-rapid-impl", **fields):
    payload = {
        "cwd": str(project), "session_id": "expansion-session",
        "hook_event_name": "UserPromptExpansion", "expansion_type": "slash_command",
        "command_name": command, "command_source": "plugin",
        "prompt": f"/{command} example", **fields,
    }
    return run_hook(HOOKS_DIR / "rtl-skill-expansion.sh", payload, env=env)


def test_expansion_creates_phase_and_completion_state(tmp_project, expansion_env):
    result = expand(tmp_project, expansion_env)
    assert result["hookSpecificOutput"]["hookEventName"] == "UserPromptExpansion"
    assert "Completion criteria" in result["hookSpecificOutput"]["additionalContext"]
    state = tmp_project / ".rat/state"
    assert json.loads((state / "skill-active.json").read_text())["skill"] == "rtl-p4-rapid-impl"
    assert json.loads((state / "compliance-state.json").read_text())["phase"] == "rtl-p4-rapid-impl"
    assert (state / "p4-state.json").exists()
    assert (state / "spawn-context.json").exists()


@pytest.mark.parametrize("fields", [
    {"command": "another-plugin:rtl-p4-rapid-impl"},
    {"command": "rtl-p4-rapid-impl", "prompt": "/rtl-p4-rapid-impl"},
    {"expansion_type": "mcp_prompt"},
    {"command": "another-plugin:run", "tool_input": {"skill": "rtl-agent-team:rtl-p4-rapid-impl"}},
])
def test_foreign_expansions_leave_no_rat_state(tmp_project, expansion_env, fields):
    before = list((tmp_project / ".rat/state").iterdir())
    assert expand(tmp_project, expansion_env, **fields) == {"continue": True}
    assert list((tmp_project / ".rat/state").iterdir()) == before


def test_qualified_prompt_disambiguates_short_command_name(tmp_project, expansion_env):
    result = expand(tmp_project, expansion_env, command="rtl-p4-rapid-impl",
                    prompt="/rtl-agent-team:rtl-p4-rapid-impl example")
    assert result["hookSpecificOutput"]["hookEventName"] == "UserPromptExpansion"
    assert (tmp_project / ".rat/state/skill-active.json").exists()


def test_p5b_denial_preserves_prior_phase_state(tmp_project, expansion_env):
    state = tmp_project / ".rat/state"
    (state / "compliance-state.json").write_text('{"phase":"previous"}')
    (state / "compliance-report.json").write_text('{"verdict":"PASS"}')
    snapshot = {p.name: p.read_bytes() for p in state.iterdir()}
    result = expand(tmp_project, expansion_env, "rtl-agent-team:rtl-p5b-silicon-validation")
    assert result["decision"] == "block"
    assert "P5A" in result["reason"]
    assert result.get("continue") is not False
    assert {p.name: p.read_bytes() for p in state.iterdir()} == snapshot


@pytest.mark.parametrize("gates", [
    {"lint": {"verdict": "pass"}},
    {"p5a_exit": {}, "regression": {"verdict": "pass"}},
    {"p5a_exit": {"verdict": "pass\nfail"}},
    {"p5a_exit": {"verdict": ["pass"]}},
])
def test_p5b_rejects_pass_outside_the_exact_exit_verdict(tmp_project, expansion_env, gates):
    state = tmp_project / ".rat/state"
    (state / "p5a-state.json").write_text(json.dumps({"gates": gates}, indent=2))
    result = expand(tmp_project, expansion_env, "rtl-agent-team:rtl-p5b-silicon-validation")
    assert result["decision"] == "block"
    assert not (state / "p5b-state.json").exists()
    assert not (state / "skill-active.json").exists()


def test_p5b_requires_a_structured_parser_for_a_valid_exit_verdict(tmp_project, expansion_env):
    state = tmp_project / ".rat/state"
    (state / "p5a-state.json").write_text('{"gates":{"p5a_exit":{"verdict":"pass"}}}')
    result = expand(tmp_project, expansion_env, "rtl-agent-team:rtl-p5b-silicon-validation")
    if expansion_env.get("RTL_FORCE_JSON_FALLBACK"):
        assert result["decision"] == "block"
        assert not (state / "p5b-state.json").exists()
    else:
        assert result["hookSpecificOutput"]["hookEventName"] == "UserPromptExpansion"
        assert (state / "p5b-state.json").exists()


def test_expansion_without_setup_advises_without_completion_loop(tmp_path):
    result = expand(tmp_path, {"HOME": str(tmp_path / "home")})
    assert result["hookSpecificOutput"]["hookEventName"] == "UserPromptExpansion"
    assert "without project initialization" in result["hookSpecificOutput"]["additionalContext"]
    assert not (tmp_path / ".rat").exists()


def test_tool_preflight_preserves_phase_until_the_skill_succeeds(tmp_project, expansion_env):
    state = tmp_project / ".rat/state"
    prior = state / "compliance-report.json"
    prior.write_text('{"verdict":"PASS","phase":"previous"}')
    payload = {"cwd": str(tmp_project), "hook_event_name": "PreToolUse",
               "tool_input": {"skill": "rtl-agent-team:rtl-p4-rapid-impl"}}
    run_hook(HOOKS_DIR / "rtl-phase-state-bootstrap.sh", payload, env=expansion_env)
    assert prior.exists()
    assert not (state / "p4-state.json").exists()
    payload["hook_event_name"] = "PostToolUse"
    result = run_hook(HOOKS_DIR / "rtl-phase-state-bootstrap.sh", payload, env=expansion_env)
    assert not prior.exists()
    assert (state / "p4-state.json").exists()
    assert result["hookSpecificOutput"]["hookEventName"] == "PostToolUse"


@pytest.mark.parametrize("event", [
    {"hook_event_name": "UserPromptSubmit", "skill": "rtl-agent-team:rtl-p4-rapid-impl",
     "prompt": "$rtl-agent-team:rtl-p4-rapid-impl"},
    {"hook_event_name": "PostToolUse", "tool_name": "Bash",
     "tool_input": {"skill": "rtl-agent-team:rtl-p4-rapid-impl"}},
    {"hook_event_name": "PostToolUseFailure", "tool_name": "Skill",
     "tool_input": {"skill": "rtl-agent-team:rtl-p4-rapid-impl"}},
])
def test_unrelated_or_failed_events_cannot_activate_skill(tmp_project, expansion_env, event):
    state = tmp_project / ".rat/state"
    (state / "compliance-report.json").write_text('{"verdict":"PASS","phase":"previous"}')
    before = {p.name: p.read_bytes() for p in state.iterdir()}
    payload = {"cwd": str(tmp_project), "session_id": "unrelated-fixture", **event}
    for hook in ("rtl-phase-state-bootstrap.sh", "rtl-skill-activation.sh"):
        result = run_hook(HOOKS_DIR / hook, payload, env=expansion_env)
        assert result == {"continue": True}, (hook, result)
        assert {p.name: p.read_bytes() for p in state.iterdir()} == before, hook


def native_entry(project, skill, session="00000000-0000-4000-8000-000000000001", plugin_root=REPO_ROOT):
    """Explicit command from a running skill; not a fabricated host hook."""
    marker = project / ".claude/rules/rtl-coding-conventions.md"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("# project conventions\n")
    env = {
        **os.environ,
        "HOME": str(project / "home"),
        "CLAUDE_PLUGIN_ROOT": str(plugin_root),
        "RAT_PROJECT_ROOT": str(project),
        "CODEX_THREAD_ID": session,
    }
    return subprocess.run(
        ["sh", str(plugin_root / "hooks/rtl-skill-expansion.sh"), "--native-entry", skill],
        cwd=project, env=env, input="", text=True, capture_output=True, timeout=30,
    )


def test_explicit_native_phase_entry_reuses_bootstrap_and_completion(tmp_project):
    state = tmp_project / ".rat/state"
    prior = state / "compliance-report.json"
    prior.write_text('{"verdict":"PASS","phase":"previous"}')
    result = native_entry(tmp_project, "rtl-agent-team:rtl-p4-rapid-impl")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (state / "skill-active.json").is_file(), "explicit phase entry did not start completion tracking"
    assert json.loads((state / "skill-active.json").read_text())["skill"] == "rtl-p4-rapid-impl"
    assert json.loads((state / "compliance-state.json").read_text())["phase"] == "rtl-p4-rapid-impl"
    assert (state / "p4-state.json").is_file()
    manifest = json.loads((state / "spawn-context.json").read_text())
    assert manifest["pipeline"]["current_phase"] == 4
    assert manifest["pipeline"]["skill_invoked"] == "rtl-p4-rapid-impl"
    assert not prior.exists()


@pytest.mark.parametrize("skill", [
    "rtl-agent-team:rtl-p5b-silicon-validation",
    "other-plugin:rtl-p4-rapid-impl",
    "rtl-agent-team:nonexistent-fixture-skill",
])
def test_explicit_native_phase_entry_refusal_preserves_state(tmp_project, skill):
    state = tmp_project / ".rat/state"
    (state / "compliance-state.json").write_text('{"phase":"previous"}')
    (state / "compliance-report.json").write_text('{"verdict":"PASS"}')
    before = {p.name: p.read_bytes() for p in state.iterdir()}
    result = native_entry(tmp_project, skill)
    assert result.returncode != 0, result.stdout + result.stderr
    if skill.endswith("rtl-p5b-silicon-validation"):
        assert "P5A" in result.stdout + result.stderr
    assert {p.name: p.read_bytes() for p in state.iterdir()} == before

def test_internal_explicit_entry_event_requires_command_route(tmp_project, expansion_env):
    state = tmp_project / ".rat/state"
    before = {p.name: p.read_bytes() for p in state.iterdir()}
    payload = {"cwd": str(tmp_project), "session_id": "unrelated-fixture",
               "hook_event_name": "RatExplicitSkillEntry",
               "skill": "rtl-agent-team:rtl-p4-rapid-impl"}
    for hook in ("rtl-skill-expansion.sh", "rtl-phase-state-bootstrap.sh", "rtl-skill-activation.sh"):
        assert run_hook(HOOKS_DIR / hook, payload, env=expansion_env) == {"continue": True}
        assert {p.name: p.read_bytes() for p in state.iterdir()} == before


@pytest.mark.parametrize("foreign", [False, True])
def test_native_entry_preserves_active_owner_progress(tmp_project, foreign):
    """A repeated command must not restart the owner's active phase."""
    skill = "rtl-agent-team:rtl-p4-rapid-impl"
    owner = "00000000-0000-4000-8000-000000000001"
    other = "00000000-0000-4000-8000-000000000002"
    first = native_entry(tmp_project, skill, session=owner)
    assert first.returncode == 0, first.stdout + first.stderr
    state = tmp_project / ".rat/state"
    active = state / "skill-active.json"
    progress = json.loads(active.read_text())
    assert progress["owner_session_id"] == owner
    progress["pending"] = "fixture remaining criterion"
    progress["iteration"] = 3
    active.write_text(json.dumps(progress))
    (state / "compliance-report.json").write_text('{"verdict":"PASS","phase":"rtl-p4-rapid-impl"}')
    snapshot = {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in state.iterdir() if p.is_file()}
    repeat = native_entry(tmp_project, skill, session=other if foreign else owner)
    assert (repeat.returncode != 0) == foreign, repeat.stdout + repeat.stderr
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
            for p in state.iterdir() if p.is_file()} == snapshot
    assert not list(state.glob("*.lock"))
    assert not (tmp_project / ".rat/phase-entry.lock").exists()


def test_native_entry_does_not_adopt_unowned_legacy_loop(tmp_project):
    state = tmp_project / ".rat/state"
    (state / "skill-active.json").write_text(json.dumps({
        "skill": "rtl-p4-rapid-impl", "active": True, "all_complete": False,
        "pending": "existing legacy work", "iteration": 3,
    }))
    before = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
    result = native_entry(tmp_project, "rtl-agent-team:rtl-p4-rapid-impl")
    assert result.returncode != 0, result.stdout + result.stderr
    assert {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()} == before
    assert not list(state.glob("*.lock"))
    assert not (tmp_project / ".rat/phase-entry.lock").exists()


def test_native_entry_concurrent_threads_have_one_owner(tmp_project):
    from concurrent.futures import ThreadPoolExecutor

    skill = "rtl-agent-team:rtl-p4-rapid-impl"
    sessions = ["00000000-0000-4000-8000-000000000001",
                "00000000-0000-4000-8000-000000000002"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda sid: native_entry(tmp_project, skill, session=sid), sessions))
    winners = [sid for sid, result in zip(sessions, results) if result.returncode == 0]
    assert len(winners) == 1, [(r.returncode, r.stdout, r.stderr) for r in results]
    state = tmp_project / ".rat/state"
    active = json.loads((state / "skill-active.json").read_text())
    assert active["owner_session_id"] == winners[0]
    assert not list(state.glob("*.lock"))
    assert not (tmp_project / ".rat/phase-entry.lock").exists()


def test_native_entry_never_reclaims_an_existing_lock_by_age(tmp_project, monkeypatch):
    lock = tmp_project / ".rat/phase-entry.lock"
    lock.mkdir()
    pid = lock / "pid"
    pid.write_text(str(os.getpid()))
    os.utime(lock, (1, 1))
    monkeypatch.setenv("FLOCK_TIMEOUT", "0")
    result = native_entry(tmp_project, "rtl-agent-team:rtl-p4-rapid-impl")
    assert result.returncode != 0, result.stdout + result.stderr
    assert lock.is_dir()
    assert pid.read_text() == str(os.getpid())
    assert not list((tmp_project / ".rat/state").iterdir())


def test_native_p5b_resume_revalidates_preflight_without_resetting_state(tmp_project):
    state = tmp_project / ".rat/state"
    p5a = state / "p5a-state.json"
    p5a.write_text('{"gates":{"p5a_exit":{"verdict":"pass"}}}')
    skill = "rtl-agent-team:rtl-p5b-silicon-validation"
    first = native_entry(tmp_project, skill)
    assert first.returncode == 0, first.stdout + first.stderr
    p5a.write_text('{"gates":{"p5a_exit":{"verdict":"fail"}}}')
    snapshot = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
    repeat = native_entry(tmp_project, skill)
    assert repeat.returncode != 0
    assert "P5A" in repeat.stdout + repeat.stderr
    assert {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()} == snapshot
    assert not (tmp_project / ".rat/phase-entry.lock").exists()


@pytest.mark.parametrize("kind", ["foreign", "same", "invalid", "busy"])
def test_legacy_skill_calls_cannot_overwrite_native_phase(tmp_project, expansion_env, kind):
    state = tmp_project / ".rat/state"
    owner = "00000000-0000-4000-8000-000000000001"
    session = owner if kind == "same" else "legacy-other-session"
    lock = tmp_project / ".rat/phase-entry.lock"
    if kind == "busy":
        lock.mkdir()
        (lock / "pid").write_text(str(os.getpid()))
        os.utime(lock, (1, 1))
    else:
        (state / "skill-active.json").write_text(json.dumps({
            "skill": "rtl-p4-rapid-impl", "active": True, "all_complete": False,
            "owner_session_id": None if kind == "invalid" else owner,
            "iteration": 3, "pending": "fixture pending",
        }))
    (state / "compliance-state.json").write_text('{"phase":"rtl-p4-rapid-impl"}')
    (state / "compliance-report.json").write_text('{"verdict":"PASS"}')
    (state / "spawn-context.json").write_text('{"fixture":"owner manifest"}')
    snapshot = {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in state.iterdir() if p.is_file()}
    env = {**expansion_env, "FLOCK_TIMEOUT": "0"}
    skill = "rtl-agent-team:rtl-p4-rapid-impl"
    payload = {"cwd": str(tmp_project), "session_id": session,
               "hook_event_name": "PreToolUse", "tool_name": "Skill",
               "tool_input": {"skill": skill}}
    denied = run_hook(HOOKS_DIR / "rtl-phase-state-bootstrap.sh", payload, env=env)
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    payload["hook_event_name"] = "PostToolUse"
    for hook in ("rtl-phase-state-bootstrap.sh", "rtl-skill-activation.sh"):
        result = run_hook(HOOKS_DIR / hook, payload, env=env)
        output = result["hookSpecificOutput"]
        assert output["hookEventName"] == "PostToolUse"
        assert "Phase entry refused" in output["additionalContext"]
        assert "ACTIVATED" not in output["additionalContext"]
    result = expand(tmp_project, env, command=skill, session_id=session)
    assert result["decision"] == "block"
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
            for p in state.iterdir() if p.is_file()} == snapshot
    assert lock.exists() == (kind == "busy")
    if kind == "busy":
        assert (lock / "pid").read_text() == str(os.getpid())


def test_native_owner_does_not_block_passive_policy(tmp_project, expansion_env):
    state = tmp_project / ".rat/state"
    (state / "skill-active.json").write_text(json.dumps({
        "skill": "rtl-p4-rapid-impl", "owner_session_id": "00000000-0000-4000-8000-000000000001",
        "active": True, "all_complete": False, "iteration": 3, "pending": "fixture pending",
    }))
    before = {p.name: p.read_bytes() for p in state.iterdir()}
    skill = "rtl-agent-team:rtl-p4-rapid-impl-policy"
    assert expand(tmp_project, expansion_env, command=skill) == {"continue": True}
    assert {p.name: p.read_bytes() for p in state.iterdir()} == before
    assert not (tmp_project / ".rat/phase-entry.lock").exists()


def test_expansion_preserves_late_activation_refusal(tmp_project, expansion_env):
    import shutil

    # Deterministic interleaving: the bootstrap returned, then native entry
    # established an owner before the actual legacy activation hook ran.
    staged = tmp_project / "staged-hooks"
    shutil.copytree(HOOKS_DIR, staged)
    active = tmp_project / ".rat/state/skill-active.json"
    owner_state = {
        "skill": "rtl-p4-rapid-impl", "owner_session_id": "00000000-0000-4000-8000-000000000001",
        "active": True, "all_complete": False, "iteration": 3, "pending": "fixture pending",
    }
    receipt = json.dumps(owner_state)
    (staged / "rtl-phase-state-bootstrap.sh").write_text(
        "#!/bin/sh\ncat >/dev/null\n"
        + "printf '%s' '" + receipt + "' > \"$FIXTURE_ACTIVE\"\n"
        + "printf '%s' '{\"continue\":true,\"hookSpecificOutput\":"
          "{\"hookEventName\":\"UserPromptExpansion\",\"additionalContext\":\"fixture bootstrap\"}}'\n"
    )
    skill = "rtl-agent-team:rtl-p4-rapid-impl"
    payload = {"cwd": str(tmp_project), "session_id": "legacy", "hook_event_name": "UserPromptExpansion",
               "expansion_type": "slash_command", "command_name": skill, "command_source": "plugin",
               "prompt": f"/{skill}"}
    result = run_hook(staged / "rtl-skill-expansion.sh", payload,
                      env={**expansion_env, "FIXTURE_ACTIVE": str(active)})
    assert result["decision"] == "block"
    assert json.loads(active.read_text()) == owner_state
    assert not (tmp_project / ".rat/phase-entry.lock").exists()


def test_native_owner_completion_releases_phase_for_next_session(tmp_project):
    """Completed owner state, not age or a foreign claim, permits the next entry."""
    owner = "00000000-0000-4000-8000-000000000001"
    other = "00000000-0000-4000-8000-000000000002"
    skill = "rtl-agent-team:rtl-p4-rapid-impl"
    first = native_entry(tmp_project, skill, session=owner)
    assert first.returncode == 0, first.stdout + first.stderr
    state = tmp_project / ".rat/state"
    active = state / "skill-active.json"
    receipt = json.loads(active.read_text())
    # Fixture marks completion; actual EDA and criterion evidence are tested
    # separately. The Stop gate must not grant ownership based on this alone.
    receipt.update(all_complete=True, pending="")
    active.write_text(json.dumps(receipt))
    before = active.read_bytes()
    denied = native_entry(tmp_project, skill, session=other)
    assert denied.returncode != 0
    assert active.read_bytes() == before
    foreign_stop = run_hook(HOOKS_DIR / "rtl-skill-completion-gate.sh", {
        "cwd": str(tmp_project), "session_id": other, "hook_event_name": "Stop",
        "stop_hook_active": False,
    })
    assert foreign_stop == {"continue": True}
    assert active.read_bytes() == before
    owner_stop = run_hook(HOOKS_DIR / "rtl-skill-completion-gate.sh", {
        "cwd": str(tmp_project), "session_id": owner, "hook_event_name": "Stop",
        "stop_hook_active": False,
    })
    assert owner_stop == {"continue": True}, owner_stop
    assert not active.exists()
    second = native_entry(tmp_project, skill, session=other)
    assert second.returncode == 0, second.stdout + second.stderr
    assert json.loads(active.read_text())["owner_session_id"] == other
    assert not (tmp_project / ".rat/phase-entry.lock").exists()


@pytest.mark.parametrize("short,target", [
    ("rtl-p4-rapid-impl", "p4-state.json"),
    ("rtl-p5b-silicon-validation", "p5b-state.json"),
])
@pytest.mark.parametrize("bad", ["target", "manifest", "report", "compliance"])
def test_native_entry_refuses_nonregular_bootstrap_targets(tmp_project, short, target, bad):
    state = tmp_project / ".rat/state"
    if short == "rtl-p5b-silicon-validation":
        (state / "p5a-state.json").write_text('{"gates":{"p5a_exit":{"verdict":"pass"}}}')
    path = state / {"target": target, "manifest": "spawn-context.json",
                    "report": "compliance-report.json", "compliance": "compliance-state.json"}[bad]
    path.mkdir()
    before = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
    result = native_entry(tmp_project, "rtl-agent-team:" + short)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "ACTIVATED" not in result.stdout
    assert not (state / "skill-active.json").exists()
    assert path.is_dir() and not list(path.iterdir())
    assert {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()} == before


@pytest.mark.parametrize("short,policy,target", [
    ("rtl-p4-rapid-impl", "rtl-p4-rapid-impl-policy", "p4-state.json"),
    ("rtl-p5b-silicon-validation", "rtl-silicon-validation-policy", "p5b-state.json"),
])
@pytest.mark.parametrize("fault", ["missing-template", "invalid-template", "failed-write"])
def test_native_entry_bootstrap_error_never_activates(tmp_project, short, policy, target, fault):
    import shutil

    stage = tmp_project / "staged-plugin"
    shutil.copytree(REPO_ROOT / "hooks", stage / "hooks")
    shutil.copytree(REPO_ROOT / "scripts", stage / "scripts")
    shutil.copytree(REPO_ROOT / "skills" / short, stage / "skills" / short)
    shutil.copytree(REPO_ROOT / "skills" / policy, stage / "skills" / policy)
    shutil.copy2(REPO_ROOT / "skill-completion-criteria.json", stage)
    template = stage / "skills" / policy / "templates" / target
    if fault == "missing-template":
        template.unlink()
    elif fault == "invalid-template":
        template.write_text("invalid JSON")
    else:
        helper = stage / "hooks/lib/rat-dir-util.sh"
        content = helper.read_text()
        assert "ratu_state_write() {\n" in content
        helper.write_text(content.replace("ratu_state_write() {\n",
            'ratu_state_write() {\n  case "$1" in */' + target + ') return 1 ;; esac\n', 1))
    state = tmp_project / ".rat/state"
    if short == "rtl-p5b-silicon-validation":
        (state / "p5a-state.json").write_text('{"gates":{"p5a_exit":{"verdict":"pass"}}}')
    result = native_entry(tmp_project, "rtl-agent-team:" + short, plugin_root=stage)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "ACTIVATED" not in result.stdout
    assert not (state / "skill-active.json").exists()
    assert not (state / target).exists()
    assert not (tmp_project / ".rat/phase-entry.lock").exists()


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("change", ["delete", "same-second", "equal", "retired"])
def test_native_p5b_requires_fresh_p5a_after_tracked_changes(tmp_project, resume, change):
    state = tmp_project / ".rat/state"
    p5a = state / "p5a-state.json"
    p5a.write_text('{"gates":{"p5a_exit":{"verdict":"pass"}}}')
    rtl = tmp_project / "rtl/top.sv"
    rtl.parent.mkdir()
    rtl.write_text("module top; endmodule\n")
    skill = "rtl-agent-team:rtl-p5b-silicon-validation"
    if resume:
        first = native_entry(tmp_project, skill)
        assert first.returncode == 0, first.stdout + first.stderr
    os.utime(p5a, ns=(1000000100000000, 1000000100000000))
    rtl.write_text("module changed; endmodule\n")
    os.utime(rtl, ns=(1000000900000000, 1000000900000000))
    track = state / "rtl-modified-files.txt"
    track.write_text("rtl/top.sv\n")
    if change == "delete":
        rtl.unlink()
    elif change == "equal":
        os.utime(rtl, ns=(1000000100000000, 1000000100000000))
    elif change == "retired":
        run_hook(HOOKS_DIR / "rtl-edit-tracker.sh", {
            "cwd": str(tmp_project), "file_path": str(rtl),
        })
        track.unlink()
        assert (state / "p5a-rtl-changed").is_file()
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in state.iterdir() if p.is_file()}
    result = native_entry(tmp_project, skill)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "P5A" in result.stdout + result.stderr
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in state.iterdir() if p.is_file()} == before
    # Fresh closure fixture; a deleted input must also be reconciled.
    if change == "delete":
        rtl.write_text("module repaired; endmodule\n")
    latest = max(p.stat().st_mtime_ns for p in (rtl, *(state.glob("p5a-rtl-changed"))))
    os.utime(p5a, ns=(latest + 2_000_000_000, latest + 2_000_000_000))
    fixed = native_entry(tmp_project, skill)
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    assert ("RESUMED" if resume else "ACTIVATED") in fixed.stdout


def _stage_p5a_tracker(tmp_path_factory, fault):
    """Use actual hooks and measurement code, injecting only the write error."""
    import shutil

    stage = tmp_path_factory.mktemp("watermark-plugin")
    shutil.copytree(REPO_ROOT / "hooks", stage / "hooks")
    shutil.copytree(REPO_ROOT / "scripts", stage / "scripts")
    helper = stage / "hooks/lib/rat-dir-util.sh"
    # The historical in-place touch is refused in every case. The new primary
    # atomic replacement works unless the injected rename is also refused.
    injection = '''
touch() {
  case "$*" in */p5a-rtl-changed) return 1 ;; esac
  command touch "$@"
}
'''
    if fault in ("replace", "all"):
        injection += '''
mv() {
  case "$*" in */p5a-rtl-changed) return 1 ;; esac
  command mv "$@"
}
'''
    if fault == "all":
        injection += '''
mktemp() {
  case "$1" in */p5a-rtl-changed-recovery.*) return 1 ;; esac
  command mktemp "$@"
}
'''
    helper.write_text(helper.read_text() + injection)
    return stage / "hooks/rtl-edit-tracker.sh"


def _p5a_edit_fixture(project):
    state = project / ".rat/state"
    p5a = state / "p5a-state.json"
    p5a.write_text('{"gates":{"p5a_exit":{"verdict":"pass"}},"status":"completed"}')
    watermark = state / "p5a-rtl-changed"
    watermark.touch()
    rtl = project / "rtl/top.sv"
    rtl.parent.mkdir()
    rtl.write_text("module top; endmodule\n")
    os.utime(rtl, (1000000, 1000000))
    os.utime(watermark, (1000000, 1000000))
    os.utime(p5a, (1000001, 1000001))
    return state, p5a, watermark, rtl


def _measured_p5a_edit(project, hook, rtl):
    payload = {
        "cwd": str(project),
        "session_id": "00000000-0000-4000-8000-000000000001",
        "tool_use_id": "watermark-fault",
        "tool_name": "apply_patch",
        "tool_input": {"command": "*** Begin Patch\n*** Update File: rtl/top.sv\n@@\n-module top; endmodule\n+module changed; endmodule\n*** End Patch"},
    }
    assert run_hook(hook, {**payload, "hook_event_name": "PreToolUse"}) == {"continue": True}
    rtl.write_text("module changed; endmodule\n")
    return run_hook(hook, {**payload, "hook_event_name": "PostToolUse"})


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("fault", ["touch", "replace", "busy"])
@pytest.mark.parametrize("retirement", ["pass", "waiver"])
def test_failed_p5a_watermark_cannot_be_forgotten_by_verification(
    tmp_project, tmp_path_factory, resume, fault, retirement
):
    """A real measured edit survives either actual Rule 5 retirement path."""
    import hashlib

    state, p5a, watermark, rtl = _p5a_edit_fixture(tmp_project)
    skill = "rtl-agent-team:rtl-p5b-silicon-validation"
    if resume:
        first = native_entry(tmp_project, skill)
        assert first.returncode == 0, first.stdout + first.stderr
    hook = _stage_p5a_tracker(tmp_path_factory, fault)
    lock = state / "p5a-rtl-changed.lock"
    if fault == "busy":
        lock.mkdir()
        (lock / "pid").write_text(str(os.getpid()))
    old_mtime = watermark.stat().st_mtime_ns
    result = _measured_p5a_edit(tmp_project, hook, rtl)
    assert result.get("continue") is True, result
    assert (state / "rtl-modified-files.txt").read_text().splitlines() == ["rtl/top.sv"]
    if fault == "busy":
        # The competing holder, not the edit hook, retires this fixture lock.
        assert (lock / "pid").read_text() == str(os.getpid())
        (lock / "pid").unlink()
        lock.rmdir()
    receipts = list(state.glob("p5a-rtl-changed-recovery.*"))
    if fault == "touch":
        assert watermark.stat().st_mtime_ns > old_mtime
        assert not receipts
    else:
        assert watermark.stat().st_mtime_ns == old_mtime
        assert len(receipts) == 1 and receipts[0].is_file()
    assert not lock.exists()
    # Invoke the actual Stop gate, rather than deleting the track in the test.
    if retirement == "waiver":
        (state / "rtl-verify-waiver").touch()
    else:
        log = state / "passing-simulation.log"
        log.write_text("RAT_SIM_PASS\n")
        evidence = {"verdict": "PASS",
                    "sources": {str(rtl.resolve()): hashlib.sha256(rtl.read_bytes()).hexdigest()},
                    "log": str(log), "log_sha256": hashlib.sha256(log.read_bytes()).hexdigest()}
        (state / "verify-evidence.json").write_text(json.dumps({"schema_version": 1, "runs": [evidence]}))
    stop = run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh",
                    {"cwd": str(tmp_project), "hook_event_name": "Stop",
                     "stop_hook_active": False})
    assert stop.get("decision") != "block", stop
    assert not list(state.glob("rtl-modified-files*.txt"))
    assert not (state / "rtl-verify-waiver").exists()
    assert all(receipt.is_file() for receipt in receipts)
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in state.iterdir() if p.is_file()}
    denied = native_entry(tmp_project, skill)
    assert denied.returncode != 0, denied.stdout + denied.stderr
    assert "stale functional closure" in denied.stdout + denied.stderr
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in state.iterdir() if p.is_file()} == before
    # A new P5A closure fixture supersedes both ordinary and recovery receipts.
    p5a.write_text('{"gates":{"p5a_exit":{"verdict":"pass"}},"status":"completed","fixture":"renewed"}')
    latest = max(p.stat().st_mtime_ns for p in (rtl, watermark, *receipts))
    os.utime(p5a, ns=(latest + 2_000_000_000,) * 2)
    renewed = native_entry(tmp_project, skill)
    assert renewed.returncode == 0, renewed.stdout + renewed.stderr
    assert ("RESUMED" if resume else "ACTIVATED") in renewed.stdout


def test_p5a_total_watermark_failure_requires_recovery(tmp_project, tmp_path_factory):
    state, p5a, watermark, rtl = _p5a_edit_fixture(tmp_project)
    # A previous pending track is deliberately left in the ordinary namespace.
    track = state / "rtl-modified-files.txt"
    track.write_text("rtl/top.sv\n")
    hook = _stage_p5a_tracker(tmp_path_factory, "all")
    result = _measured_p5a_edit(tmp_project, hook, rtl)
    assert result.get("rc") == 2, result
    assert "recover state" in result["stderr"]
    assert track.read_text() == "rtl/top.sv\n"
    lock = state / "p5a-rtl-changed.lock"
    assert (lock / "pid").is_file()
    assert not list(state.glob("p5a-rtl-changed-recovery.*"))
    # Even retirement of the previous track must not release this guard.
    (state / "rtl-verify-waiver").touch()
    stop = run_hook(HOOKS_DIR / "rtl-verify-stop-gate.sh", {"cwd": str(tmp_project)})
    assert stop.get("decision") != "block", stop
    assert not track.exists()
    assert lock.is_dir()
    result = native_entry(tmp_project, "rtl-agent-team:rtl-p5b-silicon-validation")
    assert result.returncode != 0, result.stdout + result.stderr
    assert "stale functional closure" in result.stdout + result.stderr
    assert not (state / "skill-active.json").exists()
