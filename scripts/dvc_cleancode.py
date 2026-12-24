#!/usr/bin/env python3
"""Clean-code check: advice about new or changed Python functions.

The rules are in plugins/disciplined-vibe-coding/references/clean-code.md.
This file checks the four that a machine can see: length, very short names,
missing descriptions and private tags. Whether a name is clear stays with the
reviewer.

It never decides anything. The command always exits 0, and the unattended run
only copies the findings into its report.

Usage:
    python scripts/dvc_cleancode.py [--workdir PATH] [--since COMMIT]
"""

import argparse
import ast
import hashlib
import io
import os
import re
import subprocess
import sys
import textwrap
import tokenize
from pathlib import Path

MAX_FUNCTION_LINES = 60
MAX_FILE_BYTES = 1_000_000
MAX_FILES = 20_000

LONG_REASON_RE = re.compile(r"#\s*long because:\s*\S", re.IGNORECASE)
# A tag only its author can look up: "fix B", "card 3", "finding H2".
PRIVATE_TAG_RE = re.compile(
    r"\b(?:fix|card|finding|ticket|item)\s+(?:[A-Z]\d{0,2}|\d{1,3})\b(?!-)",
    re.IGNORECASE)

LOOP_COUNTERS = {"i", "j", "k"}
ALLOWED_SHORT_NAMES = {"_", "id", "ip"}

SKIP_FOLDERS = {".git", ".hg", ".svn", ".pipeline", "__pycache__", ".venv",
                "venv", "node_modules"}
# Files that hold no code. Any other non-Python file is named as not checked.
NOT_CODE = {"", ".txt", ".md", ".rst", ".csv", ".tsv", ".json", ".jsonl",
            ".log", ".lock", ".pyc", ".pdf", ".png", ".jpg", ".jpeg", ".gif",
            ".svg", ".ico", ".zip", ".gz"}

# What parsing or reading odd Python can raise. None of it may stop a run.
UNREADABLE = (SyntaxError, ValueError, TypeError, RecursionError, MemoryError,
              tokenize.TokenError)

NOT_A_PASS = ("This is advice, not a gate. Whether each name is clear is for "
              "the reviewer to judge.")


# ---------- one function ----------

def _own_nodes(function):
    """Every node of a function except those inside a function nested in it."""
    waiting = list(ast.iter_child_nodes(function))
    while waiting:
        node = waiting.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            waiting.extend(ast.iter_child_nodes(node))


def _names_given(function):
    """Names the function creates, minus loop counters and one-line scopes."""
    names = {function.name}
    arguments = function.args
    names |= {argument.arg for argument in
              arguments.posonlyargs + arguments.args + arguments.kwonlyargs
              + [arguments.vararg, arguments.kwarg] if argument}
    excused = set()
    for node in _own_nodes(function):
        if isinstance(node, (ast.comprehension, ast.Lambda)):
            excused |= {id(inner) for inner in ast.walk(node)}
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            excused |= {id(inner) for inner in ast.walk(node.target)
                        if isinstance(inner, ast.Name)
                        and inner.id in LOOP_COUNTERS}
    for node in _own_nodes(function):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) \
                and id(node) not in excused:
            names.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
    return names


def _needs_description(function, is_nested):
    """False where the name or the single line already says it."""
    return not (is_nested or len(function.body) == 1
                or function.name.startswith(("test_", "__"))
                or ast.get_docstring(function))


def _comments(source):
    """Every comment in a piece of source."""
    return [token.string for token in
            tokenize.generate_tokens(io.StringIO(source).readline)
            if token.type == tokenize.COMMENT]


def check_function(function, source, is_nested):
    """Findings for one function, each a short phrase."""
    findings = []
    comments = _comments(source)
    line_count = function.end_lineno - function.lineno + 1
    if line_count > MAX_FUNCTION_LINES and \
            not any(LONG_REASON_RE.search(comment) for comment in comments):
        findings.append(f"{line_count} lines; split it, or add "
                        "'# Long because: <reason>'")
    short_names = sorted(name for name in _names_given(function)
                         if len(name) <= 2 and name not in ALLOWED_SHORT_NAMES)
    if short_names:
        findings.append("very short names: " + ", ".join(short_names))
    if _needs_description(function, is_nested):
        findings.append("no description")
    prose = comments + [ast.get_docstring(function) or ""]
    tags = sorted({" ".join(match.group().split())
                   for text in prose for match in PRIVATE_TAG_RE.finditer(text)})
    if tags:
        findings.append("private tags: " + ", ".join(tags))
    return findings


# ---------- one version of the code against another ----------

def _functions(source):
    """(node, its own source, is_nested) for every function in a file.

    Raises one of UNREADABLE when the file cannot be parsed.
    """
    # Not splitlines(): that also splits at characters Python does not.
    lines = list(io.StringIO(source))
    found = []

    def visit(node, inside_function):
        for child in ast.iter_child_nodes(node):
            is_function = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            if is_function:
                text = "".join(lines[child.lineno - 1:child.end_lineno])
                found.append((child, textwrap.dedent(text), inside_function))
            visit(child, inside_function or is_function)

    visit(ast.parse(source), False)
    return found


def _old_functions(before):
    """The source of every function that existed before, wherever it was.

    Looking in all files keeps a function that only moved out of the findings.
    """
    known = set()
    for path, content in before.items():
        if path.endswith(".py"):
            try:
                known |= {source for _, source, _ in _functions(content)}
            except UNREADABLE:
                continue
    return known


def _check_file(path, content, known):
    """(functions looked at, finding lines) for one changed Python file.

    Raises one of UNREADABLE when the file cannot be parsed.
    """
    checked_count, findings = 0, []
    for function, source, is_nested in _functions(content):
        if source not in known:
            checked_count += 1
            findings += [f"- {path}:{function.lineno} {function.name}: {finding}"
                         for finding in check_function(function, source, is_nested)]
    return checked_count, findings


def compare(before, after):
    """Report lines about what changed, or [] when no code did.

    Both arguments map a relative path to the file's text, for Python, or to
    a hash for other code. A file that could not be read maps to a tuple.
    """
    changed = sorted(path for path, content in after.items()
                     if before.get(path) != content)
    python_files = [path for path in changed if path.endswith(".py")]
    not_python = [path for path in changed if not path.endswith(".py")]
    known = _old_functions(before)
    findings, unreadable, checked_count = [], [], 0
    for path in python_files:
        try:
            file_count, file_findings = _check_file(path, after[path], known)
        except UNREADABLE:
            unreadable.append(path)
        else:
            checked_count += file_count
            findings += file_findings
    lines = []
    if python_files:
        lines.append(f"{checked_count} new or changed Python function(s) looked "
                     f"at, {len(findings)} finding(s). {NOT_A_PASS}")
        lines += findings
    if unreadable:
        lines.append("Not checked (cannot be read as Python): "
                     + ", ".join(unreadable))
    if not_python:
        lines.append("Not checked (not Python): " + ", ".join(not_python))
    return lines


# ---------- where the two versions come from ----------

def _is_code(path):
    """Whether a file counts as code, going by its name only."""
    return Path(path).suffix.lower() not in NOT_CODE


def snapshot(workdir):
    """The code in a folder now, in the form compare() takes.

    Links are not followed. Raises RuntimeError when there are too many files.
    """
    files = {}
    for folder, subfolders, names in os.walk(workdir):
        subfolders[:] = [name for name in subfolders if name not in SKIP_FOLDERS]
        for name in filter(_is_code, names):
            path = Path(folder) / name
            if path.is_symlink() or not path.is_file():
                continue
            if len(files) >= MAX_FILES:
                raise RuntimeError(f"more than {MAX_FILES} code files")
            files[path.relative_to(workdir).as_posix()] = _file_content(path)
    return files


def _file_content(path):
    """A Python file's text, or another file's hash.

    For a file too big or impossible to read: a tuple that still shows whether
    it changed.
    """
    details = None
    try:
        details = path.stat()
        if details.st_size > MAX_FILE_BYTES:
            return (details.st_size, details.st_mtime_ns)
        if path.suffix == ".py":
            return path.read_text(encoding="utf-8-sig")
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except (OSError, UnicodeDecodeError):
        return (details.st_size, details.st_mtime_ns) if details else ()


def _git(workdir, *arguments):
    """Output of a git command, as bytes. Raises on failure."""
    return subprocess.run(["git", "-C", str(workdir), *arguments], check=True,
                          capture_output=True, timeout=60).stdout


def compare_with_commit(workdir, commit):
    """compare() for a git folder: that commit against the files on disk."""
    commit = _git(workdir, "rev-parse", "--verify", "--end-of-options",
                  commit + "^{commit}").decode().strip()
    top = Path(_git(workdir, "rev-parse", "--show-toplevel").decode().strip())
    changed = _git(top, "diff", "--name-only", "--no-renames", "-z", commit)
    untracked = _git(top, "ls-files", "--others", "--exclude-standard", "-z")
    paths = [path for path in (changed + untracked).decode().split("\0") if path]
    old_paths = _git(top, "ls-tree", "-r", "--name-only", "-z", commit)
    before = {}
    for path in old_paths.decode().split("\0"):
        if path.endswith(".py"):
            before[path] = _git(top, "show", f"{commit}:{path}").decode(
                "utf-8-sig", "replace").replace("\r\n", "\n")
    after = {path: _file_content(top / path) for path in filter(_is_code, paths)
             if (top / path).is_file() and not (top / path).is_symlink()}
    return compare(before, after)


def main(argv=None):
    """Command line. Always returns 0: this is advice."""
    parser = argparse.ArgumentParser(description="Clean-code advice (never a gate)")
    parser.add_argument("--workdir", default=".", help="a folder in a git project")
    parser.add_argument("--since", default="HEAD",
                        help="compare the files on disk with this commit")
    args = parser.parse_args(argv)
    try:
        lines = compare_with_commit(args.workdir, args.since)
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
        lines = [f"Not checked: git could not compare with {args.since!r} "
                 f"({type(exc).__name__})."]
    print("\n".join(lines or [f"No code changed since {args.since}; "
                              "nothing was checked."]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
