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
import bisect
import inspect
import io
import os
import re
import stat
import subprocess
import sys
import time
import tokenize
from pathlib import Path

MAX_FUNCTION_LINES = 60
# Advice must not hold up a run, whatever a build leaves behind.
MAX_FILE_BYTES = 300_000          # one Python file
MAX_CHANGED_BYTES = 1_000_000     # all changed Python that gets parsed
MAX_PYTHON_BYTES = 50_000_000     # all Python read from a folder
MAX_FILES = 20_000
MAX_SECONDS = 10                  # one look through a folder, or one comparison
MAX_FINDINGS_SHOWN = 100
MAX_PATHS_SHOWN = 20

LONG_REASON_RE = re.compile(r"#\s*long because:\s*\S", re.IGNORECASE)
# A tag only its author can look up: "fix B", "card 3", "finding H2". The letter
# must be a capital: "fix a crash" is ordinary prose.
PRIVATE_TAG_RE = re.compile(
    r"\b(?i:fix|finding)\s+[A-Z]\d{0,2}\b(?!-)"
    r"|\b(?i:card|ticket)\s+(?:[A-Z]\d{0,2}|\d{1,3})\b(?!-)")

PYTHON_SUFFIXES = (".py", ".pyw")

LOOP_COUNTERS = {"i", "j", "k"}
ALLOWED_SHORT_NAMES = {"_", "id", "ip"}

SKIP_FOLDERS = {".git", ".hg", ".svn", ".pipeline", "__pycache__", ".venv",
                "venv", "node_modules"}
# Files that hold no code. Any other non-Python file is named as not checked.
NOT_CODE = {".txt", ".md", ".rst", ".csv", ".tsv", ".json", ".jsonl",
            ".log", ".lock", ".pyc", ".pdf", ".png", ".jpg", ".jpeg", ".gif",
            ".svg", ".ico", ".zip", ".gz"}

# What parsing or reading odd Python can raise. None of it may stop a run.
UNREADABLE = (SyntaxError, ValueError, TypeError, RecursionError, MemoryError,
              tokenize.TokenError)

NOT_A_PASS = ("This is advice, not a gate. It is not a pass either: code "
              "outside functions is not looked at, and whether a name is clear "
              "is for the reviewer to judge.")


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


def check_function(function, comments, is_nested):
    """Findings for one function, each a short phrase."""
    findings = []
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
    prose = [*comments, ast.get_docstring(function) or ""]
    tags = sorted({" ".join(match.group().split())
                   for text in prose for match in PRIVATE_TAG_RE.finditer(text)})
    if tags:
        findings.append("private tags: " + ", ".join(tags))
    return findings


# ---------- one version of the code against another ----------

def _lines_of(function):
    """First and last line, decorators included."""
    first_lines = [function.lineno] + [decorator.lineno for decorator
                                       in function.decorator_list]
    return min(first_lines), function.end_lineno


def _functions(source):
    """(node, its own comments, is_nested, identity) for every function.

    Two functions with the same identity have the same code and comments, even
    at another indentation or in another file. Raises one of UNREADABLE when
    the source cannot be parsed.
    """
    comment_lines, comments = [], []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            comment_lines.append(token.start[0])
            comments.append(token.string)
    found = []

    def comments_between(first, last):
        return comments[bisect.bisect_left(comment_lines, first):
                        bisect.bisect_right(comment_lines, last)]

    def visit(node, inside_function):
        """Add the functions under a node; return the outermost ones' lines."""
        outermost = []
        for child in ast.iter_child_nodes(node):
            is_function = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            if is_function or isinstance(child, ast.ClassDef):
                description = ast.get_docstring(child, clean=False)
                if description is not None:  # its indentation is not content
                    child.body[0].value.value = inspect.cleandoc(description)
            nested = visit(child, inside_function or is_function)
            if not is_function:
                outermost += nested
                continue
            first, last = _lines_of(child)
            own, next_line = [], first
            for nested_first, nested_last in nested:
                own += comments_between(next_line, nested_first - 1)
                next_line = nested_last + 1
            own += comments_between(next_line, last)
            identity = (ast.dump(child), tuple(comments_between(first, last)))
            found.append((child, own, inside_function, identity))
            outermost.append((first, last))
        return outermost

    visit(ast.parse(source), False)
    return found


def _printable(text):
    """Text with control characters shown as codes, so a name cannot act."""
    return "".join(character if character.isprintable()
                   else ascii(character)[1:-1] for character in text)


def _path_list(paths):
    """Paths for one report line, cut short when there are many."""
    shown = ", ".join(paths[:MAX_PATHS_SHOWN])
    hidden_count = len(paths) - MAX_PATHS_SHOWN
    return shown + (f" and {hidden_count} more" if hidden_count > 0 else "")


def _parse(content):
    """_functions(), or None when the content cannot be read as Python."""
    try:
        return _functions(content)
    except UNREADABLE:
        return None


def _is_link(content):
    """Whether a snapshot entry stands for a link."""
    return isinstance(content, tuple) and bool(content) and stat.S_ISLNK(content[0])


def _known_before(before, after):
    """Identities of the functions in changed or removed files, as they were.

    None when some of that code cannot be read: then an old function that
    moved could not be told from a new one.
    """
    known, bytes_left, deadline = set(), MAX_CHANGED_BYTES, time.monotonic() + MAX_SECONDS
    new_python = {os.path.splitext(path)[0] for path in after
                  if _is_python(path) and path not in before}
    for path, content in before.items():
        if not _is_python(path):
            if path not in after and os.path.splitext(path)[0] in new_python:
                return None  # a script renamed to .py: its old text is unknown
            continue
        if after.get(path) == content:
            continue
        bytes_left -= len(content)
        too_much = bytes_left < 0 or time.monotonic() > deadline
        functions = None if too_much else _parse(content)
        if functions is None:
            return None
        known |= {identity for *_, identity in functions}
    return known


def _parse_changed(before, after):
    """Parse the Python that changed, within the limits.

    Returns (known, parsed, not_checked): the identities that existed before,
    the functions of each file now, and for each reason the files it covers.
    """
    known = _known_before(before, after)
    parsed, not_checked = {}, {}
    bytes_left, deadline = MAX_CHANGED_BYTES, time.monotonic() + MAX_SECONDS
    for path in sorted(after):
        content = after[path]
        if before.get(path) == content:
            continue
        functions, reason = None, "cannot be read as Python"
        if _is_link(content):
            reason = "links are not followed"
        elif not _is_python(path):
            reason = "not Python"
        else:
            bytes_left -= len(content)
            if bytes_left < 0 or time.monotonic() > deadline:
                reason = "too much changed code"
            else:
                functions = _parse(content)
        if functions is not None and known is None:
            functions = None
            reason = "earlier code could not be read, so old and new look alike"
        if functions is None:
            not_checked.setdefault(reason, []).append(path)
        else:
            parsed[path] = functions
    return known, parsed, not_checked


def compare(before, after):
    """Report lines about what changed, or [] when no code did.

    Both arguments map a relative path to the file's text, for Python, or to a
    tuple that shows whether it changed, for the rest.
    """
    known, parsed, not_checked = _parse_changed(before, after)
    findings, checked_count = [], 0
    for path, functions in parsed.items():
        new = [entry for entry in functions if entry[-1] not in known]
        checked_count += len(new)
        for function, comments, is_nested, _ in sorted(
                new, key=lambda entry: entry[0].lineno):
            findings += [f"- {path}:{function.lineno} {function.name}: {finding}"
                         for finding in check_function(function, comments, is_nested)]
    lines = []
    if parsed:
        lines.append(f"{checked_count} new or changed Python function(s) looked "
                     f"at, {len(findings)} finding(s). {NOT_A_PASS}")
        lines += findings[:MAX_FINDINGS_SHOWN]
        if len(findings) > MAX_FINDINGS_SHOWN:
            lines.append(f"- and {len(findings) - MAX_FINDINGS_SHOWN} more finding(s)")
    lines += [f"Not checked ({reason}): {_path_list(paths)}"
              for reason, paths in not_checked.items()]
    return [_printable(line) for line in lines]


# ---------- where the two versions come from ----------

def _is_python(path):
    """Whether a file is Python, going by its name only."""
    return Path(path).suffix.lower() in PYTHON_SUFFIXES


def _is_code(path):
    """Whether a file counts as code, going by its name only."""
    return Path(path).suffix.lower() not in NOT_CODE


def _stop_the_look(error):
    """os.walk skips a folder it cannot open; the report must not hide that."""
    raise error


def snapshot(workdir):
    """The code in a folder now, in the form compare() takes.

    Links are noted but not followed. Raises OSError when a folder cannot be
    read, and RuntimeError when there is too much to look at.
    """
    files, python_bytes, deadline = {}, 0, time.monotonic() + MAX_SECONDS
    for folder, subfolders, names in os.walk(workdir, onerror=_stop_the_look):
        subfolders[:] = [name for name in subfolders if name not in SKIP_FOLDERS]
        # os.walk lists a linked folder among the folders, but does not enter it.
        links = [name for name in subfolders if os.path.islink(Path(folder) / name)]
        for name in filter(_is_code, names + links):
            path = Path(folder) / name
            content = _file_content(path)
            files[path.relative_to(workdir).as_posix()] = content
            python_bytes += len(content) if isinstance(content, str) else 0
            if len(files) > MAX_FILES or python_bytes > MAX_PYTHON_BYTES:
                raise RuntimeError("too much code")
        if time.monotonic() > deadline:
            raise RuntimeError("too slow")
    return files


def _file_content(path):
    """A Python file's text; for anything else, a tuple that shows a change.

    A link, a pipe, or a Python file too big or impossible to read also gives
    a tuple.
    """
    try:
        details = path.lstat()
    except OSError:
        return ()
    if _is_python(path) and stat.S_ISREG(details.st_mode) \
            and details.st_size <= MAX_FILE_BYTES:
        try:
            return path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            pass
    return (details.st_mode, details.st_size, details.st_mtime_ns)


def _git(workdir, *arguments):
    """Output of a git command, as bytes. Raises on failure so compare_with_commit reports git errors (kept separate from dvc_select._git)."""
    # fsmonitor names a program to run; the folder's settings must not pick it.
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-C",
                           str(workdir), *arguments], check=True,
                          capture_output=True, timeout=60).stdout


def compare_with_commit(workdir, commit):
    """compare() for a git folder: that commit against the files on disk."""
    commit = _git(workdir, "rev-parse", "--verify", "--end-of-options",
                  commit + "^{commit}").decode().strip()
    top = Path(_git(workdir, "rev-parse", "--show-toplevel").decode().strip())
    changed = _git(top, "diff", "--name-only", "--no-renames", "-z", commit)
    untracked = _git(top, "ls-files", "--others", "--exclude-standard", "-z")
    paths = [path for path in (changed + untracked).decode().split("\0")
             if path and _is_code(path)]
    old_paths = set(_git(top, "ls-tree", "-r", "--name-only", "-z",
                         commit).decode().split("\0"))
    before = {path: _git(top, "show", f"{commit}:{path}").decode(
                  "utf-8-sig", "replace").replace("\r\n", "\n")
              if _is_python(path) else ()
              for path in paths if path in old_paths}
    after = {path: _file_content(top / path) for path in paths
             if os.path.lexists(top / path)}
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
    if hasattr(sys.stdout, "reconfigure"):  # a Windows console may lack a letter
        sys.stdout.reconfigure(errors="backslashreplace")
    print("\n".join(lines or [f"No code was added or edited since {args.since}; "
                              "nothing was checked."]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
