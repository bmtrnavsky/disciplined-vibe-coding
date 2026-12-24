#!/usr/bin/env python3
"""Which model reviews the work: show it, change it, or follow Hermes.

The choice is saved once per computer: in the main Hermes folder when there is
one, so that every profile shares it, else in ``~/.dvc/reviewer.json``. It holds
the model, the address and where the key is kept, never the key itself.

Usage:
    python scripts/dvc_reviewer.py show
    python scripts/dvc_reviewer.py hermes [--profile NAME]
    python scripts/dvc_reviewer.py set --model MODEL [--provider NAME]
    python scripts/dvc_reviewer.py set --model MODEL --base-url URL --key-env NAME
    python scripts/dvc_reviewer.py reset

``hermes`` follows a Hermes profile: change the model there and DVC follows.
What wins: DVC_GOLDFISH_* environment variables, then this choice, then the
built-in default. Pick a model other than the one that builds, because a model
tends to miss the mistakes it makes.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

SETTINGS_ENV = "DVC_REVIEWER_SETTINGS"

# Hermes provider name -> (address, where Hermes keeps its key). Only services
# that speak the OpenAI chat format, which is the one the reviewer call uses.
PROVIDERS = {
    "opencode-go": ("https://opencode.ai/zen/go/v1", ("OPENCODE_GO_API_KEY",)),
    "opencode-zen": ("https://opencode.ai/zen/v1", ("OPENCODE_ZEN_API_KEY",)),
    "commandcode": ("https://api.commandcode.ai/provider/v1", ("COMMANDCODE_API_KEY",)),
    "openrouter": ("https://openrouter.ai/api/v1", ("OPENROUTER_API_KEY",)),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai",
               ("GOOGLE_API_KEY", "GEMINI_API_KEY")),
    "deepseek": ("https://api.deepseek.com/v1", ("DEEPSEEK_API_KEY",)),
    "xai": ("https://api.x.ai/v1", ("XAI_API_KEY",)),
    "nvidia": ("https://integrate.api.nvidia.com/v1", ("NVIDIA_API_KEY",)),
}


class ReviewerSettingsError(Exception):
    """The saved choice cannot be used. The message says what to do."""


# ---------- reading Hermes ----------

def hermes_root():
    """The main Hermes folder, also when running inside one of its profiles."""
    named = os.environ.get("HERMES_HOME", "").strip()
    if named:
        home = Path(named).expanduser()
    elif sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        home = Path(os.environ["LOCALAPPDATA"]) / "hermes"
    else:
        home = Path.home() / ".hermes"
    return home.parent.parent if home.parent.name == "profiles" else home


def _hermes_folder(profile):
    """The folder of a profile, or the main one. Refuses one without settings."""
    if profile and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", profile):
        raise ReviewerSettingsError(f"{profile!r} is not a Hermes profile name")
    folder = hermes_root()
    if profile and profile != "default":
        folder = folder / "profiles" / profile
    if not (folder / "config.yaml").is_file():
        raise ReviewerSettingsError(
            f"no Hermes settings at {folder}. If Hermes is somewhere else, set "
            "HERMES_HOME to its folder")
    return folder.resolve()


def _plain_value(text):
    """A simple YAML value: quotes and a trailing comment removed."""
    text = text.strip()
    if text[:1] in ("'", '"'):
        return text[1:].split(text[0], 1)[0]
    return re.split(r"\s+#", text, maxsplit=1)[0].strip()


def _model_block(config_text):
    """The `model:` part of a Hermes config.yaml, as a dict.

    Reads the shapes Hermes writes: a name, a {...} on one line, or indented
    lines. Python has no YAML reader of its own.
    """
    found = re.search(r"^model:[ \t]*(.*)\n((?:[ \t]+.*\n|[ \t]*\n|#.*\n)*)",
                      config_text + "\n", re.MULTILINE)
    if not found:
        return {}
    first, rest = _plain_value(found.group(1)), found.group(2)
    if first.startswith("{"):
        pairs = first.strip("{} ").split(",")
    elif first:
        return {"default": first}
    else:
        lines = [line for line in rest.splitlines()
                 if line.strip() and not line.lstrip().startswith("#")]
        depth = min((len(line) - len(line.lstrip()) for line in lines), default=0)
        pairs = [line for line in lines if len(line) - len(line.lstrip()) == depth]
    return {name.strip().strip("'\""): _plain_value(value) for name, _, value
            in (pair.partition(":") for pair in pairs)}


def _read_env_file(path):
    """NAME -> value from a .env file; empty when it cannot be read."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return {}
    return {match.group(1): _plain_value(match.group(2)) for match in
            re.finditer(r"^[ \t]*(?:export[ \t]+)?(\w+)[ \t]*=[ \t]*(.*)$",
                        text, re.MULTILINE)}


def read_key(key_env, key_file=None):
    """The API key: from its file when one is named, else the environment."""
    from_file = _read_env_file(key_file).get(key_env, "") if key_file else ""
    return from_file or os.environ.get(key_env, "")


def _provider(name):
    """(address, key names) of a provider. Refuses one DVC does not know."""
    if name not in PROVIDERS:
        raise ReviewerSettingsError(
            f"DVC does not know the provider {name or '(none)'!r}. Known: "
            f"{', '.join(sorted(PROVIDERS))}. For another one, use: set --model "
            "MODEL --base-url URL --key-env NAME")
    return PROVIDERS[name]


def _with_key_place(model, base_url, key_names, folder):
    """A full choice, naming the first key that exists, or else the first."""
    key_file = str(folder / ".env") if folder else None
    key_env = next((name for name in key_names if read_key(name, key_file)),
                   key_names[0])
    return {"model": model, "base_url": base_url, "key_env": key_env,
            "key_file": key_file}


def _from_hermes(folder):
    """The choice a Hermes folder makes right now."""
    folder = Path(folder)
    try:
        block = _model_block((folder / "config.yaml").read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ReviewerSettingsError(
            f"cannot read the Hermes settings at {folder} ({type(exc).__name__})"
        ) from None
    model, provider = block.get("default", ""), block.get("provider", "")
    if not model or "${" in model + provider + block.get("base_url", ""):
        raise ReviewerSettingsError(
            f"cannot tell which model {folder / 'config.yaml'} uses")
    if block.get("api_mode", "chat_completions") != "chat_completions":
        raise ReviewerSettingsError(
            f"{folder} uses the {block['api_mode']!r} format; the reviewer "
            "needs chat_completions")
    address, key_names = _provider(provider)
    return _with_key_place(model, block.get("base_url") or address, key_names, folder)


# ---------- the saved choice ----------

def settings_path():
    """Where the choice is saved.

    Hermes can give each profile a home folder of its own, so the home folder
    is not a place that all profiles share. The main Hermes folder is.
    """
    if os.environ.get(SETTINGS_ENV):
        return Path(os.environ[SETTINGS_ENV])
    if os.environ.get("HERMES_HOME", "").strip():
        return hermes_root() / "dvc-reviewer.json"
    return Path.home() / ".dvc" / "reviewer.json"


def load():
    """The saved choice, worked out now; None when nothing is saved.

    Raises ReviewerSettingsError rather than fall back to the default, which
    would send the work to a model the user did not choose.
    """
    path = settings_path()
    if not path.exists():
        return None
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if "hermes_folder" in saved:
            return _from_hermes(saved["hermes_folder"])
        return {"model": str(saved["model"]), "base_url": str(saved["base_url"]),
                "key_env": str(saved["key_env"]), "key_file": saved.get("key_file")}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReviewerSettingsError(
            f"cannot use {path} ({type(exc).__name__}); run "
            "`python scripts/dvc_reviewer.py reset`") from None


def _save(choice):
    """Write the choice; a broken write must not leave half a file."""
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + ".tmp")
    temp_path.write_text(json.dumps(choice, indent=2) + "\n", encoding="utf-8")
    os.replace(temp_path, path)


def _choice_from_flags(args):
    """What `set` should save.

    With only --model, the current service stays and just the model changes.
    """
    if args.base_url:
        if not args.key_env:
            raise ReviewerSettingsError("--base-url needs --key-env NAME, the "
                                        "variable that holds the key")
        return {"model": args.model, "base_url": args.base_url,
                "key_env": args.key_env, "key_file": args.key_file}
    if args.provider:
        address, key_names = _provider(args.provider)
        try:
            folder = _hermes_folder(args.profile)
        except ReviewerSettingsError:
            if args.profile:
                raise
            folder = None  # no Hermes here: the key comes from the environment
        return _with_key_place(args.model, address, key_names, folder)
    current = load()
    if current is None:
        raise ReviewerSettingsError("no service is chosen yet; add --provider "
                                    "NAME, or --base-url URL --key-env NAME")
    return {**current, "model": args.model}


def _show():
    """Print the reviewer in use. The key itself is never shown."""
    import dvc_goldfish  # here, because dvc_goldfish imports this file
    try:
        choice = dvc_goldfish.reviewer_in_use()
    except dvc_goldfish.DvcReviewError as exc:
        raise ReviewerSettingsError(str(exc)) from None
    place = choice["key_file"] or "the environment"
    has_key = bool(read_key(choice["key_env"], choice["key_file"]))
    print(f"reviewer: {choice['model']}")
    print(f"address:  {choice['base_url']}")
    print(f"key:      {choice['key_env']} in {place} "
          f"({'found' if has_key else 'NOT FOUND'})")
    print(f"set by:   {choice['source']}")


def main(argv=None):
    """Command line. Returns 0, or 2 with a reason when nothing was changed."""
    parser = argparse.ArgumentParser(description="Show or change the reviewer model")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="the reviewer in use")
    commands.add_parser("reset", help="go back to the built-in default")
    hermes = commands.add_parser("hermes", help="use the model a Hermes profile uses")
    hermes.add_argument("--profile", help="profile name (default: the main one)")
    change = commands.add_parser("set", help="choose a model")
    change.add_argument("--model", required=True)
    change.add_argument("--provider", help="one of: " + ", ".join(sorted(PROVIDERS)))
    change.add_argument("--profile", help="the Hermes profile whose key to use")
    change.add_argument("--base-url", help="address of another service")
    change.add_argument("--key-env", help="name of the variable that holds the key")
    change.add_argument("--key-file", help="a .env file that holds it")
    args = parser.parse_args(argv)
    try:
        if args.command == "hermes":
            folder = _hermes_folder(args.profile)
            _from_hermes(folder)  # refuse now, not in the middle of a run
            _save({"hermes_folder": str(folder)})
        elif args.command == "set":
            _save(_choice_from_flags(args))
        elif args.command == "reset":
            settings_path().unlink(missing_ok=True)
        _show()
    except ReviewerSettingsError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
