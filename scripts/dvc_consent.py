"""Your standing approval, per repo and destination owner, to send files.

    python scripts/dvc_consent.py grant  [--workdir PATH] [--allow GLOB]...
                                         [--hermes-profile PATH | --base-url URL --model M]
                                         [--until 06:00 | 8h]
    python scripts/dvc_consent.py revoke [--workdir PATH] [--hermes-profile PATH | ...]
    python scripts/dvc_consent.py list

Grants live in ~/.dvc/consent/, never in a workdir. `grant` needs a person at
a terminal, and refuses when an agent program started it. The runner only
reads them. One approval covers the repo (and its git worktrees) for that
destination owner; another destination keeps its own approval. A grant holds
until you revoke it, until the destination it names changes, or until its
--until time passes (the computer's local time).
"""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import dvc_env  # noqa: E402
import dvc_hermes  # noqa: E402
import dvc_lock  # noqa: E402
import dvc_select  # noqa: E402

MAX_UNTIL_HOURS = 16
CONFIRM_WORD = "approve"
UNSET = "unset"


class NeedsConsent(Exception):
    """Nothing may be sent. The message says why, in plain words.

    ``can_approve`` is False when approving would not help. ``not_sent`` names
    withheld and left-out files for the run report when there are any.
    """

    def __init__(self, reason, can_approve=True, not_sent=None):
        super().__init__(reason)
        self.can_approve = can_approve
        self.not_sent = not_sent or {"withheld": [], "left_out": []}


# ---------- where grants live, and what a repo is ----------

def consent_dir():
    """~/.dvc/consent; the account's real home even if a program changed HOME."""
    return dvc_env.dvc_home() / "consent"


def _real(path):
    """A path as compared: links followed, and case folded on Windows."""
    return os.path.normcase(os.path.realpath(path))


def repo_path(workdir):
    """The real path of the repo a workdir belongs to.

    A linked git worktree belongs to its main repo. The main repo must list
    the worktree too, so a `.git` file alone cannot borrow an approval.
    """
    path = Path(os.path.realpath(workdir))
    pointer = path / ".git"
    try:
        if pointer.is_file():
            text = pointer.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                gitdir = (path / text[len("gitdir:"):].strip()).resolve()
                common = (gitdir / (gitdir / "commondir").read_text(
                    encoding="utf-8").strip()).resolve()
                listed = (gitdir / "gitdir").read_text(encoding="utf-8").strip()
                if (_real(gitdir.parent) == _real(common / "worktrees")
                        and _real(gitdir / listed) == _real(pointer)):
                    return str(common.parent if common.name == ".git" else common)
    except (OSError, ValueError):
        pass  # not a worktree we can read: the folder stands for itself
    return str(path)


def _owner(where):
    """Which destination owns an approval: the profile, or the service address."""
    if where["route"] == "hermes":
        return "hermes:" + _real(where["profile"])
    return "direct:" + where["base_url"].rstrip("/")


def _grant_file(workdir, where):
    """One grant file per repo AND destination owner: they never replace each other."""
    key = os.path.normcase(repo_path(workdir)) + "\n" + _owner(where)
    digest = hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest()
    return consent_dir() / f"{digest[:16]}.json"


def _read_grant(path):
    """A grant dict read and shape-checked from one file, or None."""
    try:
        grant = json.loads(Path(path).read_text(encoding="utf-8"))
        grant["destination"]["route"], grant["fingerprint"], grant["id"]
        grant["owner"], grant["repo"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return grant


def _grants_for(workdir):
    """Every grant for this workdir's repo, as (path, grant) pairs."""
    folder, work = _real(consent_dir()), _real(workdir)
    if folder == work or folder.startswith(work + os.sep):
        return []  # a build could have written it
    repo = os.path.normcase(repo_path(workdir))
    found = []
    for path in sorted(consent_dir().glob("*.json")):
        grant = _read_grant(path)
        if grant and os.path.normcase(grant["repo"]) == repo:
            found.append((path, grant))
    return found


def load_grant(workdir, where=None):
    """The grant for this workdir's repo and destination, or None.

    Without ``where``: the one matching grant if the repo has exactly one,
    else None (use ``_grants_for`` to list them).
    """
    folder, work = _real(consent_dir()), _real(workdir)
    if folder == work or folder.startswith(work + os.sep):
        return None  # a build could have written it
    if where is not None:
        grant = _read_grant(_grant_file(workdir, where))
        if grant is None:
            return None
        if (os.path.normcase(grant["repo"]) != os.path.normcase(repo_path(workdir))
                or grant.get("owner") != _owner(where)):
            return None
        return grant
    grants = [grant for _, grant in _grants_for(workdir)]
    return grants[0] if len(grants) == 1 else None


# ---------- destination ----------

def _model_name(entry):
    """One Hermes route setting as provider/model, or UNSET."""
    provider, model, base_url = (str(entry.get(key) or "").strip()
                                 for key in ("provider", "model", "base_url"))
    provider = "" if provider.lower() == "auto" else provider
    model = "" if model.lower() == "auto" else model
    if not (provider or model or base_url):
        return UNSET
    name = f"{provider or 'auto'}/{model or '(its default model)'}"
    return f"{name} at {base_url}" if base_url else name


def _main_model_name(entry):
    """The profile's own model setting as provider/model, or UNSET."""
    if not isinstance(entry, dict):
        return UNSET
    provider = str(entry.get("provider") or "").strip()
    model = str(entry.get("default") or entry.get("model") or "").strip()
    provider = "" if provider.lower() == "auto" else provider
    model = "" if model.lower() == "auto" else model
    if not (provider or model):
        return UNSET
    return f"{provider or 'auto'}/{model or '(its default model)'}"


def destination(cfg, workdir):
    """Where a review would go with this configuration.

    ``cfg`` is what dvc_goldfish._config() returns. Raises HermesReviewError
    when Hermes cannot say which reviewer model it is set to. With the
    reviewer slot unset the files go to the profile's own model, so that
    model is part of the destination the approval names.
    """
    if "hermes_profile" not in cfg:
        return {"route": "direct", "base_url": cfg["base_url"].rstrip("/"),
                "model": cfg["model"]}
    profile = Path(cfg["hermes_profile"])
    slot = dvc_hermes.config_value(profile, workdir, "auxiliary.dvc_reviewer")
    slot = slot if isinstance(slot, dict) else {}
    chain = slot.get("fallback_chain")
    where = {"route": "hermes", "profile": os.path.realpath(profile),
             "reviewer": _model_name(slot),
             "fallback_chain": [_model_name(entry) for entry in chain or []
                                if isinstance(entry, dict)]}
    if where["reviewer"] == UNSET:
        where["main"] = _main_model_name(
            dvc_hermes.config_value(profile, workdir, "model"))
    return where


def fingerprint(where):
    """A destination's identity; a change asks you again."""
    if where["route"] == "hermes":
        where = {**where, "profile": os.path.normcase(where["profile"])}
    return hashlib.sha256(
        json.dumps(where, sort_keys=True).encode("utf-8")).hexdigest()


def describe(where):
    """A destination in words."""
    if where["route"] == "direct":
        return f"{where['base_url']}, model {where['model']}"
    reviewer = where["reviewer"]
    if reviewer == UNSET:
        reviewer = "unset (the profile's own model)"
    text = f"Hermes profile {where['profile']}, reviewer {reviewer}"
    if where.get("main"):
        text += f", main model {where['main']}"
    if where["fallback_chain"]:
        text += ", fallback chain " + ", ".join(where["fallback_chain"])
    return text


def check(cfg, workdir):
    """The grant that covers this send. Raises NeedsConsent when none does.

    Keeps the destination in ``cfg``, so Hermes is asked once per run.
    One approval is per repo and destination owner: another program's grant
    for the same repo neither covers this destination nor is replaced by it.
    """
    if "destination" not in cfg:
        cfg["destination"] = destination(cfg, workdir)
    where = cfg["destination"]
    grant = load_grant(workdir, where)
    if grant is None:
        raise NeedsConsent(f"{repo_path(workdir)} has never been approved for "
                           f"{describe(where)} (or the approval was revoked)")
    if grant.get("until") and time.time() >= grant["until"]:
        raise NeedsConsent(f"the approval ended {local_time(grant['until'])}")
    approved = grant["destination"]
    if fingerprint(where) != grant["fingerprint"]:
        raise NeedsConsent(f"the destination changed: approved "
                           f"{describe(approved)}; now {describe(where)}")
    if where["route"] == "hermes" and grant.get("allow_fallback") is not True:
        raise NeedsConsent(
            "the approval does not allow fallback, and Hermes cannot be told "
            "not to fall back to another model")
    return grant


def audit(grant, run_id, round_name, where, files):
    """One line for one send, held whole under parallel writes. Raises OSError.

    No record, no send. Records which agent program started the run when known.
    """
    folder = consent_dir()
    folder.mkdir(parents=True, exist_ok=True)
    line = {"at": local_time(time.time()), "grant": grant["id"],
            "repo": grant["repo"], "run_id": run_id, "round": round_name,
            "destination": where, "program": dvc_env.agent_program(),
            "files": [{"path": entry["path"], "sha256": entry["sha256"]}
                      for entry in files]}
    payload = json.dumps(line, sort_keys=True) + "\n"
    with dvc_lock.FileLock(folder / "log.lock", blocking=True):
        with open(folder / "log", "a", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())


# ---------- the computer's local time ----------

def local_time(epoch):
    """A time as this computer shows it, in the computer's own zone."""
    moment = time.localtime(epoch)
    zone = time.strftime("%Z", moment).strip()
    return time.strftime("%Y-%m-%d %H:%M", moment) + (f" {zone}" if zone else "")


def parse_until(text, now=None):
    """``8h`` from now, or the next ``06:00`` in the computer's local time.

    At most 16 hours. Raises ValueError.
    """
    now = time.time() if now is None else now
    hours = re.fullmatch(r"(\d+(?:\.\d+)?)h", text)
    clock = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", text)
    if hours:
        until = now + float(hours.group(1)) * 3600
    elif clock:
        local = datetime.fromtimestamp(now)
        wanted = local.replace(hour=int(clock.group(1)),
                               minute=int(clock.group(2)), second=0, microsecond=0)
        if wanted <= local:
            wanted += timedelta(days=1)
        until = wanted.timestamp()
    else:
        raise ValueError("--until takes a local time (06:00) or hours (8h)")
    if not now < until <= now + MAX_UNTIL_HOURS * 3600:
        raise ValueError(f"--until must be within {MAX_UNTIL_HOURS} hours; "
                         "leave it out for an approval that stays")
    return int(until)


# ---------- commands ----------

def _at_a_terminal():
    """True when a person can be typing: stdin is a terminal or console."""
    if not sys.stdin or not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    # Windows calls its null device a terminal, so ask for a real console.
    import ctypes
    import msvcrt
    mode = ctypes.c_ulong()
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))


def _hermes_destination_notes(cfg, workdir):
    """What else a person should know about a Hermes destination."""
    profile = Path(cfg["hermes_profile"])
    main = dvc_hermes.config_value(profile, workdir, "model")
    if isinstance(main, dict):
        main = (f"{main.get('provider') or 'auto'}/"
                f"{main.get('default') or '?'}")
    others = dvc_hermes.config_value(profile, workdir, "fallback_providers")
    lines = [f"  The profile's own model is {main or 'not set'}.",
             "  If the reviewer model fails, Hermes may send the same files to "
             "the profile's own model or another fallback. DVC cannot turn "
             "that off. Changing the profile's fallback_providers does not ask "
             "you again."]
    if isinstance(others, list) and others:
        lines.append("  This profile's fallback_providers: " + ", ".join(
            _model_name(entry) for entry in others if isinstance(entry, dict)))
    return lines


def terms(repo, cfg, where, workdir, globs, until):
    """Exactly what approving means."""
    lines = [
        f"Approve unattended reviews for: {repo}",
        "(This covers the folder and its git worktrees.)",
        "",
        "Sent with every review:",
        "  the locked spec, spec.lock, the plan and build-log.txt",
        "  the text code files the build creates or changes, at most 50 files of "
        "100 KB each",
    ]
    if globs:
        lines.append("  and of those only files matching: " + ", ".join(globs))
    lines += [
        "  with --since REF, tracked files that differ from REF (committed or not)",
        "  with --include GLOB, new files git does not track, only when one of "
        "the patterns above matches the file",
        "Not sent: files the build did not touch, git-ignored files, links, "
        + ", ".join(dvc_select.DENIED_NAMES),
        "  and any file that looks like a secret. That check is a "
        "tripwire, not a guarantee.",
        "",
        "Sent to:",
        f"  {describe(where)}",
    ]
    if where["route"] == "hermes":
        lines += _hermes_destination_notes(cfg, workdir)
    lines += ["", "Lasts: " + (f"until {local_time(until)}" if until else
                               "until you revoke it or the destination changes")]
    return "\n".join(lines)


def save_grant(workdir, where, globs=(), until=None, allow_fallback=None):
    """Write the grant atomically. Only `grant`, after a person confirmed."""
    if allow_fallback is None:
        allow_fallback = where["route"] == "hermes"
    grant = {"id": os.urandom(6).hex(), "repo": repo_path(workdir),
             "owner": _owner(where),
             "destination": where, "fingerprint": fingerprint(where),
             "allow_fallback": allow_fallback, "allow": list(globs),
             "created": int(time.time()), "until": until}
    path = _grant_file(workdir, where)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(grant, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return grant


def _cfg_for_args(args):
    """The route a command's flags name: direct env, --hermes-profile, or _config."""
    import dvc_goldfish  # here, not at the top: it imports this module
    if args.hermes_profile:
        profile = Path(args.hermes_profile)
        if not (profile / "config.yaml").is_file():
            raise ValueError(f"--hermes-profile {args.hermes_profile!r} is not a "
                             "Hermes profile folder (no config.yaml)")
        return {"hermes_profile": os.path.realpath(profile),
                "model": "chosen by Hermes"}
    if args.base_url or args.model:  # naming either means the direct route
        return {"base_url": dvc_goldfish._validate_base_url(
                    args.base_url or os.environ.get(dvc_goldfish.BASE_ENV)
                    or dvc_goldfish.DEFAULT_BASE_URL),
                "model": args.model or os.environ.get(dvc_goldfish.MODEL_ENV)
                         or dvc_goldfish.DEFAULT_MODEL}
    return dvc_goldfish._config()


def _cmd_grant(args):
    import dvc_goldfish  # here, not at the top: it imports this module

    workdir = Path(args.workdir)
    if not workdir.is_dir():
        print(f"BLOCKED: {workdir} is not a folder", file=sys.stderr)
        return 2
    program = dvc_env.agent_program()
    if program:
        print(f"BLOCKED: approval is for a person. This was started by "
              f"{program}; agents must not approve. Run this yourself in a "
              "terminal.", file=sys.stderr)
        return 2
    if not _at_a_terminal():
        print("BLOCKED: approval needs a person typing at a terminal. Run this "
              "yourself; an agent or script cannot.", file=sys.stderr)
        return 2
    globs = [glob.replace("\\", "/") for glob in args.allow]
    try:
        until = parse_until(args.until) if args.until else None
        cfg = _cfg_for_args(args)
        where = destination(cfg, workdir)
        text = terms(repo_path(workdir), cfg, where, workdir, globs, until)
    except (ValueError, dvc_goldfish.DvcReviewError,
            dvc_hermes.HermesReviewError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(text, flush=True)
    try:
        answer = input(f"\nType {CONFIRM_WORD} to allow this: ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().lower() != CONFIRM_WORD:
        print("Not approved; nothing was saved.")
        return 1
    save_grant(workdir, where, globs, until)
    print(f"Approved. Revoke with: python \"{Path(__file__).resolve()}\" "
          f"revoke --workdir \"{repo_path(workdir)}\"")
    return 0


def _cmd_revoke(args):
    import dvc_goldfish  # here, not at the top: it imports this module
    workdir = Path(args.workdir)
    try:
        if args.hermes_profile or args.base_url or args.model:
            targets = [_grant_file(workdir,
                                   destination(_cfg_for_args(args), workdir))]
        else:
            found = _grants_for(workdir)
            if len(found) > 1:
                print(f"BLOCKED: {repo_path(workdir)} has {len(found)} approvals "
                      "(different destinations). Choose one with "
                      "--hermes-profile, --base-url or --model.", file=sys.stderr)
                return 2
            targets = [path for path, _ in found]
    except (ValueError, dvc_goldfish.DvcReviewError,
            dvc_hermes.HermesReviewError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    if not targets:
        print(f"no approval for {repo_path(workdir)}")
        return 1
    try:
        targets[0].unlink()
    except FileNotFoundError:
        print(f"no approval for {repo_path(workdir)}")
        return 1
    print(f"revoked: {repo_path(workdir)}")
    return 0


def _cmd_list(_args):
    rows = []
    for path in consent_dir().glob("*.json"):
        try:
            grant = json.loads(path.read_text(encoding="utf-8"))
            until = grant.get("until")
            ends = (local_time(until) + (" (ended)" if time.time() >= until else "")
                    if until else "no end")
            rows.append(
                f"{grant['repo']}\n  to: {describe(grant['destination'])}\n"
                + (f"  only: {', '.join(grant['allow'])}\n" if grant["allow"] else "")
                + f"  approved {local_time(grant['created'])}; {ends}")
        except (OSError, ValueError, KeyError, TypeError):
            rows.append(f"unreadable: {path}")
    print("\n".join(sorted(rows)) if rows else "no approvals")
    return 0


def main(argv=None):
    """The grant, revoke and list commands."""
    parser = argparse.ArgumentParser(
        description="Approve which repos unattended DVC reviews may send")
    commands = parser.add_subparsers(dest="cmd", required=True)
    grant_parser = commands.add_parser("grant", help="approve a repo")
    grant_parser.add_argument("--workdir", default=".")
    grant_parser.add_argument("--allow", action="append", default=[], metavar="GLOB",
                              help="send only files matching this pattern")
    grant_parser.add_argument("--until", help="end it: a local time (06:00), or 8h "
                                              f"(at most {MAX_UNTIL_HOURS} hours)")
    grant_parser.add_argument("--base-url", help="outside Hermes: the service")
    grant_parser.add_argument("--model", help="outside Hermes: the model")
    grant_parser.add_argument("--hermes-profile", metavar="PATH",
                              help="use this Hermes profile's reviewer")
    revoke_parser = commands.add_parser("revoke", help="take approval back")
    revoke_parser.add_argument("--workdir", default=".")
    revoke_parser.add_argument("--hermes-profile", metavar="PATH")
    revoke_parser.add_argument("--base-url")
    revoke_parser.add_argument("--model")
    commands.add_parser("list", help="show approvals")
    args = parser.parse_args(argv)
    return {"grant": _cmd_grant, "revoke": _cmd_revoke,
            "list": _cmd_list}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
