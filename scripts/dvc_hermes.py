"""Ask Hermes to make the reviewer's model call.

Used when this copy is installed as a Hermes plugin. Hermes picks the model from
its own settings (``auxiliary.dvc_reviewer``), holds the key and makes the call,
so any model that profile can use can review, and no key reaches this code.
``__init__.py`` holds the other end: the ``hermes dvc-review`` command.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPLY_MARK = "DVC-REVIEW "
# Longer than the 120 s one call gets, because Hermes may try a second model.
TIMEOUT_SECONDS = 600


class HermesReviewError(Exception):
    """Hermes gave no usable reply. The message says what to do."""


def installed_in():
    """The Hermes profile folder this copy is a plugin of, or None.

    Also looks at the path the running script was started by: when the plugin
    folder is a link, Python has already followed it in this file's own path.
    """
    scripts = Path(__file__).absolute().parent
    started = getattr(sys.modules.get("__main__"), "__file__", None)
    folders = [scripts]
    if started and Path(started).resolve().parent == scripts.resolve():
        folders.append(Path(started).absolute().parent)
    for folder in folders:
        plugin = folder.parent
        profile = plugin.parent.parent
        if plugin.parent.name == "plugins" and (profile / "config.yaml").is_file():
            return profile
    return None


def _main_folder(profile):
    """The main Hermes folder that a profile folder belongs to."""
    return profile.parent.parent if profile.parent.name == "profiles" else profile


def _is_inside(path, folder):
    """Whether path is in folder, as written or after following links."""
    return any(root == place or root in place.parents for root, place in (
        (Path(os.path.abspath(folder)), Path(os.path.abspath(path))),
        (Path(folder).resolve(), Path(path).resolve())))


def _safe_path_folders(workdir):
    """The PATH folders outside the work folder.

    A build could leave a fake program in one inside it, such as an active
    .venv/bin. Hermes gets this list too, because it runs git and others.
    """
    return [entry for entry in os.environ.get("PATH", "").split(os.pathsep)
            if os.path.isabs(entry) and not _is_inside(entry, workdir)]


def _find_hermes(profile, workdir):
    """Full path of the hermes program.

    Looks in the Hermes folder first, then PATH. Never uses one inside the
    work folder.
    """
    folders = [_main_folder(profile) / "bin"]
    folders += [Path(entry) for entry in _safe_path_folders(workdir)]
    names = ("hermes.exe", "hermes.cmd") if sys.platform == "win32" else ("hermes",)
    for folder in folders:
        for name in names:
            program = folder / name
            if (program.is_file() and os.access(program, os.X_OK)
                    and not _is_inside(program, workdir)):
                return str(program)
    raise HermesReviewError(
        "the hermes program was not found (one in the work folder is never used)")


def _child_env(main_folder, workdir):
    """What hermes is started with: these names only, so that no key or token
    in the caller's environment reaches it. Hermes reads its own from its
    folder."""
    if sys.platform == "win32":
        keep = ("SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE")
        env = {k: v for k, v in os.environ.items() if k in keep}
    else:
        keep = ("HOME", "LANG", "TMPDIR")
        env = {k: v for k, v in os.environ.items()
               if k in keep or k.startswith("LC_")}
    env["HERMES_HOME"] = str(main_folder)
    env["PATH"] = os.pathsep.join(_safe_path_folders(workdir))
    return env


def _run_hermes(profile, workdir, command, request=b""):
    """Run ``hermes <command>`` for a profile.

    Returns (what it printed, what it printed as errors, exit code).
    """
    program = _find_hermes(profile, workdir)
    main_folder = _main_folder(profile)
    # Named even for the main folder: `hermes profile use` changes the default.
    name = "default" if profile == main_folder else profile.name
    # An empty folder, so that nothing in the project can change how it starts.
    # Files, not pipes: on Windows, a program that never reads its input, or a
    # leftover child holding its output, could outlast the time limit.
    with tempfile.TemporaryDirectory(
            prefix="dvc-review-", ignore_cleanup_errors=True) as empty_folder, \
            tempfile.TemporaryFile() as asked, tempfile.TemporaryFile() as printed, \
            tempfile.TemporaryFile() as errors:
        asked.write(request)
        asked.seek(0)
        try:
            done = subprocess.run(
                [program, "-p", name, *command],
                stdin=asked, cwd=empty_folder,
                env=_child_env(main_folder, workdir),
                stdout=printed, stderr=errors,
                timeout=TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError) as exc:
            raise HermesReviewError(
                f"hermes {command[0]} did not finish ({type(exc).__name__})") from None
        texts = []
        for stream in (printed, errors):
            stream.seek(0)
            texts.append(stream.read().decode("utf-8", errors="replace"))
        return texts[0], texts[1], done.returncode


def config_value(profile, workdir, key):
    """One resolved Hermes setting, through ``hermes config get``; None if unset.

    Raises HermesReviewError when Hermes cannot say.
    """
    printed, errors, exit_code = _run_hermes(
        profile, workdir, ["config", "get", key, "--json"])
    if exit_code != 0 and "Config key not set" in errors + printed:
        return None
    lines = [line for line in printed.splitlines() if line.strip()]
    try:
        if exit_code != 0:
            raise ValueError
        return json.loads(lines[-1])
    except (ValueError, IndexError):
        raise HermesReviewError(
            f"hermes could not show the setting {key} (exit code {exit_code})"
        ) from None


def ask(profile, workdir, system, user):
    """One review of workdir. Returns (text, model, input_tokens, output_tokens).

    Raises HermesReviewError when Hermes cannot be run or gives no reply.
    """
    printed, _, exit_code = _run_hermes(
        profile, workdir, ["dvc-review"],
        json.dumps({"system": system, "user": user}).encode())
    replies = [line[len(REPLY_MARK):] for line in printed.splitlines()
               if line.startswith(REPLY_MARK)]
    if len(replies) != 1:
        raise HermesReviewError(
            "hermes dvc-review gave no reply; check that the "
            "disciplined-vibe-coding plugin is enabled in this profile")
    try:
        reply = json.loads(replies[0])
        if "error" in reply:
            raise HermesReviewError(
                f"the model call failed ({reply['error']}); check "
                "auxiliary.dvc_reviewer in the Hermes settings, and `hermes logs`")
        if exit_code != 0:
            raise HermesReviewError(
                f"hermes dvc-review ended with exit code {exit_code}")
        return (str(reply["text"] or ""), str(reply["model"]),
                int(reply["tokens_in"] or 0), int(reply["tokens_out"] or 0))
    except (ValueError, KeyError, TypeError) as exc:
        raise HermesReviewError(
            f"hermes dvc-review gave a broken reply ({type(exc).__name__})") from None
