"""Which workdir files may go to the reviewer.

A snapshot before Build says what the build created or changed. Ignore
rules, a deny list of file names and a content scan then keep files back.

The content scan is a tripwire, not a guarantee: it knows a few common
shapes of secret and will miss others.
"""

import fnmatch
import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import dvc_hermes

# Folders that never enter a packet, at any depth: run plumbing, history,
# bytecode and installed dependencies.
SKIP_PARTS = {".pipeline", ".turing", ".git", "__pycache__", ".venv", "venv",
              "node_modules", ".hg", ".svn"}

DENIED_NAMES = (".env*", "*.pem", "*.key", "id_rsa*", "*.pfx", ".npmrc",
                ".netrc", "credentials*", "*.kdbx")

WITHHELD = "withheld: looks like a secret"
NEEDS_ALLOW_REASON = "not covered by an approved --allow pattern"
NEEDS_OPT_IN_REASON = "new untracked file needs an approved --allow pattern"

SECRET_PATTERNS = tuple(re.compile(pattern) for pattern in (
    rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
    rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    rb"\bsk-[A-Za-z0-9_-]{16,}",
    rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})",
    rb"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
    # A quoted value given to a name that says key, secret or token.
    # It needs two digits, so ordinary identifiers and words with a trailing
    # index ("user_profile_v2", "section-heading-2", key="nav-item-home-1") pass.
    rb"(?i)(?:key|secret|token|passwd|password)[A-Za-z0-9_-]*[\"']?[ \t]*[:=]"
    rb"[ \t]*([\"'])(?=[^\"'\s]*[0-9][^\"'\s]*[0-9])[^\"'\s]{12,}\1",
    # The unquoted form of .env files and shell exports: an upper-case name.
    rb"(?m)^[ \t]*(?:export[ \t]+)?[A-Z0-9_]*(?:KEY|SECRET|TOKEN|PASSWORD)"
    rb"[A-Z0-9_]*[ \t]*[=:][ \t]*(?=[^\s]*[0-9])[A-Za-z0-9_+/=.-]{12,}[ \t]*\r?$",
))


def looks_secret(data: bytes) -> bool:
    """True when the bytes hold something shaped like a secret."""
    return any(pattern.search(data) for pattern in SECRET_PATTERNS)


def denied_name(rel: str) -> bool:
    """True for a file whose name alone says it holds secrets."""
    name = rel.rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in DENIED_NAMES)


def skipped(rel: str) -> bool:
    """True for run plumbing, dependencies and bytecode."""
    parts = rel.split("/")
    return bool(SKIP_PARTS.intersection(parts)) or rel.endswith(".pyc")


def allowed(rel: str, globs) -> bool:
    """True when there is no allowlist or one of its globs matches.

    A ``*`` also matches ``/``, so ``src/*`` covers everything under src.
    """
    return not globs or any(fnmatch.fnmatch(rel, pattern) for pattern in globs)


def fingerprint_file(path: Path):
    """(size, sha256) of a regular file; None for anything else."""
    try:
        if not os.path.isfile(path) or os.path.islink(path):
            return None
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return (os.path.getsize(path), digest.hexdigest())
    except OSError:
        return None


def _nested_repo(path) -> bool:
    """True when a folder has its own .git file or folder."""
    return os.path.lexists(os.path.join(str(path), ".git"))


def in_nested_repo(workdir, rel: str) -> bool:
    """True when a path sits inside a folder that is its own repository."""
    parts = rel.split("/")[:-1]
    current = Path(workdir)
    for part in parts:
        current = current / part
        if _nested_repo(current):
            return True
    return False


def workdir_files(workdir):
    """Workdir files that may enter a packet, skipping nested repositories."""
    workdir = Path(workdir)
    found = []
    for folder, subfolders, names in os.walk(workdir):
        subfolders[:] = sorted(
            name for name in subfolders
            if name not in SKIP_PARTS
            and not os.path.islink(os.path.join(folder, name))
            and not _nested_repo(Path(folder) / name))
        for name in names:
            path = Path(folder) / name
            rel = path.relative_to(workdir).as_posix()
            if not skipped(rel):
                found.append(path)
    return sorted(found)


def snapshot(workdir) -> dict:
    """{relative path: (size, sha256) or None} for what is in the workdir now.

    None marks a link or a file that could not be read. It was there, so it
    must not count as new later. Never raises. Nested repositories (another
    worker's worktree) are skipped whole.
    """
    workdir = Path(workdir)
    found = {}
    for folder, subfolders, names in os.walk(workdir):
        links = [name for name in subfolders
                 if os.path.islink(os.path.join(folder, name))
                 and name not in SKIP_PARTS]
        subfolders[:] = [name for name in subfolders if name not in SKIP_PARTS
                         and not os.path.islink(os.path.join(folder, name))
                         and not _nested_repo(Path(folder) / name)]
        for name in names + links:
            path = Path(folder) / name
            rel = path.relative_to(workdir).as_posix()
            if not skipped(rel):
                found[rel] = fingerprint_file(path)
    return found


def changed_since(before: dict, after: dict) -> dict:
    """{path: sha256 or None} for what is new or different in ``after``."""
    changed = {}
    for rel, now in after.items():
        if rel in before and (before[rel] is None or before[rel] == now):
            continue
        changed[rel] = now[1] if now else None
    return changed


def _git(workdir, arguments, timeout=60):
    """Run git in workdir; return CompletedProcess or None when unavailable so review planning works without git (kept separate from dvc_cleancode._git)."""
    path = os.pathsep.join(dvc_hermes._safe_path_folders(workdir))
    git = shutil.which("git", path=path)
    if not git:
        return None
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    try:
        return subprocess.run(
            [git, "-c", "core.fsmonitor=false", "-C", str(workdir), *arguments],
            capture_output=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


def _names(output):
    return [entry for entry in
            output.decode("utf-8", "surrogateescape").split("\0") if entry]


def git_changed_since(workdir, ref):
    """Tracked files that differ from ``ref``, committed or not.

    Raises ValueError when the ref cannot be read or git is unavailable.
    """
    if not ref or ref.startswith("-") or "\0" in ref:
        raise ValueError(f"invalid --since ref: {ref!r}")
    done = _git(workdir, ["diff", "--name-only", "-z", ref, "--"])
    if done is None:
        raise ValueError("--since needs git, which is not installed")
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip()[:200]
        raise ValueError(f"--since {ref!r} could not be read: {detail}")
    return _names(done.stdout)


def git_untracked(workdir):
    """(untracked, ignored) paths that git does not track yet."""
    done = _git(workdir, ["ls-files", "--others", "--exclude-standard", "-z"])
    ignored_done = _git(workdir, ["ls-files", "--others", "--ignored",
                                  "--exclude-standard", "-z"])
    if done is None or done.returncode != 0:
        return set(), set()
    untracked = set(_names(done.stdout))
    ignored = set(_names(ignored_done.stdout)) if (
        ignored_done is not None and ignored_done.returncode == 0) else set()
    return untracked, ignored


def _review_sources(workdir, changed, since, include, pending, pending_reasons):
    """Collect candidate (path, requested) pairs, include matches, and held-back paths."""
    sources = []
    include_rels = set()
    held_back_pending = set()
    changed_set = set(changed)
    reasons_map = pending_reasons or {}
    for rel in sorted(changed):
        sources.append((rel, False))
    for rel in sorted(pending or ()):
        if rel not in changed_set and reasons_map.get(rel) == NEEDS_OPT_IN_REASON:
            held_back_pending.add(rel)
        sources.append((rel, False))
    if since:
        for rel in sorted(git_changed_since(workdir, since)):
            sources.append((rel, True))
    if include:
        untracked, _ = git_untracked(workdir)
        already = {rel for rel, _ in sources}
        for rel in sorted(untracked):
            if rel not in already and any(
                    fnmatch.fnmatch(rel, glob) for glob in include):
                sources.append((rel, True))
                include_rels.add(rel)
    return sources, include_rels, held_back_pending


def review_plan(workdir, changed=None, since=None, include=(), pending=(),
                allow_globs=(), pending_reasons=None):
    """Which code files enter the review set, and which were left out.

    ``changed`` maps build-changed paths to their sha256. None means "every
    workbook file" (a pre-run caller that took no snapshot). ``since`` adds
    tracked files that differ from that ref, committed or not; ``include``
    adds untracked files matching its globs, but only when a pattern the user
    approved in the grant (``allow_globs``) matches the file. ``pending`` are
    files an earlier review did not pass, kept until one passes; entries whose
    ``pending_reasons`` value is ``NEEDS_OPT_IN_REASON`` stay held back until an
    approved ``allow_globs`` pattern covers them or a later build changes them.

    Ignored, skipped and nested-repository files never enter the set, whatever
    the flags. Returns {"code": sorted paths, "left_out": [{"path", "why",
    "partial"}]}. ``partial`` marks a file the caller explicitly asked for
    (--since / --include) that the approval did not cover.
    """
    workdir = Path(workdir)
    left_out = []
    chosen = set()

    def usable(rel):
        return (bool(rel) and not skipped(rel)
                and not in_nested_repo(workdir, rel)
                and rel != "build-log.txt"
                and (workdir / rel).is_file()
                and not os.path.islink(workdir / rel))

    if changed is None:
        for path in workdir_files(workdir):
            rel = path.relative_to(workdir).as_posix()
            if rel != "build-log.txt":
                chosen.add(rel)
        return {"code": sorted(chosen), "left_out": []}

    sources, include_rels, held_back_pending = _review_sources(
        workdir, changed, since, include, pending, pending_reasons)
    ignored = git_ignored(workdir, [rel for rel, _ in sources])
    left_out_paths = set()
    for rel, requested in sources:
        if rel in ignored or not usable(rel):
            continue
        # include and held-back pending files are opt-in: an empty allowlist does not cover them.
        if (rel in include_rels or rel in held_back_pending) and (
                not allow_globs or not allowed(rel, allow_globs)):
            if rel not in left_out_paths:
                left_out_paths.add(rel)
                left_out.append({"path": rel, "why": NEEDS_OPT_IN_REASON,
                                 "partial": True})
            continue
        if allow_globs and not allowed(rel, allow_globs):
            if rel not in left_out_paths:
                left_out_paths.add(rel)
                left_out.append({"path": rel, "why": NEEDS_ALLOW_REASON,
                                 "partial": requested})
            continue
        chosen.add(rel)
    return {"code": sorted(chosen), "left_out": left_out}


def git_ignored(workdir, rels) -> set:
    """The paths that git's ignore rules cover, tracked or not.

    Empty without git or outside a repository: the deny list and the content
    scan still apply.
    """
    rels = list(rels)
    path = os.pathsep.join(dvc_hermes._safe_path_folders(workdir))
    git = shutil.which("git", path=path)
    if not git or not rels:
        return set()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    try:
        done = subprocess.run(
            [git, "-c", "core.fsmonitor=false", "-C", str(workdir),
             "check-ignore", "--no-index", "--stdin", "-z"],
            input="".join(f"{rel}\0" for rel in rels).encode("utf-8", "surrogateescape"),
            capture_output=True, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError):
        return set()
    return {entry for entry in
            done.stdout.decode("utf-8", "surrogateescape").split("\0") if entry}
