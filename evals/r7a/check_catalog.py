"""Read-only catalog oracle; use from a trusted checkout, not installed cache."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys


CATALOG = re.compile(r"(?:agents/[^/]+\.md|skills/[^/]+/SKILL\.md)\Z", re.IGNORECASE)
SHA = re.compile(r"[0-9a-f]{40}\Z")


def verify(expected, actual):
    return {
        "missing": sorted(expected.keys() - actual.keys()),
        "extra": sorted(actual.keys() - expected.keys()),
        "changed": sorted(p for p in expected.keys() & actual.keys() if expected[p] != actual[p]),
    }


def git_tree(root, commit):
    git = ["git", "--no-replace-objects", "-C", str(root)]
    if subprocess.check_output([*git, "cat-file", "-t", commit]).strip() != b"commit":
        raise ValueError("exact commit object required")
    raw = subprocess.check_output(
        [*git, "ls-tree", "--full-tree", "-r", "-z", commit, "--", "agents", "skills"]
    )
    actual = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, name = record.split(b"\t", 1)
        path = name.decode("utf-8")
        if CATALOG.fullmatch(path):
            mode, kind, oid = meta.decode("ascii").split()
            actual[path] = {"mode": mode, "type": kind, "sha": oid}
    return actual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("commit")
    parser.add_argument("--oracle", type=Path, default=Path(__file__).with_name("catalog-oracle.json"))
    parser.add_argument("--approved", type=Path, help="Independent exact-candidate overrides (not generated from candidate)")
    args = parser.parse_args()
    if not SHA.fullmatch(args.commit):
        parser.error("commit must be a full lowercase Git SHA-1")
    oracle = json.loads(args.oracle.read_text(encoding="utf-8"))
    entries = oracle["entries"]
    expected = {entry["path"]: entry["baseline"] for entry in entries}
    if len(expected) != len(entries) or sum(p.startswith("agents/") for p in expected) != 91 or sum(p.startswith("skills/") for p in expected) != 56:
        parser.error("invalid oracle inventory")
    if args.approved:
        approval = json.loads(args.approved.read_text(encoding="utf-8"))
        if approval["candidate"] != args.commit:
            parser.error("approval is not for this exact candidate")
        seen = set()
        for entry in approval["changes"]:
            path, blob = entry["path"], entry["expected"]
            if path not in expected or path in seen or not entry["review"].strip() or blob["type"] != "blob" or blob["mode"] != expected[path]["mode"] or not SHA.fullmatch(blob["sha"]):
                parser.error("invalid reviewed catalog override")
            seen.add(path)
            expected[path] = blob
    result = verify(expected, git_tree(args.root, args.commit))
    print(json.dumps({"commit": args.commit, **result}, indent=2))
    return int(any(result.values()))


if __name__ == "__main__":
    sys.exit(main())
