#!/usr/bin/env python3
"""Physical target checks and conservative audit retention under the storage lock."""

import json
from itertools import chain
from pathlib import Path
import os
import shutil
import stat
import sys


def physical(path, directory=False, missing=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return None
        raise
    reparse = getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse or (not stat.S_ISDIR(info.st_mode) if directory else
                   not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError(f"unsafe audit path: {path}")
    return info


def terminal_trace(trace):
    physical(trace)
    rows = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    if not rows or rows[-1].get("event") != "session_end":
        return False
    pending = {}
    seen = set()
    for row in rows:
        if "tool_use_id" not in row and "spawn_api" not in row:
            continue
        call = row["tool_use_id"]
        identity = (row["agent"], row["spawn_api"], row.get("requested_task_name", ""))
        if not isinstance(call, str) or not call or row["spawn_api"] not in ("v1", "v2"):
            return False
        if row.get("event") == "spawn_start" and row.get("status") == "started" and call not in seen:
            pending[call] = identity
            seen.add(call)
        elif row.get("event") == "spawn_complete" and row.get("status") == "success" and pending.get(call) == identity:
            del pending[call]
        else:
            return False
    return not pending


def tree_size(path):
    """Return approximate bytes and whether the tree is safe to remove."""
    physical(path, directory=True)
    size, safe = 0, True
    for child in path.iterdir():
        try:
            info = child.lstat()
            if stat.S_ISDIR(info.st_mode):
                if child.name.endswith(".lock"):
                    safe = False
                    continue
                count, clean = tree_size(child)
                size += count
                safe = safe and clean
            else:
                size += physical(child).st_size
        except (OSError, ValueError):
            safe = False
    return size, safe


def prune(audit, current, max_sessions, max_bytes):
    """Caller holds the outer storage lock shared by every cooperating writer."""
    physical(audit.parent, directory=True)
    physical(audit, directory=True)
    physical(audit.parent / "state", directory=True, missing=True)
    protected = {current}
    active = audit.parent / "state/skill-active.json"
    if physical(active, missing=True) is not None:
        state = json.loads(active.read_text(encoding="utf-8"))
        owner = state.get("owner_session_id")
        if not isinstance(owner, str) or not owner:
            return 0  # an active loop without a known owner cannot authorize pruning
        protected.add(owner)
    pointer = audit / "session-id.txt"
    if physical(pointer, missing=True) is not None:
        protected.add(pointer.read_text(encoding="utf-8").strip())
    sessions = []
    for directory in audit.iterdir():
        if directory.name.startswith("."):
            continue
        try:
            info = physical(directory, directory=True)
            size, safe = tree_size(directory)
            sessions.append((info.st_mtime_ns, directory, size, safe))
        except (OSError, ValueError):
            continue
    count = len(sessions)
    total = sum(row[2] for row in sessions)
    for _, directory, size, safe in sorted(sessions):
        if count <= max_sessions and total <= max_bytes:
            break
        if not safe or directory.name in protected:
            continue
        trace = directory / "trace.jsonl"
        lock = directory / "trace.jsonl.lock"
        try:
            if (directory / "session-open").exists() or (directory / "session-open").is_symlink():
                continue
            if not terminal_trace(trace):
                continue
            # The same strict mkdir lock used by audit_trace_append. Never
            # reclaim a holder; the outer lock prevents cooperating recreation.
            lock.mkdir()
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
        try:
            (lock / "pid").write_text(str(os.getpid()), encoding="ascii")
            if terminal_trace(trace) and not (directory / "session-open").exists():
                shutil.rmtree(directory)
                count -= 1
                total -= size
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        finally:
            if lock.is_dir():
                (lock / "pid").unlink(missing_ok=True)
                lock.rmdir()
    return 0


def main(args):
    if args[0] == "check":
        if len(args) % 2 != 1:
            return 1
        for kind, name in zip(args[1::2], args[2::2]):
            if kind not in ("d", "f", "t"):
                return 1
            path = Path(name)
            physical(path, directory=kind == "d", missing=kind != "t")
            if kind == "t":
                with path.open(encoding="utf-8") as rows:
                    first = rows.readline()
                    if not first or not all(
                        line.endswith("\n") and isinstance(json.loads(line), dict)
                        for line in chain((first,), rows)
                    ):
                        return 1
        return 0
    if args[0] == "prune":
        return prune(Path(args[1]), args[2], int(args[3]), int(args[4]) * 1024 * 1024)
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        print(f"[RAT audit] {exc}", file=sys.stderr)
        sys.exit(1)
