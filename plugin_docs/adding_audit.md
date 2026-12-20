# Audit Logging & Decision Visualization — Design Rationale (v2)

## Purpose

This document describes the audit logging infrastructure added to RTL Agent Team.
The system captures agent spawning, skill invocation, artifact generation, and
design decision events in a structured, append-only trace log.

## Architecture

### Data Flow

```
Hook Events (SessionStart/PreToolUse/PostToolUse/Stop)
    → audit-util.sh (POSIX sh library)
    → .rat/audit/{session_id}/trace.jsonl
```

### Components

| Component | File | Role |
|-----------|------|------|
| Audit Utility Library | `hooks/lib/audit-util.sh` | Session init, trace append, prompt save, prune |
| Session Initializer | `hooks/rtl-audit-init.sh` | SessionStart: create audit dir, cache session ID |
| Subagent Diagnostic | `hooks/rtl-audit-subagent.sh` | SubagentStart/Stop: experimental event capture |
| Spawn Tracer | `hooks/rtl-spawn-context.sh` | PreToolUse:Agent: spawn_start event |
| Spawn Complete | `hooks/rtl-audit-spawn-complete.sh` | PostToolUse:Agent: spawn_complete event |
| Artifact Tracer | `hooks/rtl-edit-tracker.sh` | PostToolUse:Edit/Write: artifact_write for docs/ |
| Skill Tracer | `hooks/rtl-skill-activation.sh` | PostToolUse:Skill: skill_invoke event |
| RAT Protocol | `plugin_docs/agent-lib/audit-output-protocol.md` | Agent structured output annotation standard |
| CLI Viewer | `scripts/show-audit.sh` | Terminal viewer with ANSI colors |
| Summary Generator | `scripts/generate-audit-summary.sh` | trace.jsonl → summary.md conversion |

### trace.jsonl Schema

```json
{
  "ts": "ISO-8601 timestamp",
  "seq": "monotonic sequence number",
  "event": "spawn_start|spawn_complete|skill_invoke|artifact_write|decision",
  "agent": "agent name",
  "parent": "parent agent (if applicable)",
  "phase": "pipeline phase number",
  "tag": "RAT tag (if applicable)",
  "source": "USER_CONFIRMED|SPEC_DERIVED|AGENT_ASSUMED",
  "detail": "human-readable description",
  "prompt_file": "path to saved prompt (if applicable)",
  "status": "started|success|failed"
}
```

### RAT (Reasoning Audit Tag) Protocol

Agents annotate key decision moments with structured tags:
- `[RAT: DECISION | SOURCE]` — choice with provenance
- `[RAT: THOUGHT]` — reasoning step
- `[RAT: DELEGATE]` — work delegation
- `[RAT: WARNING]` — risk identification
- `[RAT: INSIGHT]` — non-obvious discovery

### Session Management

- Sessions identified by `CLAUDE_CODE_SESSION_ID` (Claude Code exports it to command hooks), else the cached `session-id.txt`, else a timestamp+PID fallback
- Soft retention targets: 10 sessions and 50MB total. SessionStart may prune only
  explicitly ended, unowned, unlocked sessions with no unresolved native spawn.
  SessionEnd records termination and retires the open receipt. An interrupted,
  unknown or resumed session remains protected; limits may be exceeded.
- All audit storage writes and retention share the strict storage lock, and
  trace appends also require the strict trace lock. Existing managed targets
  must be regular single-link files or plain directories, without reparse
  points. If Python, the lock or physical checks are unavailable, defer the
  audit operation rather than bypassing coordination.

### Передача роли в Codex v2

PreToolUse сверяет имя задачи и тело роли из запроса с активным пакетом и применяет
штатные проверки владельца фазы и подготовки контекста. PostToolUse
связывает успешный ответ с записью PreToolUse в той же сессии по
`tool_use_id`, роли, имени задачи и двум отпечаткам запроса. Поля
`requested_role_body_sha256` и `requested_message_sha256` используют
UTF-8 и переводы строк LF. `task_name` содержит фактический канонический
путь из ответа Codex. При наличии `agent_type` действует явная маршрутизация
по этому полю.

`spawn_complete` фиксирует успешный запуск. Приёмка работы дочернего
агента требует отдельно наблюдать полученное им сообщение и его итоговый
результат по тому же каноническому пути. [Формат передачи роли](../runtime/phase-dispatch.md)

## Design Decisions

1. **Always-on**: No opt-in required. Disk managed via session pruning.
2. **POSIX sh**: Consistent with existing hook library (json-util.sh, flock-util.sh).
3. **JSONL format**: Append-only, concurrent-safe with flock, easy to parse.
4. **RAT tags in agent output**: Captured from LLM text output, not hook JSON.
5. **Prompt self-report**: Agents save their task descriptions since hook stdin
   may not include the full prompt field.
На Codex v2 с opaque `collaborationspawn_agent` можно включить ограниченный
режим `RAT_ALLOW_OPAQUE_V2=1`. Он проверяет только session/call/task
correlation и сохраняет hash opaque message. В аудите записывается
`role_identity=UNVERIFIED`, а role-body integrity не объявляется PASS.
По умолчанию режим выключен.
