"""Your standing approval, per repo and destination owner, to send files.

    python scripts/dvc_consent.py grant  [--workdir PATH] [--allow GLOB]...
                                         [--hermes-profile PATH | --base-url URL --model M]
                                         [--until 06:00 | 8h]
    python scripts/dvc_consent.py request [--workdir PATH] [--allow GLOB]...
                                         [--hermes-profile PATH | --base-url URL --model M]
    python scripts/dvc_consent.py revoke [--workdir PATH] [--hermes-profile PATH | ...]
    python scripts/dvc_consent.py list

Grants live in ~/.dvc/consent/, never in a workdir. `grant` needs a person at
a terminal, and refuses when an agent program started it. `request` writes
only `~/.dvc/consent/pending/<id>.json` (never a grant), exits 4 NEEDS CONSENT,
and an approved phone card or desktop prompt finishes the approval. The runner
only reads grants. One approval covers the repo (and its git worktrees) for
that destination owner; another destination keeps its own approval. A grant
holds until you revoke it, until the destination it names changes, or until its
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
REQUEST_FORMAT = "dvc-consent-request-v1"
CARD_PREFIX = "dvcconsent"
REQUEST_ID_RE = re.compile(r"^[0-9a-f]{16}$")
BATCH_ID_RE = re.compile(r"^[0-9a-f]{12}$")
GRANT_ID_RE = re.compile(r"^[0-9a-f]{12}$")
CARD_WAIT_SECONDS = 12
HERMES_UNAVAILABLE_TEXT = "Hermes didn't answer, tap again."


class NeedsConsent(Exception):
    """Nothing may be sent. The message says why, in plain words.

    ``can_approve`` is False when approving would not help. ``not_sent`` names
    withheld and left-out files for the run report when there are any.
    """

    def __init__(self, reason, can_approve=True, not_sent=None):
        super().__init__(reason)
        self.can_approve = can_approve
        self.not_sent = not_sent or {"withheld": [], "left_out": []}


class RequestRefused(Exception):
    """An approval request cannot be answered: unknown, used, or stale."""


class LookupUnavailable(Exception):
    """Hermes settings could not be read; the request stays waiting."""


# ---------- where grants live, and what a repo is ----------

def consent_dir():
    """~/.dvc/consent; the account's real home even if a program changed HOME."""
    return dvc_env.dvc_home() / "consent"


def pending_dir():
    return consent_dir() / "pending"


def used_dir():
    return consent_dir() / "used"


def batches_dir():
    return consent_dir() / "batches"


def new_request_id():
    return os.urandom(8).hex()


def _atomic_json(path, data):
    """Write one JSON file atomically: temp file, fsync, then replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return data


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


def _config_value(profile, workdir, key, cache=None):
    """One profile setting, optionally reused within one card build."""
    if cache is None:
        return dvc_hermes.config_value(profile, workdir, key)
    cache_key = (os.path.normcase(os.path.realpath(profile)), key)
    if cache_key not in cache:
        cache[cache_key] = dvc_hermes.config_value(profile, workdir, key)
    return cache[cache_key]


def destination(cfg, workdir, cache=None):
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
    slot = _config_value(profile, workdir, "auxiliary.dvc_reviewer", cache)
    slot = slot if isinstance(slot, dict) else {}
    chain = slot.get("fallback_chain")
    where = {"route": "hermes", "profile": os.path.realpath(profile),
             "reviewer": _model_name(slot),
             "fallback_chain": [_model_name(entry) for entry in chain or []
                                if isinstance(entry, dict)]}
    if where["reviewer"] == UNSET:
        where["main"] = _main_model_name(
            _config_value(profile, workdir, "model", cache))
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


def _hermes_destination_notes(cfg, workdir, cache=None):
    """What else a person should know about a Hermes destination."""
    profile = Path(cfg["hermes_profile"])
    main = _config_value(profile, workdir, "model", cache)
    if isinstance(main, dict):
        main = (f"{main.get('provider') or 'auto'}/"
                f"{main.get('default') or '?'}")
    others = _config_value(profile, workdir, "fallback_providers", cache)
    lines = [f"  The profile's own model is {main or 'not set'}.",
             "  If the reviewer model fails, Hermes may send the same files to "
             "the profile's own model or another fallback. DVC cannot turn "
             "that off. Changing the profile's fallback_providers does not ask "
             "you again."]
    if isinstance(others, list) and others:
        lines.append("  This profile's fallback_providers: " + ", ".join(
            _model_name(entry) for entry in others if isinstance(entry, dict)))
    return lines


def terms(repo, cfg, where, workdir, globs, until, cache=None):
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
        lines += _hermes_destination_notes(cfg, workdir, cache)
    lines += ["", "Lasts: " + (f"until {local_time(until)}" if until else
                               "until you revoke it or the destination changes")]
    return "\n".join(lines)


def save_grant(workdir, where, globs=(), until=None, allow_fallback=None):
    """Write the grant atomically. Only `grant`, phone card approval, or desktop
    approval, each after a person confirmed."""
    if allow_fallback is None:
        allow_fallback = where["route"] == "hermes"
    grant = {"id": os.urandom(6).hex(), "repo": repo_path(workdir),
             "owner": _owner(where),
             "destination": where, "fingerprint": fingerprint(where),
             "allow_fallback": allow_fallback, "allow": list(globs),
             "created": int(time.time()), "until": until}
    _atomic_json(_grant_file(workdir, where), grant)
    return grant


# ---------- approval requests, phone cards and desktop ----------

def request_id_valid(value):
    """Only a 16-character lowercase hex request id is a request id."""
    return isinstance(value, str) and REQUEST_ID_RE.fullmatch(value) is not None


def _minimal_cfg(cfg):
    """The route flags approval needs to recompute the destination later."""
    if "hermes_profile" in cfg:
        return {"hermes_profile": cfg["hermes_profile"]}
    return {"base_url": cfg["base_url"], "model": cfg["model"]}


def write_request(workdir, cfg, where, globs, program):
    """Write pending/<id>.json only; never a grant."""
    workdir = Path(workdir)
    repo = repo_path(workdir)
    globs = list(globs)
    request = {
        "format": REQUEST_FORMAT,
        "id": new_request_id(),
        "created": int(time.time()),
        "repo": repo,
        "workdir": os.path.realpath(workdir),
        "cfg": _minimal_cfg(cfg),
        "owner": _owner(where),
        "destination": where,
        "fingerprint": fingerprint(where),
        "allow": globs,
        "terms": terms(repo, cfg, where, workdir, globs, None),
        "requested_by": program,
    }
    _atomic_json(pending_dir() / f"{request['id']}.json", request)
    return request


def _read_request(path):
    """A valid pending request read from one file, or None."""
    try:
        request = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(request, dict) or request.get("format") != REQUEST_FORMAT:
        return None
    if not request_id_valid(request.get("id")):
        return None
    for key in ("repo", "workdir", "terms", "fingerprint"):
        if not isinstance(request.get(key), str) or not request[key]:
            return None
    if not re.fullmatch(r"[0-9a-f]{64}", request["fingerprint"]):
        return None
    cfg = request.get("cfg")
    if not isinstance(cfg, dict):
        return None
    if "hermes_profile" in cfg:
        if not isinstance(cfg["hermes_profile"], str) or not cfg["hermes_profile"]:
            return None
    elif not all(isinstance(cfg.get(key), str) and cfg.get(key)
                 for key in ("base_url", "model")):
        return None
    if not isinstance(request.get("allow"), list):
        return None
    if not isinstance(request.get("destination"), dict):
        return None
    if not isinstance(request.get("owner"), str):
        return None
    return request


def open_requests():
    """Every pending request, oldest first; temp files are ignored."""
    folder = pending_dir()
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.json")):
        if path.name.endswith(".tmp"):
            continue
        request = _read_request(path)
        if request is None or path.stem != request["id"]:
            continue
        found.append(request)
    found.sort(key=lambda item: (item.get("created", 0), item["id"]))
    return found


def find_open_request(repo, where, allow=()):
    """Return the newest waiting request matching repo, destination, and allow patterns, or None."""
    target_fingerprint = fingerprint(where)
    repo_key = os.path.normcase(repo)
    target_allow = normalize_allow(allow)
    matches = [
        item for item in open_requests()
        if os.path.normcase(item.get("repo", "")) == repo_key
        and item.get("fingerprint") == target_fingerprint
        and normalize_allow(item.get("allow", [])) == target_allow
    ]
    return matches[-1] if matches else None


def _request_lock():
    return dvc_lock.FileLock(consent_dir() / "requests.lock", blocking=True)


def _load_pending(request_id):
    """The pending request for one id, or raise RequestRefused."""
    used_path = used_dir() / f"{request_id}.json"
    pending_path = pending_dir() / f"{request_id}.json"
    if used_path.exists() or not pending_path.is_file():
        raise RequestRefused("This request was already answered or is unknown.")
    request = _read_request(pending_path)
    if request is None or request["id"] != request_id:
        raise RequestRefused("This request was already answered or is unknown.")
    return request, pending_path, used_path


def _read_destination(cfg, workdir, cache=None):
    """Compute destination or raise LookupUnavailable when Hermes cannot answer."""
    try:
        if cache is None:
            return destination(cfg, workdir)
        return destination(cfg, workdir, cache)
    except (dvc_hermes.HermesReviewError, OSError) as exc:
        raise LookupUnavailable(HERMES_UNAVAILABLE_TEXT) from exc


def normalize_allow(globs):
    """Normalized, deduplicated, sorted list of --allow glob patterns."""
    return sorted({str(glob).replace("\\", "/") for glob in (globs or [])
                   if isinstance(glob, str) and glob})


def combine_allow(allow_lists):
    """Effective --allow list for a group of requests.

    An empty list means unrestricted (all changed build files). If any member
    is unrestricted, the group's effective list is unrestricted ([]); otherwise
    it is the sorted union of every member's normalized patterns.
    """
    normalized = [normalize_allow(items) for items in allow_lists]
    if not normalized or any(not items for items in normalized):
        return []
    return sorted({pattern for items in normalized for pattern in items})


def _mark_stale(request, pending_path, used_path, *, actor, via, reason):
    """Record a request as stale and remove its pending file."""
    used = dict(request, used={
        "at": int(time.time()), "by": actor, "via": via,
        "outcome": "stale", "grant": None})
    _atomic_json(used_path, used)
    pending_path.unlink(missing_ok=True)
    record_event("stale", request=request["id"], repo=request["repo"],
                 by=actor, via=via, reason=reason)
    return used


def discard_stale(request_id, *, actor="gateway", via="telegram",
                  reason="the destination changed"):
    """Mark one pending request stale under the lock if it still exists."""
    if not request_id_valid(request_id):
        return None
    with _request_lock():
        used_path = used_dir() / f"{request_id}.json"
        pending_path = pending_dir() / f"{request_id}.json"
        if used_path.exists() or not pending_path.is_file():
            return None
        request = _read_request(pending_path)
        if request is None or request["id"] != request_id:
            return None
        return _mark_stale(request, pending_path, used_path,
                           actor=actor, via=via, reason=reason)


def approve_request(request_id, *, actor, via, workdir_override=None):
    """Approve one pending request under the lock; returns the grant.

    Saves the grant BEFORE writing the used record or removing the pending
    file, so a crash never drops a request without leaving either a grant or
    a pending file.
    """
    if not request_id_valid(request_id):
        raise RequestRefused("This request was already answered or is unknown.")
    with _request_lock():
        request, pending_path, used_path = _load_pending(request_id)
        effective_workdir = workdir_override or request["workdir"]
        real_repo = repo_path(effective_workdir)
        if os.path.normcase(real_repo) != os.path.normcase(request["repo"]):
            _mark_stale(request, pending_path, used_path,
                        actor=actor, via=via, reason="the folder changed")
            raise RequestRefused("the folder changed; run request again")
        where = _read_destination(request["cfg"], effective_workdir)
        if fingerprint(where) != request["fingerprint"]:
            _mark_stale(request, pending_path, used_path,
                        actor=actor, via=via, reason="the destination changed")
            raise RequestRefused("the destination changed; run request again")
        grant = save_grant(effective_workdir, where,
                           normalize_allow(request["allow"]), until=None)
        used = dict(request, used={
            "at": int(time.time()), "by": actor, "via": via,
            "outcome": "approved", "grant": grant["id"]})
        _atomic_json(used_path, used)
        pending_path.unlink(missing_ok=True)
        record_event("approved", request=request_id, grant=grant["id"],
                     repo=grant["repo"], by=actor, via=via)
        return grant


def deny_request(request_id, *, actor, via):
    """Deny one pending request; no grant is written."""
    if not request_id_valid(request_id):
        raise RequestRefused("This request was already answered or is unknown.")
    with _request_lock():
        request, pending_path, used_path = _load_pending(request_id)
        used = dict(request, used={
            "at": int(time.time()), "by": actor, "via": via,
            "outcome": "denied", "grant": None})
        _atomic_json(used_path, used)
        pending_path.unlink(missing_ok=True)
        record_event("denied", request=request_id, repo=request["repo"],
                     by=actor, via=via)
        return used


def approve_group(group, *, actor, via, cache=None):
    """Approve every still-valid request in one batch group; one grant.

    Recomputes the real folder, destination and combined --allow patterns from
    each pending request and refuses (marking them stale) if anything differs
    from the group snapshot shown on the card. A tap passes one cache so each
    profile setting is read once across the requests in that tap.
    """
    # Long because: one locked transaction checks every request, aborts on
    # transient outages without marking stale, saves one grant, then marks used.
    refused, claimed = [], []
    expected_repo = str(group.get("repo") or "")
    expected_fp = group.get("fingerprint")
    has_expected_allow = "allow" in group
    expected_allow = normalize_allow(group.get("allow")) if has_expected_allow else None
    with _request_lock():
        for request_id in group.get("request_ids") or []:
            if not request_id_valid(request_id):
                refused.append({"request": str(request_id),
                                "reason": "This request was already answered or is unknown."})
                continue
            used_path = used_dir() / f"{request_id}.json"
            pending_path = pending_dir() / f"{request_id}.json"
            if used_path.exists() or not pending_path.is_file():
                refused.append({"request": request_id,
                                "reason": "This request was already answered or is unknown."})
                continue
            request = _read_request(pending_path)
            if request is None or request["id"] != request_id:
                refused.append({"request": request_id,
                                "reason": "This request was already answered or is unknown."})
                continue
            real_repo = repo_path(request["workdir"])
            if expected_repo and os.path.normcase(real_repo) != os.path.normcase(expected_repo):
                _mark_stale(request, pending_path, used_path,
                            actor=actor, via=via, reason="the folder changed")
                refused.append({"request": request_id,
                                "reason": "the folder changed; run request again"})
                continue
            try:
                where = _read_destination(request["cfg"], request["workdir"], cache)
            except LookupUnavailable:
                refused.append({"request": request_id,
                                "reason": HERMES_UNAVAILABLE_TEXT,
                                "transient": True})
                return {"grant": None, "refused": refused, "transient": True}
            if (fingerprint(where) != request["fingerprint"]
                    or request["fingerprint"] != expected_fp):
                _mark_stale(request, pending_path, used_path,
                            actor=actor, via=via, reason="the destination changed")
                refused.append({"request": request_id,
                                "reason": "the destination changed; run request again"})
                continue
            claimed.append((request, real_repo, where, used_path, pending_path))
        if not claimed:
            return {"grant": None, "refused": refused}
        actual_allow = combine_allow([item[0].get("allow", []) for item in claimed])
        if not has_expected_allow or actual_allow != expected_allow:
            for request, _real_repo, _where, used_path, pending_path in claimed:
                _mark_stale(request, pending_path, used_path,
                            actor=actor, via=via, reason="the patterns changed")
                refused.append({"request": request["id"],
                                "reason": "the patterns changed; run request again"})
            return {"grant": None, "refused": refused}
        newest, _newest_repo, newest_where, _, _ = max(
            claimed, key=lambda item: (item[0].get("created", 0), item[0]["id"]))
        grant = save_grant(newest["workdir"], newest_where,
                           actual_allow, until=None)
        for request, _real_repo, _where, used_path, pending_path in claimed:
            used = dict(request, used={
                "at": int(time.time()), "by": actor, "via": via,
                "outcome": "approved", "grant": grant["id"]})
            _atomic_json(used_path, used)
            pending_path.unlink(missing_ok=True)
            record_event("approved", request=request["id"], grant=grant["id"],
                         repo=grant["repo"], by=actor, via=via)
        return {"grant": grant, "refused": refused}

def deny_group(group, *, actor, via):
    """Deny every pending request in one batch group."""
    denied, refused = [], []
    with _request_lock():
        for request_id in group.get("request_ids") or []:
            if not request_id_valid(request_id):
                refused.append({"request": str(request_id),
                                "reason": "This request was already answered or is unknown."})
                continue
            used_path = used_dir() / f"{request_id}.json"
            pending_path = pending_dir() / f"{request_id}.json"
            if used_path.exists() or not pending_path.is_file():
                refused.append({"request": request_id,
                                "reason": "This request was already answered or is unknown."})
                continue
            request = _read_request(pending_path)
            if request is None or request["id"] != request_id:
                refused.append({"request": request_id,
                                "reason": "This request was already answered or is unknown."})
                continue
            used = dict(request, used={
                "at": int(time.time()), "by": actor, "via": via,
                "outcome": "denied", "grant": None})
            _atomic_json(used_path, used)
            pending_path.unlink(missing_ok=True)
            record_event("denied", request=request_id, repo=request["repo"],
                         by=actor, via=via)
            denied.append(request_id)
    return {"denied": denied, "refused": refused}


def revoke_grant_by_id(grant_id, *, actor, via):
    """Remove the grant with this 12-hex id. True if removed, False if gone."""
    if not isinstance(grant_id, str) or not GRANT_ID_RE.fullmatch(grant_id):
        return False
    with _request_lock():
        for path in sorted(consent_dir().glob("*.json")):
            grant = _read_grant(path)
            if grant and grant.get("id") == grant_id:
                try:
                    path.unlink()
                except FileNotFoundError:
                    return False
                record_event("revoked", grant=grant_id, repo=grant["repo"],
                             by=actor, via=via)
                return True
    return False


def list_grants_text():
    """Approvals in words, for /consents and the desktop page."""
    rows = []
    for path in sorted(consent_dir().glob("*.json")):
        try:
            grant = json.loads(path.read_text(encoding="utf-8"))
            until = grant.get("until")
            ends = (local_time(until) + (" (ended)" if time.time() >= until else "")
                    if until else "no end")
            row = (f"{grant['repo']}\n  to: {describe(grant['destination'])}\n"
                   + (f"  only: {', '.join(grant['allow'])}\n" if grant["allow"] else "")
                   + f"  approved {local_time(grant['created'])}; {ends}\n"
                   + f"  revoke: /consents revoke {grant['id']}")
            rows.append(row)
        except (OSError, ValueError, KeyError, TypeError):
            rows.append(f"unreadable: {path}")
    return "\n".join(sorted(rows)) if rows else "no approvals"


def pending_text():
    """Waiting requests in words."""
    requests = open_requests()
    if not requests:
        return ""
    lines = ["waiting for approval:"]
    for request in requests:
        lines.append(f"  {request['repo']}\n"
                     f"    to: {describe(request['destination'])}\n"
                     f"    requested {local_time(request['created'])}; "
                     f"request {request['id']}")
    return "\n".join(lines)


def record_event(kind, **fields):
    """Append one whole JSON line to consent/events.log under a lock."""
    folder = consent_dir()
    folder.mkdir(parents=True, exist_ok=True)
    event = {"at": int(time.time()), "kind": kind, **fields}
    payload = json.dumps(event, sort_keys=True) + "\n"
    with dvc_lock.FileLock(folder / "events.lock", blocking=True):
        with open(folder / "events.log", "a", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    return event


def adapter_status():
    """The adapter's last status file, or None."""
    try:
        status = json.loads((consent_dir() / "adapter-status.json")
                            .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return status if isinstance(status, dict) else None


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
    """Interactively grant repo approval after refusing agent-started or non-terminal runs."""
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


def reviewer_model_text(where):
    """Short reviewer model label from a destination dictionary."""
    if where["route"] == "direct":
        return str(where["model"])
    reviewer = where["reviewer"]
    if reviewer != UNSET:
        return str(reviewer)
    return f"{where.get('main') or UNSET} (profile default)"


def grant_command(workdir, cfg, globs=(), hermes_profile=None):
    """The exact terminal grant command for this workdir, route, and patterns."""
    scripts = Path(__file__).resolve().parent
    parts = [f'python "{scripts / "dvc_consent.py"}" grant '
             f'--workdir "{Path(workdir).resolve()}"']
    for glob in globs:
        parts.append(f'--allow "{glob}"')
    if hermes_profile:
        parts.append(f'--hermes-profile "{hermes_profile}"')
    elif "hermes_profile" not in cfg:
        parts.append(f'--base-url "{cfg["base_url"]}" --model "{cfg["model"]}"')
    return " ".join(parts)


def card_sent_for_request(request_id):
    """True when events.log records a card_sent event containing request_id."""
    if not request_id_valid(request_id):
        return False
    events_path = consent_dir() / "events.log"
    if not events_path.is_file():
        return False
    try:
        lines = events_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if (isinstance(event, dict)
                and event.get("kind") == "card_sent"
                and request_id in (event.get("request_ids") or ())):
            return True
    return False


def wait_for_card_sent(request_id, timeout=None, poll_interval=0.2):
    """Wait briefly for a card_sent event covering request_id when adapter is up."""
    if not request_id_valid(request_id):
        return False
    if card_sent_for_request(request_id):
        return True
    status = adapter_status()
    if status is None or status.get("available") is not True:
        return False
    budget = CARD_WAIT_SECONDS if timeout is None else max(0.0, float(timeout))
    if budget <= 0:
        return False
    deadline = time.monotonic() + budget
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        time.sleep(min(poll_interval, max(0.0, remaining)))
        if card_sent_for_request(request_id):
            return True
    return False


def approval_message(repo, where, grant_cmd, *, request_id=None,
                     review_cmd=None, wait_seconds=None,
                     consents_available=None):
    """Build the shared waiting-for-consent block with truthful card status."""
    status = adapter_status()
    card_was_sent = (wait_for_card_sent(request_id, timeout=wait_seconds)
                     if request_id else False)
    if consents_available is None:
        consents_available = dvc_hermes.installed_in() is not None
    lines = ["STOP: NEEDS CONSENT — waiting for approval."]
    if request_id:
        lines.append(f"Request: {request_id}")
    lines.append(f"Repo: {repo}")
    lines.append(f"Reviewer model: {reviewer_model_text(where)}")
    if status is not None and status.get("available") is False:
        reason = status.get("reason") or "the Hermes gateway did not attach"
        lines.append(f"Warning: phone approval is not available ({reason}); "
                     "the terminal grant below still works.")
    if card_was_sent:
        lines.append(f"Tap Approve in Telegram, or run this yourself in a terminal: {grant_cmd}")
    else:
        lines.append(f"Run this yourself in a terminal: {grant_cmd}")
    if review_cmd:
        lines.append(f"Then review the saved work: {review_cmd}")
    if consents_available:
        lines.append("Or run /consents in Hermes chat to review and approve or deny.")
    return "\n".join(lines)


def _grant_command(args, cfg, workdir, globs):
    """Compatibility wrapper around grant_command for parsed CLI arguments."""
    return grant_command(workdir, cfg, globs,
                         hermes_profile=getattr(args, "hermes_profile", None))


def _cmd_request(args):
    """Create or reuse a pending approval request and print the shared approval block."""
    import dvc_goldfish  # here, not at the top: it imports this module

    workdir = Path(args.workdir)
    if not workdir.is_dir():
        print(f"BLOCKED: {workdir} is not a folder", file=sys.stderr)
        return 2
    globs = [glob.replace("\\", "/") for glob in args.allow]
    try:
        cfg = _cfg_for_args(args)
        where = destination(cfg, workdir)
        repo = repo_path(workdir)
        text = terms(repo, cfg, where, workdir, globs, None)
    except (ValueError, dvc_goldfish.DvcReviewError,
            dvc_hermes.HermesReviewError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    try:
        check(dict(cfg), workdir)
        already = True
    except NeedsConsent:
        already = False
    if already:
        print(f"Already approved for {repo}: {describe(where)}", flush=True)
        return 0
    with _request_lock():
        request = find_open_request(repo, where, normalize_allow(globs))
        reused = request is not None
        if request is None:
            request = write_request(workdir, cfg, where, globs, dvc_env.agent_program())
    print(text, flush=True)
    print("", flush=True)
    if reused:
        print(f"Request {request['id']} is already waiting for approval.", flush=True)
    else:
        print(f"Request {request['id']} is waiting for approval.", flush=True)
    approve = _grant_command(args, cfg, workdir, globs)
    print(approval_message(repo, where, approve, request_id=request["id"]),
          flush=True)
    return 4


def _cmd_revoke(args):
    """Revoke one repo approval, refusing if multiple destinations match without flags."""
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
    """Print stored approvals, flagging ended or unreadable grant files."""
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
    request_parser = commands.add_parser(
        "request", help="ask a person to approve this repo")
    request_parser.add_argument("--workdir", default=".")
    request_parser.add_argument("--allow", action="append", default=[], metavar="GLOB",
                                help="send only files matching this pattern")
    request_parser.add_argument("--base-url", help="outside Hermes: the service")
    request_parser.add_argument("--model", help="outside Hermes: the model")
    request_parser.add_argument("--hermes-profile", metavar="PATH",
                                help="use this Hermes profile's reviewer")
    revoke_parser = commands.add_parser("revoke", help="take approval back")
    revoke_parser.add_argument("--workdir", default=".")
    revoke_parser.add_argument("--hermes-profile", metavar="PATH")
    revoke_parser.add_argument("--base-url")
    revoke_parser.add_argument("--model")
    commands.add_parser("list", help="show approvals")
    args = parser.parse_args(argv)
    return {"grant": _cmd_grant, "request": _cmd_request, "revoke": _cmd_revoke,
            "list": _cmd_list}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
