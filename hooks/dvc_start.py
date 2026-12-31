#!/usr/bin/env python3
"""Optional DVC START hook (pre_llm_call): tell a coding job to load DVC first.

Stdlib only, Windows and Linux. Switched off until a profile's config.yaml
names it under hooks.pre_llm_call (see HOOKS.md). The plugin never registers
this script. Prints exactly one JSON object; any failure logs and prints {}.

On a coding job (a coding card, or a direct chat that asks for code in a code
folder) it injects one line telling the agent to load the main
disciplined-vibe-coding skill before writing code. It goes quiet once that
skill's text is already in the conversation, and on questions or non-code work.
"""

import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

MARKERS = ("Friction contract (hard rule)", "Disciplined vibe-coding pipeline")
CODE_KEYWORDS = re.compile(
    r"(?i)\b(?:code|coding|implement|fix|bug|debug|patch|refactor|script|"
    r"function|class|module|test|unit test|build|compile|feature|repo|"
    r"repository|python|javascript|typescript|bash|shell|sql|api|cli|"
    r"frontend|backend|database|commit|pull request|pr)\b")
ACTION_WORDS = re.compile(
    r"(?i)\b(?:fix|implement|add|build|write|create|change|update|refactor|"
    r"debug|test|remove|rename|port|migrate|patch|edit|make|repair)\b")
QUESTION_START = re.compile(
    r"(?i)^\s*(?:what|why|how|who|when|where|which|is|are|does|do|did|can|"
    r"could|should|would|explain|summarise|summarize|tell me|describe|show me)\b")
SKIP_DIRS = {".pipeline", ".turing", ".git", "__pycache__", ".venv", "venv",
             "node_modules", ".hg", ".svn"}
CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".c",
            ".h", ".cpp", ".rb", ".php", ".sh", ".ps1", ".cs", ".swift",
            ".kt", ".sql", ".html", ".css"}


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
                         f"dvc_start workdir={workdir} "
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
        p = Path(home)
        root = p.parent.parent if p.parent.name == "profiles" else p
        candidates.append(root / "kanban.db")
    candidates.append(_real_home() / ".hermes-home" / "kanban.db")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _card(task_id):
    """Read a kanban task's (title, body) read-only from kanban.db; None if unavailable."""
    path = _kanban_db()
    if not path:
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            row = con.execute(
                "select title, body from tasks where id=?", (task_id,)).fetchone()
        finally:
            con.close()
        return row
    except sqlite3.Error:
        return None


def _text_of(value):
    """Extract plain text from a string or list of message content parts."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
        return "\n".join(parts)
    return ""


def _skill_loaded(extra):
    """True when conversation history already contains a DVC skill marker."""
    history = extra.get("conversation_history")
    if not isinstance(history, list):
        return False
    for message in history:
        if not isinstance(message, dict):
            continue
        text = _text_of(message.get("content"))
        if any(marker in text for marker in MARKERS):
            return True
    return False


def _code_folder(cwd):
    """True when ``cwd`` looks like a code project; False if a child holds its own .git."""
    folder = Path(cwd)
    if (folder / ".git").exists() or (folder / ".pipeline").is_dir():
        return True
    try:
        for entry in folder.iterdir():
            if entry.is_dir() and entry.name not in SKIP_DIRS:
                if (entry / ".git").exists():
                    return False  # another worker's worktree
            if entry.suffix.lower() in CODE_EXT:
                return True
    except OSError:
        return False
    return False


def _coding_job(payload):
    """True when the hook payload represents an active coding card or coding request."""
    extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
    task_id = extra.get("kanban_task_id")
    if task_id:
        card = _card(task_id)
        if card:
            text = f"{card[0] or ''}\n{card[1] or ''}"
            return bool(CODE_KEYWORDS.search(text))
        return _code_folder(payload.get("cwd") or ".")
    message = _text_of(extra.get("user_message") or "").strip()
    if not message or message.endswith("?"):
        return False
    if QUESTION_START.search(message):
        return False
    if not ACTION_WORDS.search(message):
        return False
    return _code_folder(payload.get("cwd") or ".")


def decide(payload):
    """Inject the DVC skill reminder on coding jobs unless the skill is already loaded."""
    extra = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
    if _skill_loaded(extra):
        return {}
    if not _coding_job(payload):
        return {}
    return {"context": (
        "[DVC] This is a coding job. Load the disciplined-vibe-coding main "
        "skill (skill_view name \"disciplined-vibe-coding:disciplined-vibe-coding\") "
        "before writing any code, and log each DVC stage with "
        "scripts/dvc_stage.py as it happens.")}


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
        _log_error(payload.get("cwd") if isinstance(payload, dict) else "?",
                   exc)
        answer = {}
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
