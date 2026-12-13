#!/usr/bin/env python3
"""Measure HDL and explicit phase document changes across paired tool events."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time

from verify_evidence import atomic_json, digest, source_digest
from rat_file_lock import locked_file


EXTENSIONS = {".sv", ".svh", ".v", ".vh"}
VALIDATION_REPORT = Path("reviews/cross-phase-contract-validation.md")
TOOL_EVENTS = {"PreToolUse", "PostToolUse", "PostToolUseFailure"}
PATCH_PATH = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$")
# formal/ holds properties checked by the formal flow; pnr/ holds generated netlists;
# experiment/ holds fetched or generated run results.
OUTPUT_ROOTS = {"syn", "lint", "reviews", "docs", "formal", "pnr", "experiment"}
IGNORED_DIRS = {".git", ".rat", ".rtl-agent-team", ".claude", ".worktrees",
                ".venv", "node_modules", "obj_dir", "sim_build"}


def is_source(relative):
    return (relative.suffix in EXTENSIONS
            and relative.parts[0] not in OUTPUT_ROOTS
            and not IGNORED_DIRS.intersection(relative.parts)
            and relative.parts[:2] != ("sim", "build")
            and not any(char in str(relative) for char in "\r\n"))


def is_phase_document(relative):
    return (len(relative.parts) > 2 and relative.parts[0] == "docs"
            and relative.parts[1] in {"phase-1-research", "phase-2-architecture", "phase-3-uarch"}
            and not IGNORED_DIRS.intersection(relative.parts)
            and not any(char in str(relative) for char in "\r\n"))


def source_tree(root):
    for folder, dirs, files in os.walk(root):
        directory = Path(folder)
        relative = directory.relative_to(root)
        prune = IGNORED_DIRS | (OUTPUT_ROOTS if directory == root else set())
        if relative.parts == ("sim",):
            prune = prune | {"build"}
        dirs[:] = [name for name in dirs if name not in prune]
        for name in files:
            path = directory / name
            if is_source(path.relative_to(root)):
                yield path


def candidates(root, tool, payload):
    if tool == "Bash":
        return source_tree(root)
    tool_input = payload.get("tool_input", {})
    if tool == "apply_patch":
        # Codex matches the Edit/Write hook aliases but sends its native patch.
        # Only operation headers select candidates; snapshots establish what changed.
        raw_paths = [match[1] for line in tool_input.get("command", "").splitlines()
                     if (match := PATCH_PATH.fullmatch(line.strip()))]
    else:
        raw_paths = [tool_input.get("file_path")]
    base = Path(payload.get("cwd") or root)
    named = [base / raw for raw in raw_paths if raw]
    paths = {path.resolve() for path in named}
    selected = [path for path in paths
                if path.is_relative_to(root)
                and (is_source(path.relative_to(root))
                     or (tool == "apply_patch" and is_phase_document(path.relative_to(root))))]
    # A linked or aliased report is not an explicit canonical report edit.
    report = root / VALIDATION_REPORT
    if any(Path(os.path.abspath(path)) == report and path.resolve() == report for path in named):
        selected.append(report)
    return selected or None


def snapshot(paths, root, identity=False):
    """Raw hash per file; also compute behavioral identity for explicitly named edit targets."""
    values = {}
    for path in paths:
        if not path.is_file() or path.is_symlink():
            continue
        try:
            relative = path.relative_to(root)
            values[str(relative)] = [digest(path), source_digest(path) if identity and is_source(relative) else None]
        except FileNotFoundError:
            # Another tool removed this file while we were reading the tree.
            continue
    return values


def main(root, state):
    payload = json.load(sys.stdin)
    event = payload.get("hook_event_name")
    tool = payload.get("tool_name")
    tool_id = payload.get("tool_use_id", "")
    if event not in TOOL_EVENTS or tool not in {"Bash", "Edit", "Write", "apply_patch"}:
        return 0
    if not isinstance(tool_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", tool_id):
        return 1
    key = hashlib.sha256(json.dumps([payload.get("session_id"), tool_id]).encode()).hexdigest()
    directory = state / "rtl-tool-snapshots"
    if directory.is_symlink():
        return 1
    path = directory / (key + ".json")
    paths = candidates(root, tool, payload)
    if paths is None:
        return 0
    if event == "PreToolUse":
        current = snapshot(paths, root, identity=tool != "Bash")
        # Old snapshots can remain after a tool call is denied or a session is killed.
        for old in directory.glob("*.json"):
            try:
                if time.time() - old.stat().st_mtime > 86400:
                    old.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
        atomic_json(path, current)
        return 0
    if not path.is_file() or path.is_symlink():
        return 1
    before = json.loads(path.read_text())
    after = snapshot(paths, root)
    path.unlink(missing_ok=True)
    # Raw hash -> identity of earlier contents, so a comment-only Bash edit of a file
    # seen before is not a change. An unknown earlier identity counts as a change.
    cache_path = state / "hdl-identity-cache.json"
    try:
        cache = json.loads(cache_path.read_text()) if not cache_path.is_symlink() else {}
    except (OSError, ValueError):
        cache = {}
    cache = cache if isinstance(cache, dict) and len(cache) < 20000 else {}
    learned = {}
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old is None or new is None:
            print(root / name)
            continue
        old_raw, old_identity = (old, None) if isinstance(old, str) else old
        if old_raw == new[0]:
            continue
        if is_phase_document(Path(name)) or Path(name) == VALIDATION_REPORT:
            print(root / name)
            continue
        new_identity = source_digest(root / name)
        old_identity = old_identity or cache.get(old_raw)
        learned[new[0]] = new_identity
        if old_identity:
            learned[old_raw] = old_identity
        if old_identity != new_identity:
            print(root / name)
    if learned:
        atomic_json(cache_path, {**cache, **learned})
    return 0


def plain_stat(path, directory=False):
    """Refuse linked, reparse-point or nonregular validation/state paths."""
    info = path.lstat()
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse or (not stat.S_ISDIR(info.st_mode) if directory else
                   not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError(f"unsafe validation path: {path}")
    return info


def p5a_fresh(root, state):
    """P5A closure must be newer than tracked changes, even after receipt retirement."""
    plain_stat(state.parent, directory=True)
    plain_stat(state, directory=True)
    closed = plain_stat(state / "p5a-state.json").st_mtime_ns
    # An unfinished replacement must not authorize P5B, even after tracking
    # cleanup. Interrupted/failed holders require explicit recovery.
    lock = state / "p5a-rtl-changed.lock"
    try:
        lock.lstat()
    except FileNotFoundError:
        pass
    else:
        return 1
    try:
        edited = plain_stat(state / "p5a-rtl-changed").st_mtime_ns
    except FileNotFoundError:
        pass
    else:
        if edited >= closed:
            return 1
    # Replacement failures leave independent, non-retiring edit receipts.
    # Enumerate explicitly so unreadable state is an error, not an empty glob.
    for recovery in state.iterdir():
        if recovery.name.startswith("p5a-rtl-changed-recovery.") and plain_stat(recovery).st_mtime_ns >= closed:
            return 1
    for track in state.glob("rtl-modified-files*.txt"):
        plain_stat(track)
        for name in track.read_text(encoding="utf-8").splitlines():
            if not name.strip():
                continue
            # Missing/deleted or unsafe tracked files are not proof of freshness.
            if plain_stat(root / name).st_mtime_ns >= closed:
                return 1
    return 0


def mark_cascade(state, phase):
    """Refresh a stale marker under the same kernel lock as its resolver."""
    plain_stat(state.parent, directory=True)
    plain_stat(state, directory=True)
    with locked_file(state / "spec-cascade.lock"):
        marker = state / f"spec-cascade-stale-p{phase}"
        try:
            plain_stat(marker)
            result = "refreshed"
        except FileNotFoundError:
            result = "created"
        marker.touch()
        print(result)
    return 0


def resolve_validation(root, state):
    """Serialize marker clearing against all cooperating marker refreshes."""
    plain_stat(state.parent, directory=True)
    plain_stat(state, directory=True)
    with locked_file(state / "spec-cascade.lock", blocking=False):
        return _resolve_validation(root, state)


def _resolve_validation(root, state):
    """Check report freshness, not the engineering truth of its findings."""
    report = root / VALIDATION_REPORT
    plain_stat(report.parent, directory=True)
    plain_stat(state.parent, directory=True)
    plain_stat(state, directory=True)
    info = plain_stat(report)
    text = report.read_text(encoding="utf-8")
    if (re.search(r"Verdict[^A-Za-z\r\n]*FAIL\b", text)
            or not re.search(r"Verdict[^A-Za-z\r\n]*PASS\b", text)):
        return 0
    markers = []
    for phase in (1, 2, 3):
        marker = state / f"spec-cascade-stale-p{phase}"
        try:
            marker_info = plain_stat(marker)
        except FileNotFoundError:
            continue
        if info.st_mtime_ns <= marker_info.st_mtime_ns:
            return 0
        markers.append((marker, marker_info))
    if not markers:
        return 0
    # Recheck the observed identities and timestamps before any deletion.
    def unchanged(path, observed):
        current = plain_stat(path)
        return (os.path.samestat(current, observed)
                and current.st_mtime_ns == observed.st_mtime_ns
                and current.st_size == observed.st_size)
    if not unchanged(report, info) or not all(unchanged(path, observed) for path, observed in markers):
        return 0
    for marker, _ in markers:
        marker.unlink()
    print("[SPEC CASCADE RESOLVED] cross-phase contract validation PASS — spec-cascade-stale markers cleared.")
    return 0


if __name__ == "__main__":
    try:
        root, state = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
        if sys.argv[3:] == ["--resolve-validation"]:
            sys.exit(resolve_validation(root, state))
        if sys.argv[3:] == ["--p5a-freshness"]:
            sys.exit(p5a_fresh(root, state))
        if len(sys.argv) == 5 and sys.argv[3] == "--mark-cascade" and sys.argv[4] in ("1", "2", "3"):
            sys.exit(mark_cascade(state, int(sys.argv[4])))
        sys.exit(main(root, state))
    except (OSError, ValueError, TypeError, AttributeError):
        sys.exit(1)
