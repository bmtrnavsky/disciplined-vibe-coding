"""Environment facts shared by DVC: the real home folder and the agent program."""

import os
from pathlib import Path

# Environment markers each program sets in the commands it starts. Checked
# against real sessions: Claude Code (CLAUDECODE, CLAUDE_CODE_ENTRYPOINT),
# Antigravity CLI (ANTIGRAVITY_AGENT and other ANTIGRAVITY_* variables),
# Codex (CODEX_CI, CODEX_THREAD_ID, CODEX_TOOL_CALL_ID), Hermes (HERMES_AGENT,
# _HERMES_GATEWAY). AI_AGENT is set by Claude Code and inherited from Hermes.
def agent_program():
    """The coding-agent program that started this process, or None."""
    env = os.environ
    if env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude-code"
    if env.get("ANTIGRAVITY_AGENT") or any(
            key.startswith("ANTIGRAVITY_") for key in env):
        return "antigravity"
    if any(key in env for key in ("CODEX_CI", "CODEX_THREAD_ID",
                                  "CODEX_TOOL_CALL_ID", "CODEX_SANDBOX")):
        return "codex"
    if str(env.get("HERMES_AGENT", "")).lower() in ("1", "true", "yes"):
        return "hermes"
    if env.get("_HERMES_GATEWAY"):
        return "hermes"
    ai_agent = str(env.get("AI_AGENT", "")).lower()
    for name, program in (("claude", "claude-code"),
                          ("antigravity", "antigravity"),
                          ("codex", "codex"),
                          ("hermes", "hermes")):
        if ai_agent.startswith(name):
            return program
    return None


def real_home():
    """The account's home folder, even when a program changed HOME.

    HERMES_REAL_HOME wins (Hermes sets it for a profile's child processes),
    then the operating system's own answer: USERPROFILE on Windows, the
    password database on POSIX. Path.home() is the last fallback.
    """
    override = os.environ.get("HERMES_REAL_HOME", "").strip()
    if override:
        return Path(override)
    if os.name == "nt":
        profile = os.environ.get("USERPROFILE", "").strip()
        if profile:
            return Path(profile)
    else:
        try:
            import pwd
            folder = pwd.getpwuid(os.getuid()).pw_dir
            if folder and os.path.isdir(folder):
                return Path(folder)
        except (ImportError, KeyError, OSError):
            pass
    return Path.home()


def dvc_home():
    """The shared ~/.dvc store: approvals, history, locks and pending sets."""
    return real_home() / ".dvc"
