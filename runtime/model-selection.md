# Native subagent dispatch

Claude Code is the reference host for RAT roles, phase handoffs and verification
requirements. On Claude Code, Codex, Antigravity CLI and Grok, use the corresponding
host ID (`claude`, `codex`, `agy`, `grok`) to resolve a named delegate's model:

```sh
python3 "$plugin_root/scripts/resolve_agent_model.py" --host "$host" --agent "$agent"
```

An explicit native model takes precedence via `--model`. A bare Codex family
name resolves to a full catalog ID. Otherwise select the tier from the actual
task. Use `--tier complex|design|straightforward|trivial` in place of
`--agent` when the task differs from the role default, in either direction.
For example, an architect extracting a known report field uses the trivial
tier. Reuse results for the same host and tier in the session.

| Work | Tier | Claude | Codex family | agy preference | Grok preference |
| --- | --- | --- | --- | --- | --- |
| Architecture, orchestration, difficult judgments | complex | fable | astra | Gemini Orchestrator or planning model | native default |
| Design, implementation, verification | design | opus | sol | Gemini planning model | native default |
| Straightforward tool execution and reporting | straightforward | sonnet | terra | Hydrogen or Flash | fast |
| Mechanical extraction or formatting | trivial | haiku | luna | Flash or Hydrogen | fast |

Supply the result to the host's native delegation tool if it accepts a model.
A successful empty result or missing override capability inherits the session
model. A failed catalog command or invalid Codex catalog exits nonzero with a
diagnostic; report the lookup failure rather than treating it as successful
inheritance. If a user-selected model is rejected, report that choice to the user. For an
automatically selected unavailable Claude Fable role, fall back to Opus once.
If an automatic catalog selection is rejected, inherit the native session.
Leave reasoning effort under host control.

On a different host, including Gemini CLI, use its active session model. Skip
the resolver and use the role-body fallback below. Pass the absolute plugin and
project paths to the worker so it can find bundled resources from the RTL project.

On hosts without a registered RAT role, read `agents/<agent>.md` from the
plugin (`runtime/roles/<agent>.md` in the portable skills export) and pass
its instructions to a native worker with the resolved model.
Use the role's YAML `model` as its Claude default. If a registered role would
pin that alias on another host, give the role body to a generic native worker.
If the host has no worker facility, execute that role in the current session.
For a delegation-only action skill, switch to the named role's instructions
for the task and return its normal artifact and evidence handoff.
For a direct skill invocation, load `skills/<skill>/SKILL.md` from the plugin
and resolve relative references there.

## Explicit phase entry on Codex

For a direct top-level invocation of `rtl-p4-rapid-impl` or
`rtl-p5b-silicon-validation` from the installed RAT plugin on Codex, enter
the phase before delegating or changing project files. Use the actual absolute
plugin installation path and run from the initialized RAT project root:

```sh
sh "$plugin_root/hooks/rtl-skill-expansion.sh" --native-entry "rtl-agent-team:$action_skill"
```

Set `action_skill` to the exact short name of the action being executed.
On Windows use the existing Git Bash runtime. Keep the host-provided
`CODEX_THREAD_ID` unchanged; do not synthesize a thread ID, hook event or
permission grant. Use the actual command exit status: on nonzero, report the
reason and stop phase dispatch (including delegation). A successful new entry
initializes existing phase/completion state; it is not an EDA verdict.
A failed bootstrap write or invalid required target/template refuses entry before
completion activation. Inspect partially initialized state and repair the reported
failure before retrying; no incomplete bootstrap is a successful entry. P5B
checks nanosecond freshness against tracked RTL and the persistent P5A edit
watermark, which functional-verification receipt retirement does not clear.
Watermark refresh uses atomic replacement under a short strict lock. If
replacement or lock admission fails, a unique persistent recovery receipt
records the edit outside the ordinary verification tracking namespace. P5B
checks both the watermark and recovery receipts; only a genuinely newer P5A
closure supersedes their timestamps. If neither write can be completed, the
edit hook exits with an explicit recovery error, retaining any lock it
acquired. P5B refuses an unfinished watermark lock even after tracking
retirement. Do not remove that lock merely because it is old: quiesce writers,
repair the state storage, reconcile the edited RTL and establish fresh
functional closure before resuming. If storage cannot retain any evidence,
the hook cannot certify the state; stop downstream work for operator recovery.
If the response says RESUMED, continue the existing owner's pending work;
do not dispatch another orchestrator or restart the phase. A foreign or
unverified owner is refused. An interrupted entry lock must be checked
before recovery, never removed merely because it is old.
Run this once for the top-level invocation, not for individual workers or
nested action handoffs. Do not retry entry to make an incomplete gate pass.
On Claude Code retain its normal Skill/slash-command hooks; do not run the
explicit entry command in addition. Other hosts retain their current route.
### Ownership and interrupted entry

The active completion state belongs to the explicit thread that entered it.
A different session must wait for the owner to finish. Only the owner's
completion Stop can release its completed state; a foreign Stop cannot
release or adopt it. Ordinary workers may keep independent audit traces but
must not replace the top-level phase manifest. A mapped orchestrator spawn
must match the active owner and skill, and obtain its native start receipt
before refreshing the manifest.

All audit trace appends use the strict trace lock and an outer storage lock
shared by session initialization, prompt capture and retention. A busy trace
refuses the append rather than claiming success or appending without a lock;
legacy audit records may therefore be missing under contention. SessionStart
protects the open session; a real SessionEnd records termination. Retention
defers if activity is unknown, the session is owned or locked, or native
spawn correlation is unresolved. Retry through the normal supported lifecycle
only after resolving the cause.

If a hook was interrupted, first stop the affected sessions and workers and
verify the lock holder and all possible writers have ceased. Preserve the
state and audit receipts. Do not remove locks based only on age or PID, mark
criteria complete, or edit the owner ID to transfer work. If the owner
cannot resume and safe recovery cannot be established, report BLOCKED for
explicit operator recovery. There is no automatic ownership transfer.

Nested action handoffs and other concurrent host routes require separate
qualification before this top-level pilot route is extended.

When delegating EDA work on hosts without session hooks, give workers the
project root and a distinct `RAT_EXPERIMENT_ID` per parallel experiment. The
bundled runner reads effective settings before project initialization. Run
the project's functional regression after behavioral RTL changes and carry
the measured verdict into the phase handoff. A failed run keeps the affected
case open until a matching rerun passes or the user grants a waiver.
See [EDA execution](eda-runner-contract.md).
