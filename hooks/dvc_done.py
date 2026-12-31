#!/usr/bin/env python3
"""Optional DVC DONE hook (pre_tool_call on kanban_complete): guard done-claims.

Stdlib only, Windows and Linux. Switched off until a profile's config.yaml
names it under hooks.pre_tool_call with matcher kanban_complete (see
HOOKS.md). The plugin never registers this script. Prints one JSON object;
a crash logs and prints {} so work continues.

If the card changed code (a source file listed in CODE_EXT), counted only from
when this card started, and its stage log does not pass dvc_stage.py check, the
kanban_complete call is refused, naming the missing stage and telling the agent
to do it and log it. After three refusals it tells the agent to block the card
so it goes to normal stopped-card triage. Cards that only write notes, docs,
screenshots, data, reports or logs complete normally.
"""

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

PACK = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".pipeline", ".turing", ".git", "__pycache__", ".venv", "venv",
             "node_modules", ".hg", ".svn"}
# Source files only; no .html because generated reports are HTML.
CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".c",
            ".h", ".cpp", ".rb", ".php", ".sh", ".ps1", ".cs", ".swift",
            ".kt", ".sql", ".css"}
STAGES = ("Define", "Economy", "Plan", "Teardown", "Build", "Verify")


def _real_home():
    """Return the user's real home directory, honoring HERMES_REAL_HOME and USERPROFILE."""
    if os.environ.get("HERMES_REAL_HOME"):
        return Path(os.environ["HERMES_REAL_HOME"])
    if os.name == "nt" and os.environ.get("USERPROFILE"):
        return Path(os.environ["USERPROFILE"])
    try:
        import pwd
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:
        return Path.home()


def _log_error(workdir, exc):
    """Append a hook error line to ~/.dvc/hooks/errors.log; ignore write errors."""
    try:
        folder = _real_home() / ".dvc" / "hooks"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "errors.log", "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} "
                         f"dvc_done workdir={workdir} "
                         f"{type(exc).__name__}: {exc}\n")
    except Exception:
        pass


def _state_path(task_id):
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", task_id)[:80] or "unknown"
    return _real_home() / ".dvc" / "hooks" / "done" / f"{safe}.json"


def _load_state(task_id):
    """Load saved hook state for a task; return empty dict if missing or unreadable."""
    try:
        data = json.loads(_state_path(task_id).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _save_state(task_id, state):
    """Atomically write hook state JSON for a task."""
    path = _state_path(task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temp, path)


def _kanban_db():
    """Return the first existing kanban.db path from env or default locations, or None."""
    candidates = []
    if os.environ.get("HERMES_KANBAN_DB"):
        candidates.append(Path(os.environ["HERMES_KANBAN_DB"]))
    home = os.environ.get("HERMES_HOME", "").strip()
    if home:
        p = Path(home)
        root = p.parent.parent if p.parent.name == "profiles" else p
        candidates.append(root / "kanban.db")
    candidates.append(_real_home() / ".hermes-home" / "kanban.db")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _card_started_at(task_id):
    """When this card's first run started, from the kanban DB; None if unknown."""
    path = _kanban_db()
    if not path:
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            run = con.execute(
                "select min(started_at) from task_runs where task_id=?",
                (task_id,)).fetchone()
            if run and run[0]:
                return float(run[0])
            row = con.execute(
                "select started_at from tasks where id=?",
                (task_id,)).fetchone()
            if row and row[0]:
                return float(row[0])
        finally:
            con.close()
    except (sqlite3.Error, ValueError, TypeError):
        return None
    return None


def _code_changed(workdir, started_at):
    """True when a code file outside DVC plumbing changed during this card."""
    folder = Path(workdir)
    if not folder.is_dir():
        return False
    cutoff = 0.0 if started_at is None else started_at - 1.0
    for root, subfolders, names in os.walk(folder):
        subfolders[:] = [s for s in subfolders
                         if s not in SKIP_DIRS
                         and not os.path.lexists(os.path.join(root, s, ".git"))]
        for name in names:
            path = Path(root) / name
            if path.suffix.lower() not in CODE_EXT:
                continue  # screenshots, data, reports, logs and notes are not code
            try:
                if path.is_symlink():
                    continue
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime >= cutoff:
                return True
    git = _which_git()
    if not git:
        return False
    try:
        done = subprocess.run(
            [git, "-C", str(folder), "status", "--porcelain", "-z",
             "--untracked-files=all"],
            capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    entries = done.stdout.split(b"\0")
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        status, raw = entry[:2], entry[3:]
        moved = b"D" in status or b"R" in status or b"C" in status
        if b"R" in status or b"C" in status:
            index += 1  # with -z the source path follows the destination
        rel = os.fsdecode(raw).replace("\\", "/")
        if not moved or SKIP_DIRS.intersection(rel.split("/")):
            continue
        if Path(rel).suffix.lower() not in CODE_EXT:
            continue
        # Existing files were checked by mtime above; a deletion or rename
        # only shows on the mtime of the folder that lost the entry.
        parent = (folder / rel).parent
        while not parent.exists() and parent != folder:
            parent = parent.parent
        try:
            if parent.stat().st_mtime >= cutoff:
                return True
        except OSError:
            continue
    return False


def _which_git():
    """Return the path to git on PATH, or None if not found."""
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(folder or ".") / ("git.exe" if os.name == "nt" else "git")
        if candidate.is_file():
            return str(candidate)
    return None


def _parse_ts(text):
    """Parse an ISO timestamp string into epoch seconds; return 0.0 if invalid."""
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except (ValueError, TypeError):
        return 0.0


def _stage_check(workdir, started_at):
    """(passed, reason, missing_stages) counting only entries since the card started."""
    log = Path(workdir) / ".pipeline" / "stages.jsonl"
    try:
        lines = log.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False, ("no stage log (.pipeline/stages.jsonl): every stage is "
                       "unlogged, which counts as an unlogged bypass"), list(STAGES)
    records = []
    bad_line = None
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            bad_line = f"stage log line {number} is not JSON"
            break
        if not isinstance(entry, dict) or entry.get("stage") not in STAGES:
            bad_line = f"stage log line {number} names no real stage"
            break
        if started_at is not None and _parse_ts(entry.get("ts")) < started_at - 1.0:
            continue  # an old run's stage, not this card's
        records.append(entry)
    if bad_line:
        return False, bad_line, list(STAGES)
    if not records:
        return False, ("no stage recorded since this card started: unlogged "
                       "stage(s): " + ", ".join(STAGES)), list(STAGES)
    sys.path.insert(0, str(PACK / "scripts"))
    import dvc_stage
    loops = dvc_stage._split_into_loops(records)
    for loop in loops:
        clean, reason = dvc_stage._check_loop(loop, STAGES)
        if not clean:
            passed = {e["stage"] for e in loop
                      if e.get("result") in ("PASS", "BYPASS")}
            missing = [s for s in STAGES if s not in passed]
            return False, reason, missing
    return True, "stage gates: OK", []


def decide(payload):
    """Return a block decision when kanban_complete runs with changed code and missing stages."""
    if payload.get("hook_event_name") != "pre_tool_call":
        return {}
    if payload.get("tool_name") != "kanban_complete":
        return {}
    extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
    args = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    task_id = str(extra.get("kanban_task_id") or args.get("task_id") or "").strip()
    if not task_id:
        return {}  # not a card job
    workdir = payload.get("cwd") or "."
    started_at = _card_started_at(task_id)
    state = _load_state(task_id)
    if started_at is None:
        # Unknown start: rely on the first sighting of this card, recorded here.
        started_at = state.get("first_seen")
        if started_at is None:
            state["first_seen"] = time.time()
            _save_state(task_id, state)
            started_at = state["first_seen"]
    if not _code_changed(workdir, started_at):
        _clear_state(task_id)
        return {}
    passed, reason, missing = _stage_check(workdir, started_at)
    if passed:
        _clear_state(task_id)
        return {}
    count = int(state.get("refusals", 0)) + 1
    state["refusals"] = count
    state["last_reason"] = reason
    _save_state(task_id, state)
    missing_text = ", ".join(missing) or "see reason"
    do_line = (f"Do the missing stage(s) now: {missing_text}; then log each "
               f"stage when it happens with scripts/dvc_stage.py log, never "
               f"afterward.")
    if count >= 3:
        message = (f"Refused (3 of 3): this card changed code and its DVC stages "
                   f"are still missing: {reason}. {do_line} Stop retrying "
                   f"kanban_complete. Block the card so it goes to normal "
                   f"stopped-card triage: "
                   f'kanban_block(task_id="{task_id}", reason="DVC stages '
                   f'missing: {missing_text}")')
    else:
        message = (f"Refused ({count} of 3): this card changed code, and "
                   f"dvc_stage.py check fails since the card started: {reason}. "
                   f"{do_line} After 3 refusals, block the card instead.")
    return {"action": "block", "message": message}


def _clear_state(task_id):
    """Delete saved hook state for a task; ignore missing or unremovable files."""
    try:
        _state_path(task_id).unlink()
    except OSError:
        pass


def main():
    """Read a hook JSON payload from stdin, print the decision JSON, and log crashes."""
    payload = {}
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        if raw.strip():
            payload = json.loads(raw)
    except Exception:
        payload = {}
    try:
        answer = decide(payload if isinstance(payload, dict) else {})
    except Exception as exc:
        _log_error(payload.get("cwd") if isinstance(payload, dict) else "?", exc)
        answer = {}
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
