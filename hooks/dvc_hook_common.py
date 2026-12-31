"""Shared helpers for the optional Python hooks in hooks/ (stdlib only)."""

import json
import os
import sys
import time
from pathlib import Path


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


def _log_error(workdir, exc, hook_name):
    """Append a hook error line to ~/.dvc/hooks/errors.log; ignore write errors."""
    try:
        folder = _real_home() / ".dvc" / "hooks"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "errors.log", "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} "
                         f"{hook_name} workdir={workdir} "
                         f"{type(exc).__name__}: {exc}\n")
    except Exception:
        pass


def _kanban_db():
    """Return the first existing kanban.db path from env or default locations, or None."""
    candidates = []
    if os.environ.get("HERMES_KANBAN_DB"):
        candidates.append(Path(os.environ["HERMES_KANBAN_DB"]))
    home = os.environ.get("HERMES_HOME", "").strip()
    if home:
        hermes_home_path = Path(home)
        root = hermes_home_path.parent.parent if hermes_home_path.parent.name == "profiles" else hermes_home_path
        candidates.append(root / "kanban.db")
    candidates.append(_real_home() / ".hermes-home" / "kanban.db")
    for path in candidates:
        if path.is_file():
            return path
    return None


def run_main(decide, hook_name):
    """Read hook JSON from stdin, call ``decide``, log crashes, and print one JSON object."""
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
        _log_error(payload.get("cwd") if isinstance(payload, dict) else "?",
                   exc, hook_name)
        answer = {}
    print(json.dumps(answer))
    return 0
