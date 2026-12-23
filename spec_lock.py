"""DVC spec lock — hash the build spec at Define, declare mid-run changes.

Usage (run with the workdir as cwd):
    python spec_lock.py lock [--spec REL]            hash spec, write .pipeline/spec.lock
    python spec_lock.py check [--spec REL]           exit 0 clean / 1 drift / 2 lock broken
    python spec_lock.py declare --by NAME --why TXT re-hash spec, append declaration

Declared drift is visibility: `declare` re-hashes with who/when/why and
gate G7 passes it,
unless it was declared while Build was running. Undeclared drift fails the run at Verify
(gate G7 spec-stable in scripts/dvc_gates.py) — a build that rewrites
the spec is caught there, never waved through. This module only
records; the run enforces.
There is no pre_tool_call hook — the old blocking hook was removed
on purpose (autonomous runs must never wait on a human). Reads were
never gated and still aren't.
"""

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

LOCK_NAME = "spec.lock"
DEFAULT_SPEC = ".pipeline/to-spec.md"


def _short_hash(full_hash):
    return (full_hash or "?")[:12]


def sha256_file(path):
    """Hex digest of a file; raises OSError when missing/unreadable."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def lock_path_for(workdir):
    return Path(workdir) / ".pipeline" / LOCK_NAME


def read_lock(path):
    """Parse the lock; raises (ValueError/OSError) when broken — caller reports it."""
    lock_text = Path(path).read_text(encoding="utf-8")
    data = json.loads(lock_text)
    if not isinstance(data, dict) or not data.get("sha256") or not data.get("spec"):
        raise ValueError(f"lock {path} is not a valid spec lock")
    return data


def _resolve_spec(workdir, spec_rel):
    """Resolve spec_rel and verify containment inside workdir."""
    root = Path(workdir).resolve()
    path = Path(spec_rel)
    resolved = (path if path.is_absolute() else root / path).resolve()
    if resolved == root or root not in resolved.parents:
        raise ValueError(f"spec path escapes workdir: {spec_rel}")
    return resolved


def cmd_lock(workdir, spec_rel):
    """Hash the spec and write a fresh lock with no declarations.

    Returns 0, or 2 when the spec path escapes the workdir or cannot be read.
    """
    try:
        spec_path = _resolve_spec(workdir, spec_rel)
    except ValueError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    try:
        digest = sha256_file(spec_path)
    except OSError as exc:
        print(f"BLOCKED: spec unreadable ({exc})", file=sys.stderr)
        return 2
    lock = {
        "spec": spec_rel,
        "sha256": digest,
        "locked_at": int(time.time()),
        "declarations": [],
    }
    lock_path = lock_path_for(workdir)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    print(f"locked {spec_rel} sha256:{_short_hash(digest)}")
    return 0


def cmd_check(workdir, spec_rel):
    """Compare the spec with its lock.

    Returns 0 when unchanged, 1 on drift, 2 when the lock or spec cannot be read.
    """
    try:
        lock = read_lock(lock_path_for(workdir))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"BLOCKED: lock missing or unreadable ({exc})", file=sys.stderr)
        return 2
    try:
        spec_path = _resolve_spec(workdir, spec_rel)
        current = sha256_file(spec_path)
    except (OSError, ValueError) as exc:
        print(f"BLOCKED: spec unreadable ({exc})", file=sys.stderr)
        return 2
    if current != lock.get("sha256"):
        print(
            f"DRIFT: spec changed since lock "
            f"(lock {_short_hash(lock.get('sha256'))} != current {_short_hash(current)}); "
            "run `declare --by NAME --why REASON` to record it",
            file=sys.stderr,
        )
        return 1
    print(f"clean sha256:{_short_hash(current)}")
    return 0


def cmd_declare(workdir, spec_rel, by, reason):
    """Re-hash the spec and append who changed it and why.

    Returns 0, or 2 when the lock or spec cannot be read.
    """
    try:
        lock = read_lock(lock_path_for(workdir))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"BLOCKED: lock missing or unreadable ({exc})", file=sys.stderr)
        return 2
    try:
        spec_path = _resolve_spec(workdir, spec_rel)
        current = sha256_file(spec_path)
    except (OSError, ValueError) as exc:
        print(f"BLOCKED: spec unreadable ({exc})", file=sys.stderr)
        return 2
    lock["declarations"].append(
        {"at": int(time.time()), "by": by, "why": reason,
         "old": lock.get("sha256"), "new": current}
    )
    lock["sha256"] = current
    lock_path_for(workdir).write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    print(f"declared by {by}: {reason} (now {_short_hash(current)})")
    return 0


def main(argv=None):
    """Command line: lock, check or declare. Returns that command's exit code."""
    parser = argparse.ArgumentParser(description="DVC spec lock")
    parser.add_argument("--workdir", default=".", help="build workdir (default: cwd)")
    subcommands = parser.add_subparsers(dest="cmd", required=True)
    lock_parser = subcommands.add_parser("lock", help="hash the spec and write the lock")
    lock_parser.add_argument("--spec", default=DEFAULT_SPEC)
    check_parser = subcommands.add_parser("check", help="re-hash and compare")
    check_parser.add_argument("--spec", default=DEFAULT_SPEC)
    declare_parser = subcommands.add_parser("declare", help="record a spec change, update hash")
    declare_parser.add_argument("--spec", default=DEFAULT_SPEC)
    declare_parser.add_argument("--by", required=True)
    declare_parser.add_argument("--why", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "lock":
        return cmd_lock(args.workdir, args.spec)
    if args.cmd == "check":
        return cmd_check(args.workdir, args.spec)
    return cmd_declare(args.workdir, args.spec, args.by, args.why)


if __name__ == "__main__":
    sys.exit(main())
