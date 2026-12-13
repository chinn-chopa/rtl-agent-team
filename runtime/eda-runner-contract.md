# EDA execution contract

This supplies the execution contract for v1.0.0.
Runtime instructions describe goals and consume these results; they do not invent
PASS verdicts or repeat a successful review.

## Configuration

`eda_runner.py get --root <project> --key <key>` reads effective settings without
initializing a project. An existing project `rat_config.json` owns its execution
settings. Otherwise the runner reads `env-config.json` under the user's plugin
data directory. A selected `default_site` uses that site's measured tools,
environment and libraries. Query only the settings needed by the task, such as
`preferences.simulator`, `preferences.synthesis` or `technology.db`.
Before initialization, run records (evidence index, tool logs, shims) go to the
plugin data folder under `projects/<folder>-<hash>/`, so a run never creates `.rat/`
and the folder stays an ordinary directory. Generated outputs still use the project.
Remote execution mirrors the whole project root. Without `rat_config.json` that root
must be a Git work tree or be named with `RAT_PROJECT_ROOT`; home and hidden home
folders are refused.

`rat_config.json.execution` selects `backend`: `auto`, `local`, `docker`, `ssh`, or
`lsf`. An absent setting uses `auto`, local execution with the Docker fallback.
`timeout_seconds` bounds wall time (default 1800); `stall_seconds` is optional
output-inactivity detection (default 0, disabled for tools that work silently).
Both limits apply to the process group. A timeout is not a successful run.

`tools.<category>.<key>.path` is an executable override. `env_source` is a trusted
user/site command, evaluated by the explicitly chosen `env_shell` (`bash` or
`csh` or `tcsh`). A failed environment setup fails execution. Runtime consumes these
settings, not only setup-time detection. Credentials stay in SSH or site tooling,
never in prompts or recorded environment dumps.

Remote execution additionally needs `execution.host`, an absolute
`execution.workspace`, and `execution.outputs` (project-relative paths). LSF uses
the same SSH host and accepts an optional `execution.queue`. Missing remote
settings are errors; the runner never silently falls back to a local tool.

## Execution

`run_tool` is the command execution entry point. Wrappers export RAT_PROJECT_ROOT
and delegate their whole invocation to SSH/LSF before local tool discovery.
Transport sends inputs, not outputs. In a Git work tree it sends the Git-visible
files (tracked plus untracked files that no ignore rule covers), the files the
filelists resolve, and `execution.inputs`: project-relative glob patterns for
ignored files the run still needs, such as test vectors or a prebuilt model.
Build outputs stay local. A folder outside Git is mirrored whole, which also
copies its build outputs. The runner prints the file count and size before sending.
It installs the wrapper and runtime helpers in a private remote runtime directory,
runs from the remote workspace, and retrieves only declared outputs. A file an
earlier dispatch sent and this one no longer sends, such as a header deleted
locally, is deleted from the reused remote workspace; build outputs were never sent
and stay. A folder outside Git is mirrored without deletion. When a bundled wrapper's
named filelist cannot be resolved, dispatch stops with the parser's reason; for a
project runner it warns which inputs were not sent and skips that deletion.
When the SSH channel closes, the remote runner stops the tool it started and
records `DISCONNECTED` (exit 129). The runner also cancels its LSF job when the
`bsub -K` waiter does not come back: the time limit, a lost SSH connection, or
SIGHUP, SIGINT, or SIGTERM delivered to the dispatcher (those are exits 129, 130,
and 143, because the waiter is in its own session). A cancel that fails or times
out is logged, and the job's status file is still read.

Each wrapper uses its matching runtime shim and helpers. Bundled wrappers use
bundled helpers; installed project wrappers use the managed project library;
remote wrappers use their private runtime bundle. Mixing a new wrapper with an
older project helper is not an accepted fallback.

Inputs and outputs for remote wrappers must belong to the synchronized project.
Absolute CLI arguments inside the project are mapped to the remote workspace.
External absolute source paths in filelists are rejected with a diagnostic;
project-relative filelists remain portable. A tool installation path is interpreted
on the execution host. SSH uses an explicit sh/bash command even when the login
shell is tcsh; per-tool tcsh setup is applied by the runtime adapter.

Docker mounts the project at the same absolute path and preserves the wrapper's
working directory. It runs as the caller's uid/gid with a writable HOME, mounts
external runtime helpers read-only, and runs nested commands locally in the
container rather than dispatching Docker again.

LSF writes a unique exit-status artifact from the job. Submission success is not
job success. A missing status artifact is INCONCLUSIVE. The runner records the
submission output and cancels its own uniquely named job when that waiter does not come back.

## Results

`execution.results` selects where remote results land. The default `experiment`
keeps them only in `experiment/<id>/`, never over the project's files; a run
without `RAT_EXPERIMENT_ID` gets a generated ID, printed as `Experiment ID: <id>`.
Outputs keep their usual relative paths inside that folder, so read
`experiment/<id>/sim/...` where a local run writes `sim/...`, and reuse one ID for
steps that share outputs. `merge` brings results to their usual project paths and
keeps other local files; `sync` also removes local files in the fetched output
folders that the run no longer produced. Both need a Git work tree, run without an
ID in the shared remote workspace, and never overwrite or delete a sent file. Waveforms and compiled databases stay on the execution
host; logs, reports and evidence come back. Pull a remaining file into the same
folder with `eda_runner.py fetch --root <project> --experiment <id> <path>`.
Read results from `experiment/<id>/`, pass that path to report readers, and fix
sources, testbenches and scripts in the project. For a large regression, collect
the findings first, fix them in one batch, then run again with a new ID.
Experiment folders stay on the execution host until cleanup, so that results can
still be pulled. When the user asks to clean up experiments or worktrees, remove
the remote folders in the same step with
`eda_runner.py clean --root <project> --all --local` (or `--experiment <id>`);
experiments that are still running are kept. A reservation older than the exit
status of its experiment's latest run is removed only when no local dispatcher
still holds that experiment's lock. The lock is held through the result fetch,
so a finished job whose results are still coming back is kept. A crash after the
job wrote its status drops the lock, and that experiment is removed.

For parallel experiments, the coordinating agent assigns each independent
experiment a distinct `RAT_EXPERIMENT_ID` and passes it to its workers. The
coordinator manages the batch on the selected server and reuses the site's
SSH session when available. For example,
`RAT_EXPERIMENT_ID=baseline-42 bash "$PLUGIN_ROOT/scripts/run_sim.sh" --top tb -f sim/files.f`
puts generated outputs under `experiment/baseline-42/`. Keep seeds of the same
regression in one invocation when the wrapper supports it. Bound concurrency
by the site's available licenses. Keep inputs, run recipes and accepted design
decisions in Git. The experiment directory holds reproducible builds, logs,
waveforms and raw results.
Reuse an ID for sequential steps such as compile-only followed by run-only.
Concurrent use of the same ID is rejected. After a lost connection, check
whether the previous job is still running before releasing its remote reservation.
When running a custom Makefile or vendor command directly, the agent must set
its working and output directories inside the experiment. The bundled wrappers
resolve their own output directories.

Each executed command records argv, tool, timestamps, exit status, log path, and
termination reason. Execution success is a process result, not proof of a design.
Functional PASS additionally requires a recognized testbench completion result,
no failure signature, and unchanged source dependencies. Compile-only is COMPILED.
A zero exit without completion evidence is INCONCLUSIVE. Explicit timeout/hang/
stall evidence takes precedence over completion text; other nonzero exits and
failure signatures are FAIL. Preserve the log for the original diagnostics.

Evidence binds source/filelist/include hashes, build artifacts and options, and
the combined and runtime logs. Compiler output cannot supply runtime completion.
Run-only rejects changed inputs, options or build bytes. Recursive `-f`/`-F`,
include/define paths, configured `verification.include_dirs`, and UVM include
roots are resolved in the selected tool environment. This is not a full vendor
preprocessor; unsupported or unresolved filelist syntax fails with a diagnostic.
RUNNING evidence identifies the host/process and its start identity; a live local
run does not expire solely because it has exceeded an arbitrary freshness window.

Regression results are published atomically. Missing seed results and failed
coverage merges prevent PASS. Make-based source snapshots use the expanded
simulation inputs; merely completing transport does not establish verification.

Commercial goal-based tools also require goal-summary evidence. A completed Tcl
script alone does not prove that its goals passed. Unknown report formats are
INCONCLUSIVE and need a site-specific parser/pattern, not an LLM's reassurance.

License waiting is bounded by the same wall-time limit. Use a site's configured
license wait argument list; do not guess vendor flags or retry indefinitely.

## Project runners

A project's own runner (a regression script, a Makefile target, or a script that reaches
a remote simulator through rsync and SSH, LSF or a site bridge) records the same evidence
through `eda_runner.py verify-run --root <project> -f <filelist> [--source <file>]
[--log <summary file>] [--remote-host <host> --remote-root <dir>] -- <runner>`.
The runner itself is unchanged. `verify-run` hashes the inputs that `-f`/`--source`
resolve (relative paths resolve against the project root, filelist entries against the
filelist and then the root, as for every evidence record), plus the project runner file.
Run an executable from the project, invoke a project script through an interpreter
(for example, `python3 -u sim/regress.py --suite smoke`), or select a project Makefile
target (for example, `make -C sim/block -f regression.mk sim`). Changing the selected
script or Makefile invalidates the result. For inline code, other launchers or complex
Make options, put the command in a project runner script. It runs the command from the project
root with the configured time limits and judges the console output. With `--log`, it
judges that summary file instead: the run must write it (its ctime changes), its mtime
must not be older than the start by more than 120 seconds (a stale copy fetched with
`rsync -a` or `cp -p` keeps its old time), and the evidence keeps a copy. Failure
signatures in either log win. Only `RAT_SIM_PASS` at the start of a line or
`TESTS=<n> PASS=<n> FAIL=0` count as completion; a bare `PASS` line or a zero exit is
INCONCLUSIVE. Commands that only print (`echo`, `printf`, `true`, ...) are refused.

When the runner executes elsewhere, `--remote-host`/`--remote-root` hash the same
project-relative inputs on that host after a successful run (`sha256sum`, else
`shasum -a 256`; no remote Python; the script goes over `ssh -o BatchMode=yes … sh -s`).
Filelists must then name project-relative paths without environment variables, as for
`dispatch`. UVM library headers under `$UVM_HOME/src` stay bound locally only, because
each host has its own installation. A missing or different file, or a failed SSH step,
makes the result INCONCLUSIVE and names the files. The transport stays the runner's;
`verify-run` neither sends files nor deletes any. The record carries `origin:
verify-run`, the command, the host and directory, the manifest hash and the local Git
commit as metadata. A commit hash names a revision; it does not prove what the remote
copy held. Direct SSH supports `ssh <host> '<absolute-project-runner> [literal arguments]'`
with the matching `--remote-host` and `--remote-root`. Place the same script at the
corresponding project-relative path on both machines. Its digest is checked along
with the remote RTL. A local project runner can use its normal SSH or LSF commands.

`verification.stop_gate` selects how Rule 5 reacts to pending files: `block` (default),
`notify` (a notice, no block) or `off`. Changing it is the user's decision, like a waiver. A project `rat_config.json` owns it; without one,
the machine `env-config.json` applies. A hand-written `rat_config.json` replaces the
machine configuration as a whole, so create it with rat-init-project.

## Validation boundary

Unit tests exercise process exit propagation, timeouts, log verdicts, source
freshness, tool/environment overrides, path mapping, and remote job status using
controlled fixtures. Real Verilator checks cover functional PASS, mismatches,
empty tests and cycle timeout. Real remote/commercial qualification is scoped to
the user's site and does not establish all tool, foundry or signoff capabilities.
Keep real hostnames, connection settings and raw qualification reports outside the
plugin repository; public examples and fixtures use synthetic site data only.

### Native Windows regular-file portability boundary

The evidence index writers (local completion and remote evidence import) and
the PPA state writers share the persistent regular-file kernel lock helper.
POSIX retains flock on the same lock paths; Windows uses a byte-range lock.
A lock file is never replaced or deleted while participants may own it.
Install/update the required helper before its dependent project templates;
a different, unrecognized project copy must be reviewed, not silently used.

Regular-file portability does not imply support for experiment ownership
or shell wrappers. Local evidence commands may record a completed externally
executed run, but synthetic tests are not native EDA or hook acceptance.

### Windows pending-run identity

A pending-run record may cover its unchanged sources only while its
recorded process identity matches a live process on the same host. On
Windows the identity is a positive PID plus its creation FILETIME from
`GetProcessTimes`; a process handle is opened with query-limited and
synchronize access only. A zero-timeout `WaitForSingleObject` must report
that the process has not exited. Access failures, invalid PIDs and old
empty or PID-only identities cannot cover a pending run. The handle is
closed on every acquired-handle path. Never use `os.kill(pid, 0)` as a
Windows liveness check.

This is a point-in-time liveness observation, not process ownership or
verification success. Pending runs do not clear tracked RTL or publish
PASS.

### Native Windows local executable execution

The native Windows local/auto backend accepts literal executable arguments
(`eda_runner.py run --root <project> -- <program.exe> ...`). It consumes
configured executable and license-wait arguments and the inherited environment.
Only a resolved .exe is launched, with the explicit application name, Unicode
environment and Windows argv quoting. Input is noninteractive (NUL).
Shell command strings, .cmd/.bat, shell environment setup, context shims,
experiment dispatch/cleanup, Docker and SSH/LSF remain unsupported on
native Windows. There is no Docker fallback on Windows.

A private noninheritable Job Object with KILL_ON_JOB_CLOSE is assigned at
CreateProcessW via PROC_THREAD_ATTRIBUTE_JOB_LIST (Windows 10 or later).
The child inherits only its NUL input and merged output pipe, never the job
handle. A failed job assignment or incompatible host job policy fails
before target execution; there is no uncontained retry. Normal CreateProcess
descendants remain in the job; externally brokered services or remote
scheduler jobs are outside this contract.

One reader drains available output bytes without waiting for a newline.
The complete log is authoritative. A bounded, best-effort stdout mirror
does not block the monitor if the external consumer stops reading. The
receipt's `console_complete` is false if stdout could not be fully delivered;
the short-lived CLI may discard the remaining mirror on exit, never the log.
As with the POSIX runner, a blocked or failing log filesystem is outside
hard real-time guarantees. A new execution invalidates a prior receipt before
opening its log, so a failed launch cannot reuse old success evidence.
The wall timeout remains active during output and after the root exits;
an optional stall timeout measures lack of output. The runner waits for
the job to have no active processes before returning the root exit code.
On timeout/stall/interruption, terminate the job, confirm its active count
reaches zero within a bounded cleanup window, and preserve the log and
result receipt (124/TIMEOUT, 125/STALL, 130/INTERRUPTED). An unconfirmed
cleanup is an execution error, not success. Abrupt runner termination
closes its last job handle and the kernel terminates remaining members.
An ordinary tool exit is transport evidence, not a functional PASS.

### Native Windows project-runner verification

The local/auto backend supports `verify-run` with a project-owned native
executable or an identifiable Python `.py` project script. Use the actual
Python executable (for example `C:/Python/python.exe -u sim/regress.py`),
not an inline command, Python launcher, module invocation, Make or a shell.
The same native resolver used by process creation resolves the executable
before the snapshot. The receipt records the requested and actual argv,
and hashes the resolved executable (including an external Python interpreter),
the project runner, declared sources, filelists and resolved include files.
The executable must be present in the bound source set when checking a PASS.
Recheck the resolved input set at completion as well as the existing content
hashes. This remains a trusted project-runner contract, not a sandbox or
a complete trace of interpreter modules, DLLs and files opened by the runner.

Use forward slashes inside Windows filelists, quoting paths with spaces.
Backslash-bearing filelist syntax and drive-relative/root-relative ambiguous
paths are rejected rather than parsed with POSIX escaping. Direct CLI source
and runner paths may use ordinary absolute or relative Windows paths.

For `--log`, provide a new, nonexistent summary path inside the project for
each run; existing summaries are refused before launch and never deleted.
Windows creation time is not POSIX change time. The resulting summary must
be a new regular unlinked file at that path, with mtime no more than two
seconds before the run began (local filesystem timestamp resolution).
Keep a private copy for verification. The full console log is authoritative
for failure signatures even if stdout mirroring was incomplete. A launch
error finalizes the recorded run as unsuccessful; a timeout, stall, changed
or unresolved input, missing/stale summary, or absent completion marker
does not grant PASS. The same completion/verdict and failed-case rerun
rules apply as on POSIX. This is native runner/evidence contract coverage;
real EDA, native shell wrappers and hook acceptance are separate.

### Native Windows run_sim.sh — Icarus compile/run

The existing wrapper detects Git Bash/MSYS on Windows, uses its selected
native Python, converts declared paths explicitly and disables automatic MSYS
argv rewriting for the handoff. The existing EDA runner owns the native
processes and evidence lifecycle; it launches literal Icarus and vvp argv
through the Job Object adapter, not shell command strings. The original
POSIX wrapper route is unchanged.

This first native wrapper slice supports local/auto Icarus compile/run and
compile-only, direct sources, nested filelists with supported include/define
directives, explicit top, defines/parameters, seed/timeout plusargs and trace.
The resolved input set, executable hashes and actual compile/run argv are
recorded. Both phase logs are authoritative files, not potentially truncated
console mirrors. Each invocation allocates a unique run directory under the
requested in-project output directory; previous artifacts and logs are not
reused or overwritten. The native Python runner PID is used for pending
evidence. The standard evidence classifier, tracked-source and failed-case
rerun rules are retained.

Run-only, free-form tool/simulation flag strings, DPI/C++ harnesses, other
simulators, filelist library directives, shell setup and remote backends are
explicitly outside this slice. Native Icarus accepts RAT_EXPERIMENT_ID:
project-relative output paths map beneath experiment/<id>/ (explicit paths
already beneath that experiment are preserved). A native Python owner holds
the existing portable kernel lock from namespace preparation through evidence
publication. Persistent lock files live in experiment/.rat-locks, keyed by
case-folded ID; do not remove or replace them. Linked/reparse and reserved
directory components are rejected. Each invocation still uses fresh run
directories. Managed native output paths (including raw run logs, verify-run
summaries, Icarus/slang/cocotb output directories) cannot enter experiment/
without ownership, including through an existing directory junction. This
guards the runner's declared writes, not arbitrary trusted tool or project
code or concurrent external filesystem changes.

Native ownership persists an atomic state receipt next to the lock, recording
the owner PID, process identity, host and directory generation (volume, file
index, creation time). Receipts require a matching plain directory at every
transition; missing, malformed, old-schema and foreign-host receipts do not
authorize existing namespaces. Before starting any tool it records
"executing"; only a normal return from the Job Object runner (confirmed empty
process tree) restores "active". After the adapter finishes its evidence or
report lifecycle normally, it publishes "drained". Nonzero tool exit with
confirmed process-tree termination is safe for cleanup; interrupted ownership
or uncertain termination is not. Releasing the lock or observing a dead PID
alone does not establish a drain receipt.

For a local Windows workspace, clean --local --experiment <id> or
clean --local --all takes the same persistent per-ID lock and deletes only a
plain directory with a valid drained receipt. Busy, unknown and uncertain
namespaces are preserved, reported and return status 3 (other drained IDs
can still be cleaned). The lock file survives cleanup without replacement. Only after successful
deletion is the receipt atomically changed to "removed", with no directory
generation. A drained ID can be reused only with its original directory; a
removed ID must create its directory exclusively under the lock. A stale
drain receipt never authorizes a replacement namespace.
Existing namespaces without a native receipt and aborted owners cannot be
reused automatically. On native Windows with a local/auto backend,
`recover --root <project> --experiment <id>` explicitly recovers a stranded
"active" receipt: after acquiring the same persistent lock, it validates the
receipt and directory generation and changes only the receipt to "drained".
An active receipt positively excludes an outstanding native tool invocation
under the ownership protocol. An already drained receipt is an idempotent
success. Recovery does not delete results, resume the interrupted campaign,
or publish verification evidence. Unknown, replaced, removed or "executing"
namespaces are not recovered by this command. Choose a fresh ID if the
process-tree drain cannot be established; there is no force-delete or
age-based override. POSIX local cleanup preserves
.rat-locks and its associated native IDs; simultaneous mixed-host writers
are not supported.

Native replay is represented by the actual recorded argv/cwd and inputs,
not generated POSIX replay scripts.
No change is made to POSIX replay or run-only behavior. The separate Windows
CI job installs the native Icarus package from MSYS2 UCRT64 and executes
synthetic HDL positive, mutation, compile-only, invalid-HDL and installed
template tests. The package version is logged; it is not a new ADT dependency.

### Native Windows run_lint.sh — slang

The original Git Bash/MSYS lint wrapper supports local/auto native slang
(`--tool slang` or the explicit project lint preference). It uses the same
native Job Object runner and filelist/input resolver as simulation. Windows
paths are converted once at the wrapper boundary; executable arguments remain
literal. The existing RTL strict (`-Weverything`) versus testbench relaxed
(`--allow-dup-initial-drivers`) policy, includes, defines, optional top and tool
exit status are preserved. No new warning-as-error policy is implied.

Full tool output is saved in a unique `slang_lint_*.log` within the requested
in-project output directory, accompanied by the existing execution receipt
with actual argv and termination. The summary is read from the complete log,
not the best-effort console mirror. Native lint never creates functional
verification evidence or clears tracked RTL. POSIX lint behavior is unchanged.
Other linters, waiver/script options, filelist library directives, shell setup,
remote backends are explicitly unsupported in this slice. Slang accepts
RAT_EXPERIMENT_ID using the same persistent per-ID lock and output mapping
as native Icarus; it holds ownership through receipt publication and summary
generation, without publishing functional verification evidence.
The Windows Icarus CI job additionally downloads the official slang v12.2
Windows x86-64 archive, verifies its pinned SHA-256 before extraction and
execution, and runs real semantic lint positive/negative, strict/TB,
unsupported-route and installed-template tests. It does not install slang on
the user's PC or change ADT's tool requirements.

### Native Windows run_regression.sh — cocotb 2.1 / Icarus

Native cocotb campaigns accept RAT_EXPERIMENT_ID through the same persistent
per-ID lock and output mapping as native Icarus and Slang. Ownership spans the
whole campaign, including compile, all seeds, reports, and functional
verification evidence publication. Failed-case identity and exact rerun
requirements do not change; the original and installed runner paths remain
separately bound.

Native Windows requires an explicit input contract, not an implicit conversion
of the project's Makefile. For example, from Git Bash in a RAT project:

```bash
bash sim/scripts/run_regression.sh --sim icarus --native-filelist rtl/files.f \
  --top dut --test-module test_dut --tb-dir sim --no-coverage --parallel 1 --seeds "1 42"
```

This opt-in slice uses the selected native RAT Python with cocotb 2.1.0.
The existing Makefile route and all POSIX behavior remain unchanged; native
Makefile execution, coverage, parallel campaigns, remote execution and
additional simulator/options are not supported. Explicit source filelists
follow the same forward-slash and include contract as native Icarus.
Test modules are distinct simple module names under the project testbench
directory. Other runtime dependencies/imports beyond the bound testbench
files and selected simulator/Python/cocotb binaries are not a full dependency
trace. The project testbench is trusted code.

The native adapter compiles a fresh artifact and runs each seed using the
actual resolved vvp, the public cocotb 2.1 config interface for the VPI library
and GPI/Python entry points, and the existing Job Object executor. Each seed
has a fresh working directory, log and XML result; no prior result is reused.
Implicit test selectors are refused. The existing failure threshold is
applied sequentially. Every requested seed must execute successfully;
a successful process exit or a console PASS alone is insufficient. Require
a nonempty xUnit report with no failures/errors/skips and actual cocotb
testcases matching the requested module, bound module file and random seed.
The existing console classifier remains an additional gate. The evidence
record retains per-seed XML hashes and revalidates them before clearing
tracked RTL; matching failed-seed reruns use the existing case semantics.
The CI job installs pinned cocotb 2.1.0 only on the test runner and exercises
real native Icarus cosimulation, negative RTL and seed cases, XML deletion,
and the managed installed wrapper. No ADT runtime or installation policy
changes.

### Native Windows CI qualification

CI tests the exact source SHA (PR head or push/dispatch SHA), not an implicit
PR merge ref. Mergeability and integrated-candidate CI remain separate gates.
CPython 3.14 is shared by the Windows contracts and three independent native
EDA matrix jobs (Icarus, Slang and cocotb 2.1.0), with fail-fast disabled.
Linux retains the 3.9/3.12/3.14 matrix without fail-fast, and macOS and the
existing POSIX runtime and template checks remain. Each native EDA job must
execute all selected tests; a skipped test, empty report, or nonzero pytest
exit is a failure. Artifacts retain the checkout SHA, runtime/tool versions,
JUnit and selected synthetic fixture logs/receipts when available, with
run/attempt/source-specific names. Icarus is still installed from the rolling
MSYS2 repository; recording its version is not an immutable toolchain pin.

The ci-gate job requires success from all mandatory job groups. Runtime-contracts
may skip on an ordinary branch push; macOS may skip only on a feature-branch
push (not the repository default branch or adt/stable). PR, tag and manual
runs require both. This avoids duplicate macOS allocations for feature
pushes with an open PR, without accepting a macOS failure, cancellation
or unexpected skip on a required event. This is a workflow gate, not a
change to repository branch-protection settings. A cancelled workflow is
not qualification. Native EDA tests execute synthetic projects, not a live
Codex session.
