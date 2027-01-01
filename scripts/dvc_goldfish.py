"""Blind goldfish review loop for the autonomous DVC run.

Contract (Brad's stop rules):

- After Build, the reviewer assembles a hash-locked packet: the locked
  to-spec, the lock (or lock-pending state), the plans, the review set,
  and the build output. Sees only the packet files. Fixed file set, nothing
  else. No teardown scratch notes, no elephant responses, no chat history,
  no memory, no RAG.
- Goldfish reviews with ONE model call per round, made outside any agent
  loop: system prompt = the packet template filled with only the stage
  and that one round, user message = the packet inlined as delimited
  files, ``tools`` empty. A round's reviewer never sees another round's
  verdict, so rounds cannot collude on a pass. It cannot amend anything,
  cannot run anything, and cannot approve: there is no approve verdict.
  A PASS verdict on every round is the only way the loop passes.
- A caller that can rework the files passes `elephant_respond`: it gets
  the objections, then review restarts from the top round, because rework
  can break earlier passes. The unattended runner (dvc_run.py) reworks
  nothing, so it passes None and rule 0 applies.

Stop rules:

0. First-fail rule -- with nobody to rework the files, the first FAIL ends
   the run. Asking again about the same files could only turn a FAIL into a
   PASS by luck. Both rounds are still asked, so every objection is kept.
   Rules 1 and 2 apply only when a caller reworks the files.
1. Same-round rule (Brad's number: 2) -- two CONSECUTIVE failures on one
   round stop the run. Only the first round that failed in the latest pass
   is tested; a later round that failed twice can end as total-cap.
   Consecutive, not cumulative: a pass resets the
   round, because fail-then-fix-then-break-again is regression, not
   guessing. (A cumulative reading would make rule 2 dead math: with 2
   rounds any 3rd failure must repeat a round, so a total cap could never
   fire on its own.)
2. Total failure cap = number of rounds + 1 (micro-spec: 3). A converging
   run fails each round at most once on first sight; the (R+1)-th failure
   proves cleared ground broke again -- global thrash, not convergence.

On any stop the run reports FAILURE: the round that could not pass,
the objections verbatim, and what the elephant tried. No partial success,
no spec loosening, no advance past Teardown.

Count keying: failure counts live in
``.pipeline/goldfish.json``, per round, for the one run named in it
(each run starts the file afresh). The spec hash is
recorded on every verdict for audit but NEVER used as a key, so a mid-run
amendment + re-lock cannot reset the count.

Fail closed: an oversize packet, a missing spec, a swapped packet file,
or an unreachable provider stops the run as FAILURE (rule
``review-error``) -- never as a silent pass.

Test stub: ``DVC_GOLDFISH_STUB`` (comma-separated F/P verdicts, one token
per review round in round order; a semicolon starts the next iteration's
script, so ``F,F;P,P`` fails both rounds once then passes both; rounds the
script does not cover, and iterations past the last script, repeat PASS and
the last script respectively) is honored only when the run was
started with the explicit ``--test-mode`` CLI flag AND ``DVC_TEST_MODE=1``
— an inherited env var alone never switches the gate off. Every stubbed
verdict is marked STUB on screen, in goldfish.json, in the call record,
and in the report.
"""

import argparse
import hashlib
import ipaddress
import json
import os
import random
import re
import socket
import ssl
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import dvc_consent  # noqa: E402
import dvc_hermes  # noqa: E402
import dvc_report  # noqa: E402
import dvc_select  # noqa: E402
from dvc_report import _short_hash  # noqa: E402

ROUNDS = ("consequence", "alternatives")

# Brad's number: two straight failures on one round, no third attempt.
SAME_ROUND_LIMIT = 2
# Backstop for genuinely new failures on every round: R rounds can fail at
# most once each on first sight in a converging run, so failure R+1 means
# cleared ground failed again.
TOTAL_FAILURE_CAP = len(ROUNDS) + 1

STATE_REL = ".pipeline/goldfish.json"
PACKETS_REL = ".pipeline/packets"
REVIEWS_REL = ".pipeline/reviews/goldfish"

FORMAT_PACKET = "dvc-packet-v1"
FORMAT_CALL = "dvc-goldfish-v1"

DEFAULT_MAX_TOKENS = 100_000
DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_MODEL = "gemini-2.5-flash-lite"
KEY_ENV = "DVC_GOLDFISH_API_KEY"
BASE_ENV = "DVC_GOLDFISH_BASE_URL"
MODEL_ENV = "DVC_GOLDFISH_MODEL"
CAP_ENV = "DVC_GOLDFISH_MAX_TOKENS"
STUB_ENV = "DVC_GOLDFISH_STUB"
# The stub transport fakes a passing provider. It exists for tests only,
# and is honored exclusively under an explicit test flag:
# ``DVC_TEST_MODE=1``. In production the variable is ignored and the run
# fails closed on the missing provider key.
TEST_ENV = "DVC_TEST_MODE"

REPO_ROOT = Path(__file__).resolve().parent.parent

ROUND_EXPECTED = {
    "consequence": "what happens if we build exactly this, and where it breaks",
    "alternatives": "what else solves it, and whether this is the strongest option",
}

ROUND_LINE_RE = re.compile(
    r"^ROUND\s+([A-Za-z][A-Za-z0-9_-]*)\s*:\s*(PASS|FAIL)\b(.*)$",
    re.IGNORECASE,
)

# A PASS line whose own reason says this, or a capital FAIL, is not a pass.
# Lowercase "fail" is allowed: "fails fast" is ordinary prose in a reason.
CANNOT_JUDGE_RE = re.compile(
    r"\b(?:can\s?not|can['\u2019]?t|could\s?n['\u2019]?t|could\s+not|unable\s+to)"
    r"\s+(?:be\s+)?judge", re.IGNORECASE)

# Workdir entries that never enter a packet: run plumbing, history, and
# bytecode. Everything else the build produced is the artifact under review.
SKIP_TOP = {".pipeline", ".turing", ".git", "__pycache__", ".venv", "venv",
            "node_modules", ".hg", ".svn"}
MAX_OUTPUT_FILES = 50
MAX_FILE_BYTES = 100_000


class DvcReviewError(Exception):
    """Fail-closed review error: packet or provider unusable. Never a pass."""


class NoRouteError(DvcReviewError):
    """No reviewer route is set: not a plugin, and no direct service named."""


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _stub_allowed(test_mode=False) -> bool:
    """True only with both --test-mode and DVC_TEST_MODE=1."""
    # The stub needs the explicit CLI flag, not just an
    # inherited env var — a cron/CI/agent shell carrying DVC_TEST_MODE=1
    # must never silently rubber-stamp the review gate.
    return bool(test_mode) and os.environ.get(TEST_ENV) == "1"


def _stub_script(test_mode=False, iteration=0):
    """Verdict script for tests; None in production (stub ignored there).

    ``F,P`` repeats on every iteration. A semicolon starts the next
    iteration's script (``F,F;P,P`` fails once, then passes), so the loop's
    fail-then-recover and total-cap paths are reachable; the last script
    repeats after the script runs out.
    """
    if not _stub_allowed(test_mode):
        return None
    scripts = [[t.strip().upper() for t in group.split(",") if t.strip()]
               for group in os.environ.get(STUB_ENV, "").split(";")]
    scripts = [s for s in scripts if s]
    if not scripts:
        return None
    return scripts[min(max(iteration, 0), len(scripts) - 1)]


def _est_tokens(data: bytes) -> int:
    """Rough token count: four bytes per token, at least one."""
    return max(1, len(data) // 4)


DIRECT_ADVICE = ("DVC connects directly: it ignores proxy settings, "
                 "SSL_CERT_FILE and SSL_CERT_DIR, so a network that requires a "
                 "proxy will not work")


def _is_disallowed_ip(ip) -> bool:
    """True for any address that is not a normal public one."""
    return (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_unspecified or ip.is_multicast or ip.is_reserved)


def _validate_base_url(base_url: str, test_mode: bool = False,
                       should_resolve_dns: bool = False) -> str:
    """Validate DVC_GOLDFISH_BASE_URL before any key or packet leaves.

    Always requires https://. Refuses localhost and private/loopback/
    link-local/unspecified/reserved/multicast hosts unless --test-mode
    is active.
    """
    # Long because: one ordered list of refusals, easier to check in one place.
    parsed = urllib.parse.urlparse((base_url or "").strip())
    if parsed.scheme.lower() != "https":
        raise DvcReviewError(
            f"{BASE_ENV} must use https:// (got scheme {parsed.scheme!r}); "
            f"failing closed")
    host = parsed.hostname
    if not host:
        raise DvcReviewError(
            f"{BASE_ENV} has no hostname ({base_url!r}); failing closed")
    if test_mode:
        return base_url
    lowercase_host = host.rstrip(".").lower()
    if (lowercase_host == "localhost" or lowercase_host.endswith(".localhost")
            or lowercase_host == "ip6-localhost"):
        raise DvcReviewError(
            f"{BASE_ENV} refuses loopback host {host!r} outside --test-mode; "
            f"failing closed")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None:
        # Catch legacy IPv4 forms (e.g. 127.1, 0x7f000001, 2130706433)
        # without touching DNS.
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            ip = None
    if ip is not None:
        if _is_disallowed_ip(ip):
            raise DvcReviewError(
                f"{BASE_ENV} refuses private/loopback host {host!r} "
                f"outside --test-mode; failing closed")
        return base_url
    if should_resolve_dns:
        try:
            infos = socket.getaddrinfo(
                host, parsed.port or 443, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise DvcReviewError(
                f"{BASE_ENV} host {host!r} could not be resolved ({exc}); "
                f"failing closed. {DIRECT_ADVICE}") from None
        for info in infos:
            addr = info[4][0]
            try:
                resolved_ip = ipaddress.ip_address(addr.split("%", 1)[0])
            except ValueError:
                continue
            if _is_disallowed_ip(resolved_ip):
                raise DvcReviewError(
                    f"{BASE_ENV} host {host!r} resolves to private/loopback "
                    f"address {resolved_ip} outside --test-mode; failing closed")
    return base_url


def _max_tokens():
    """The token cap setting, refused when it is not a positive integer."""
    cap_raw = os.environ.get(CAP_ENV, "")
    try:
        cap = int(cap_raw) if cap_raw else DEFAULT_MAX_TOKENS
    except ValueError:
        raise DvcReviewError(
            f"{CAP_ENV} must be a positive integer, got {cap_raw!r}")
    if cap <= 0:
        raise DvcReviewError(
            f"{CAP_ENV} must be a positive integer, got {cap_raw!r}")
    return cap


def _config(test_mode: bool = False, hermes_profile=None):
    """Who reviews: a named profile, this copy's Hermes profile, or the service.

    An address or key in the environment is a deliberate choice, so it wins.
    Never picks the direct route silently: with no key, no address and no
    Hermes profile it raises NoRouteError. The test stub (both --test-mode and
    DVC_TEST_MODE=1) may use the direct path because nothing is sent.
    Refuses (DvcReviewError) a bad token cap or base URL.
    """
    cap = _max_tokens()
    if not (os.environ.get(BASE_ENV) or os.environ.get(KEY_ENV)):
        if hermes_profile:
            profile = Path(os.path.realpath(hermes_profile))
            if not (profile / "config.yaml").is_file():
                raise DvcReviewError(
                    f"--hermes-profile {hermes_profile!r} is not a Hermes "
                    "profile folder (no config.yaml)")
            return {"hermes_profile": str(profile), "model": "chosen by Hermes",
                    "max_tokens": cap}
        profile = dvc_hermes.installed_in()
        if profile:
            return {"hermes_profile": str(profile), "model": "chosen by Hermes",
                    "max_tokens": cap}
        if _stub_allowed(test_mode):
            # Tests only: the canned verdict replaces the call, nothing is sent.
            return {"base_url": DEFAULT_BASE_URL, "model": DEFAULT_MODEL,
                    "key_env": KEY_ENV, "max_tokens": cap}
        raise NoRouteError(
            "no reviewer route is set: this copy is not a Hermes plugin and "
            f"neither {KEY_ENV} nor {BASE_ENV} is set")
    base_url = _validate_base_url(
        os.environ.get(BASE_ENV, "") or DEFAULT_BASE_URL,
        test_mode=test_mode, should_resolve_dns=False)
    return {
        "base_url": base_url,
        "model": os.environ.get(MODEL_ENV, "") or DEFAULT_MODEL,
        "key_env": KEY_ENV,
        "max_tokens": cap,
    }


# ---------- packet ----------

WITHHELD_BYTES = b"withheld: looks like a secret\n"
METADATA_RELS = (".pipeline/to-spec.md", ".pipeline/spec.lock",
                 ".pipeline/plans/EMPTY.txt", "build-log.txt",
                 ".pipeline/outputs/EMPTY.txt",
                 ".pipeline/outputs-inventory.txt")


def _safe_read_bytes(root: Path, path: Path, rel: str) -> bytes:
    """Read one workdir file without trusting workdir contents.

    The build owns the workdir before packet assembly, so every candidate
    is checked before it is read: a symlink is refused outright, a
    hardlink (nlink > 1, one file with two names) is refused, and a path
    resolving outside the workdir is refused. The open itself refuses to
    follow a link (O_NOFOLLOW where the platform has it). Trust violations
    raise DvcReviewError (fail closed); a simply missing file raises
    OSError so callers keep their missing-vs-hostile distinction.
    """
    try:
        file_stat = os.lstat(path)
    except OSError:
        raise
    if stat.S_ISLNK(file_stat.st_mode):
        raise DvcReviewError(
            f"packet refuses link: {rel} is a symlink; failing closed")
    if file_stat.st_nlink > 1:
        raise DvcReviewError(
            f"packet refuses link: {rel} has {file_stat.st_nlink} hardlinks; "
            f"failing closed")
    try:
        real = path.resolve()
    except OSError as exc:
        raise DvcReviewError(
            f"packet cannot resolve {rel} ({exc}); failing closed") from None
    if real != root and root not in real.parents:
        raise DvcReviewError(
            f"packet refuses escape: {rel} resolves outside the workdir; "
            f"failing closed")
    try:
        file_descriptor = os.open(os.fspath(path),
                     os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise DvcReviewError(
            f"packet cannot open {rel} ({exc}); failing closed") from None
    try:
        try:
            file_handle = os.fdopen(file_descriptor, "rb")
        except BaseException:
            os.close(file_descriptor)  # nothing else owns it yet
            raise
        with file_handle:
            return file_handle.read()
    except OSError as exc:
        raise DvcReviewError(
            f"packet cannot read {rel} ({exc}); failing closed") from None


def _assemble(workdir, spec_at_define=None, changed=None, since=None,
              include=(), pending=(), allow_globs=(), review_mode=False,
              pending_reasons=None):
    """Build the packet entries and note every file not sent.

    Returns {"files": [(rel, bytes)], "inventory": [lines], "withheld_other":
    [...], "withheld_code": [...], "left_out": [...], "sent_code": [...],
    "code_total": int}. In review mode a locked spec that looks like a secret,
    or a review set whose every code file is withheld, raises NeedsConsent:
    the reviewer cannot see what it judges.
    """
    # Long because: packet assembly validates spec, lock, plans, build log, and code in order.
    workdir = Path(workdir)
    root = workdir.resolve()
    files = []
    inventory = []
    withheld_other = []
    withheld_code = []

    def meta(rel, data):
        if dvc_select.looks_secret(data):
            withheld_other.append({"path": rel, "why": "looks like a secret"})
            return WITHHELD_BYTES
        return data

    if spec_at_define is not None:
        spec_data = spec_at_define
    else:
        try:
            spec_data = _safe_read_bytes(
                root, workdir / ".pipeline" / "to-spec.md", ".pipeline/to-spec.md")
        except OSError as exc:
            raise DvcReviewError("packet cannot be assembled: spec unreadable "
                                 f"({exc}); failing closed") from None
    if dvc_select.looks_secret(spec_data):
        if review_mode:
            raise dvc_consent.NeedsConsent(
                "the locked spec looks like it holds a secret",
                can_approve=False,
                not_sent={"withheld": [{"path": ".pipeline/to-spec.md",
                                        "why": "looks like a secret"}],
                          "left_out": []})
        withheld_other.append({"path": ".pipeline/to-spec.md",
                               "why": "looks like a secret"})
        spec_data = WITHHELD_BYTES
    files.append((".pipeline/to-spec.md", spec_data))

    lock = workdir / ".pipeline" / "spec.lock"
    try:
        files.append((".pipeline/spec.lock",
                      meta(".pipeline/spec.lock",
                           _safe_read_bytes(root, lock, ".pipeline/spec.lock"))))
    except OSError:
        files.append((".pipeline/lock-pending.txt",
                      b"no spec.lock yet (pre-lock review)\n"))
    plans = sorted((workdir / ".pipeline" / "plans").glob("*.md"))
    if not plans:
        files.append((".pipeline/plans/EMPTY.txt",
                      b"no plan file written (empty plan)\n"))
    for plan in plans:
        rel = plan.relative_to(workdir).as_posix()
        try:
            data = meta(rel, _safe_read_bytes(root, plan, rel))
        except OSError:
            continue
        files.append((rel, data))
    build_log = workdir / "build-log.txt"
    if build_log.is_file():
        try:
            data = meta("build-log.txt",
                        _safe_read_bytes(root, build_log, "build-log.txt"))
        except OSError:
            data = None
        if data is not None:
            files.append(("build-log.txt", data))

    plan = dvc_select.review_plan(workdir, changed=changed, since=since,
                                  include=include, pending=pending,
                                  allow_globs=allow_globs,
                                  pending_reasons=pending_reasons)
    code = plan["code"]
    left_out = plan["left_out"]
    if review_mode and not code:
        raise DvcReviewError("no code to review: the review set is empty; "
                             "failing closed")
    sent_code = []
    for rel in code:
        if dvc_select.denied_name(rel):
            withheld_code.append({"path": rel, "why": "looks like a secret"})
            inventory.append(f"- {rel}: withheld: looks like a secret")
            continue
        path = workdir / rel
        try:
            data = _safe_read_bytes(root, path, rel)
        except OSError:
            continue  # vanished between listing and reading
        size = len(data)
        if size > MAX_FILE_BYTES:
            raise DvcReviewError(
                f"packet exceeds per-file cap: {rel} is {size} bytes "
                f"(cap {MAX_FILE_BYTES}); failing closed")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            # Not text: listed by name and size only, never inlined and not
            # counted as code under review (0.4.0 behaviour).
            inventory.append(
                f"- {rel}: {size} bytes (binary, not inlined; "
                f"sha256:{_sha256_hex(data)[:12]})")
            continue
        if dvc_select.looks_secret(data):
            withheld_code.append({"path": rel, "why": "looks like a secret"})
            inventory.append(f"- {rel}: withheld: looks like a secret")
            continue
        files.append((rel, data))
        sent_code.append(rel)
        inventory.append(f"- {rel}: {size} bytes (inlined)")
        if len(sent_code) > MAX_OUTPUT_FILES:
            raise DvcReviewError(
                f"packet exceeds file cap ({MAX_OUTPUT_FILES} files); "
                f"failing closed")
    if review_mode and code and not sent_code and withheld_code:
        raise dvc_consent.NeedsConsent(
            "everything the build made looks like it holds a secret",
            can_approve=False,
            not_sent={"withheld": withheld_code, "left_out": left_out})
    if not inventory:
        files.append((".pipeline/outputs/EMPTY.txt",
                      b"no build output present (empty artifact)\n"))
    files.append((".pipeline/outputs-inventory.txt",
                  ("# build outputs — names and sizes; binary files are "
                   "listed, never inlined\n\n"
                   + ("\n".join(inventory) if inventory else "(none)")
                   + "\n").encode()))
    partial = bool(withheld_code) or any(e.get("partial") for e in left_out)
    selection = {"sent_code": sent_code, "withheld_code": withheld_code,
                 "withheld_other": withheld_other, "left_out": left_out,
                 "partial": partial, "code_total": len(code)}
    return {"files": files, "inventory": inventory,
            "selection": selection}


def _packet_files(workdir: Path, spec_at_define: bytes | None = None,
                  changed=None, since=None, include=(), pending=(),
                  allow_globs=(), review_mode=False, pending_reasons=None):
    """The packet entries as (relative path, bytes) pairs."""
    return _assemble(workdir, spec_at_define, changed, since, include, pending,
                     allow_globs, review_mode, pending_reasons)["files"]


def _collect_outputs(workdir: Path, changed=None):
    """Build output: text files enter the packet; anything else (binaries
    like .db files) is listed in the inventory only, never inlined.
    Returns (included, inventory_lines)."""
    assembled = _assemble(workdir, changed=changed)
    files = [(rel, data) for rel, data in assembled["files"]
             if rel not in METADATA_RELS]
    return files, assembled["inventory"]


def do_packet(workdir, spec_at_define: bytes | None = None,
              test_mode: bool = False, changed=None, since=None, include=(),
              pending=(), allow_globs=(), review_mode=False,
              pending_reasons=None) -> dict:
    """Assemble the fixed file set under .pipeline/packets/<hash>/.

    The directory name is the packet's own content hash, so the builder
    cannot swap what the reviewer sees without changing the path. Pass
    spec_at_define (the spec bytes as locked at Define) and the packet
    carries that — never the current file. ``changed`` limits the code
    entries to the review set (None keeps every workdir file).
    """
    workdir = Path(workdir)
    cap = _max_tokens()
    assembled = _assemble(workdir, spec_at_define, changed, since, include,
                          pending, allow_globs, review_mode, pending_reasons)
    files = assembled["files"]
    digest = hashlib.sha256(f"{FORMAT_PACKET}\n".encode())
    manifest_files = []
    total = 0
    for rel, data in files:
        digest.update(f"{rel}\n{len(data)}\n".encode() + data)
        tokens = _est_tokens(data)
        total += tokens
        manifest_files.append({"path": rel, "bytes": len(data),
                               "tokens": tokens, "sha256": _sha256_hex(data)})
    packet_hash = digest.hexdigest()[:16]
    if total > cap:
        listing = "\n".join(
            f"  {file_entry['path']}: {file_entry['bytes']} bytes (~{file_entry['tokens']} tokens)"
            for file_entry in manifest_files)
        raise DvcReviewError(
            f"packet exceeds goldfish cap ({total} > {cap} "
            f"tokens); failing closed:\n{listing}")
    dest = workdir / PACKETS_REL / packet_hash
    for rel, data in files:
        target = dest / rel
        try:
            dvc_report.safe_write_bytes(workdir, target, data)
        except OSError as exc:
            raise DvcReviewError(
                f"packet refuses write to {rel} ({exc}); failing closed"
            ) from None
    manifest = {"format": FORMAT_PACKET, "packet_hash": packet_hash,
                "files": manifest_files, "tokens_total": total,
                "cap": cap,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    try:
        dvc_report.safe_write_text(
            workdir, dest / "manifest.json",
            json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    except OSError as exc:
        raise DvcReviewError(
            f"packet refuses write to manifest.json ({exc}); failing closed"
        ) from None
    return {"packet_hash": packet_hash, "files": len(files),
            "tokens": total, "dir": str(dest),
            "selection": assembled["selection"]}


def _read_packet_file(packet_dir: Path, file_entry: dict) -> bytes:
    """One packet file's bytes. Refuses if they no longer match its hash."""
    data = (packet_dir / file_entry["path"]).read_bytes()
    if _sha256_hex(data) != file_entry["sha256"]:
        raise DvcReviewError(
            f"packet file changed on disk: {file_entry['path']} "
            f"(expected {file_entry['sha256'][:12]}, refusing swapped packet)")
    return data


def _verify_packet(packet_dir: Path, manifest: dict):
    """Refuse a swapped packet: every file must match its recorded hash."""
    for file_entry in manifest["files"]:
        _read_packet_file(packet_dir, file_entry)


# ---------- brief + call ----------

def load_brief_template() -> str:
    """The review prompt template. Refuses when the file is missing."""
    path = REPO_ROOT / "templates" / "goldfish-packet.md"
    if not path.is_file():
        raise DvcReviewError(
            "missing templates/goldfish-packet.md (repo install incomplete)")
    return path.read_text(encoding="utf-8")


def build_brief(rounds: list[str]) -> str:
    """Fill the template with ONLY the stage and round list. The elephant
    cannot add prose: this is the whole system prompt."""
    lines = []
    for round_name in rounds:
        lines.append(f"ROUND {round_name}: {ROUND_EXPECTED[round_name]}.")
    template = load_brief_template()
    brief = template.replace("{{STAGE}}", "teardown").replace(
        "{{ROUNDS}}", "\n".join(lines) + "\n")
    leftover = re.search(r"{{[A-Z_]+}}", brief)
    if leftover:
        raise DvcReviewError(
            "goldfish-packet.md template has unfilled placeholders")
    return brief


def _stub_response(rounds, verdict: str) -> str:
    """A canned reviewer reply, pass or fail, for every round given."""
    if verdict == "pass":
        return "".join(f"ROUND {round_name}: PASS — stubbed pass.\n" for round_name in rounds)
    return "".join(
        f"ROUND {round_name}: FAIL — objection: the artifact says nothing about "
        f"{ROUND_EXPECTED[round_name]}.\n" for round_name in rounds)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Following a redirect would hand the API key to an address we never validated, so refuse all.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _provider_opener(ctx):
    """An HTTPS opener that connects directly and refuses every redirect.

    The empty ProxyHandler matters: without it urllib uses any proxy named in
    the environment or the system settings, and could hand it the API key.
    """
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ctx),
        urllib.request.ProxyHandler({}), _NoRedirect())


def _system_ca_files():
    """Where macOS and Linux keep trusted certificates, in the order to try.

    Fixed places only: macOS and BSD, Debian, Fedora, SUSE. The file built into
    this Python comes last, because some Pythons ship their own list, which
    lacks certificates a company added to the system.
    """
    return ["/etc/ssl/cert.pem",
            "/etc/ssl/certs/ca-certificates.crt",
            "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
            "/etc/pki/tls/certs/ca-bundle.crt",
            "/etc/ssl/ca-bundle.pem",
            ssl.get_default_verify_paths().openssl_cafile]


def _load_system_certificates(ctx):
    """Trust what the operating system trusts, and nothing the environment adds.

    Python's own loader also reads SSL_CERT_FILE and SSL_CERT_DIR, on every
    system, so it is not used here.
    """
    if sys.platform == "win32":
        for store in ("ROOT", "CA"):
            try:
                entries = ssl.enum_certificates(store)
            except OSError:  # Windows refused to open this store
                continue
            for certificate, encoding, trust in entries:
                # trust is True, or the set of uses Windows allows it for.
                if encoding == "x509_asn" and (
                        trust is True or ssl.Purpose.SERVER_AUTH.oid in trust):
                    try:
                        ctx.load_verify_locations(cadata=certificate)
                    except ssl.SSLError:
                        continue  # one bad entry must not lose the others
        return
    for path in _system_ca_files():
        try:
            ctx.load_verify_locations(cafile=path)
            return
        except OSError:  # missing or unreadable; ssl.SSLError is one too
            continue


def _direct_tls_context():
    """TLS 1.2 or later, checked against the system's certificates only.

    Refuses (DvcReviewError) when the system has no certificates to check
    with. Built by hand because ssl.create_default_context() also obeys
    SSL_CERT_FILE, SSL_CERT_DIR and SSLKEYLOGFILE from the environment.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # checks certificate and host
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if sys.version_info >= (3, 13):
        # What create_default_context() adds from this version on.
        ctx.verify_flags |= (ssl.VERIFY_X509_STRICT
                             | ssl.VERIFY_X509_PARTIAL_CHAIN)
    _load_system_certificates(ctx)
    if not ctx.get_ca_certs():
        raise DvcReviewError(
            "no system certificates found to check the goldfish provider "
            "with; SSL_CERT_FILE and SSL_CERT_DIR are ignored; failing closed")
    return ctx


def _provider_call(cfg: dict, model: str, system: str,
                   user: str,
                   test_mode: bool = False) -> tuple[str, str, int, int]:
    """Send one round to the provider.

    Returns (text, response_id, input_tokens, output_tokens). Refuses
    (DvcReviewError) a bad URL, a missing key, a failed or redirected call,
    or a reply it cannot parse. The key never appears in the error.
    """
    # Long because: every way out that could leak the key stays beside the call.
    _validate_base_url(cfg["base_url"], test_mode=test_mode, should_resolve_dns=True)
    key = os.environ.get(cfg["key_env"], "")
    if not key:
        raise DvcReviewError(
            f"no provider key reachable ({cfg['key_env']} is unset); "
            f"goldfish rounds cannot run — failing closed")
    payload = json.dumps({"model": model,
                          "messages": [{"role": "system", "content": system},
                                       {"role": "user", "content": user}],
                          "temperature": 0}).encode()
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions", data=payload,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"})
    ctx = _direct_tls_context()
    try:
        with _provider_opener(ctx).open(req, timeout=120) as resp:
            response_bytes = resp.read()
    except urllib.error.HTTPError as exc:
        # Only the number: the reason text and URL come from the server.
        exc.close()
        problem = f"HTTP status {exc.code}"
        if 300 <= exc.code < 400:
            problem += ", a redirect, which is refused"
        raise DvcReviewError(
            f"goldfish provider call failed ({problem}); failing closed"
        ) from None
    except Exception as exc:
        # Only the type names: exception text can quote the key header.
        cause = getattr(exc, "reason", None)
        problem = type(exc).__name__
        if isinstance(cause, BaseException):
            problem += f": {type(cause).__name__}"
        advice = ""
        if isinstance(exc, OSError):  # the connection itself failed
            advice = f". {DIRECT_ADVICE}"
        raise DvcReviewError(
            f"goldfish provider call failed ({problem}); failing closed{advice}"
        ) from None
    try:
        body = json.loads(response_bytes.decode("utf-8"))
        # null when the model sent nothing; parse_verdicts fails the round.
        text = body["choices"][0]["message"]["content"] or ""
        usage = body.get("usage") or {}
        response_id = str(body.get("id") or "")
    except (ValueError, KeyError, IndexError, TypeError):
        raise DvcReviewError(
            "goldfish provider returned an unparseable response; "
            "failing closed") from None
    input_tokens = int(usage.get("prompt_tokens") or _est_tokens(
        (system + user).encode()))
    output_tokens = int(usage.get("completion_tokens") or _est_tokens(text.encode()))
    return text, response_id, input_tokens, output_tokens


def _inline_packet(packet_dir: Path, manifest: dict) -> str:
    """The user message: the packet inlined as delimited files. Nothing else
    is in the request — no chat, no memory, no builder notes.

    Refuses a swapped packet here, before anything is sent."""
    parts = []
    for file_entry in manifest["files"]:
        data = _read_packet_file(packet_dir, file_entry)
        parts.append(f"===== FILE {file_entry['path']} =====\n"
                     + data.decode("utf-8", errors="replace"))
    return "\n".join(parts) + "\n"


def _request_envelope(model: str, brief: str, manifest: dict) -> dict:
    """What was asked, for the call record: files by hash, not contents."""
    return {"model": model, "system": brief,
            "user_files": [{"path": file_entry["path"], "sha256": file_entry["sha256"],
                            "bytes": file_entry["bytes"]} for file_entry in manifest["files"]],
            "tools": []}


def _request_hash(model: str, brief: str, packet_dir: Path,
                  manifest: dict) -> str:
    """Hash of model, prompt and packet files.

    Refuses if a packet file changed on disk.
    """
    digest = hashlib.sha256(
        f"{FORMAT_CALL}\n{model}\n".encode() + brief.encode() + b"\n[]\n")
    _verify_packet(packet_dir, manifest)  # refuse a swapped packet before reading it
    for file_entry in manifest["files"]:
        digest.update((packet_dir / file_entry["path"]).read_bytes())
    return digest.hexdigest()


def parse_verdicts(text: str, rounds: list[str]) -> dict[str, tuple[str, str]]:
    """Map each requested round to (verdict, objection). Fails closed.

    A round passes only if the reply is nothing but verdict lines for the
    requested rounds, as the packet template demands, and every line for
    this round is a PASS whose reason does not say FAIL or "cannot judge".
    Looking for a FAIL in free text would always miss some wording, so any
    other text fails the round. The objection holds each line that failed it.

    Raises DvcReviewError if a requested round has no verdict line;
    do_review_run records that as a FAIL for the round."""
    lines = []  # (round the line is a verdict for, or None; verdict; its text)
    for line in text.splitlines():
        match = ROUND_LINE_RE.match(line.strip())
        if match and match.group(1).lower() in rounds:
            lines.append((match.group(1).lower(), match.group(2).upper(),
                          match.group(3).strip()))
        else:
            lines.append((None, None, line.strip()))
    named = {line_round for line_round, _, _ in lines}
    missing = [round_name for round_name in rounds if round_name not in named]
    if missing:
        raise DvcReviewError(
            f"goldfish response names no verdict for round(s) "
            f"{', '.join(missing)}; "
            + (f"recorded as-is and the round does not "
               f"pass:\n{text.strip()[:2000]}" if text.strip()
               else "the reviewer sent nothing back"))
    judged = {}
    for round_name in rounds:
        own_lines = [(verdict, note) for line_round, verdict, note in lines
                     if line_round in (round_name, None)]
        objections = []
        for verdict, note in own_lines:
            if CANNOT_JUDGE_RE.search(note):
                objections.append(f"reviewer states it cannot judge: {note}")
            elif verdict is None and note:
                objections.append(f"text outside the verdict line: {note}")
            elif verdict == "FAIL" or "FAIL" in note:
                objections.append(note)
        if objections:
            judged[round_name] = ("FAIL", "; ".join(filter(None, objections)))
        else:
            judged[round_name] = [answer for answer in own_lines if answer[0]][-1]
    return judged


def _ask_hermes(cfg, workdir, brief, user_msg):
    """One round through Hermes. Returns (text, model, tokens in, tokens out).

    Prints the model that answered, because Hermes may have replaced the chosen
    one with the profile's main model, which is often the builder.
    """
    if os.environ.get(MODEL_ENV):
        raise DvcReviewError(
            f"{MODEL_ENV} does nothing inside Hermes, which picks the model; "
            "unset it and set auxiliary.dvc_reviewer.model there; failing closed")
    try:
        reply = dvc_hermes.ask(
            Path(cfg["hermes_profile"]), workdir, brief, user_msg)
    except dvc_hermes.HermesReviewError as exc:
        raise DvcReviewError(f"{exc}; failing closed") from None
    print(f"goldfish reviewer model: {reply[1]}")
    return reply


def _ask_reviewer(cfg, workdir, brief, round_name, packet_dir, manifest, stub_verdict,
                  test_mode):
    """One round's answer: canned when stub_verdict is set, else the model's.

    Returns (text, response_id, input_tokens, output_tokens, model). A
    failure is raised again with the round's name in front.
    """
    if stub_verdict is not None:
        text = _stub_response(
            [round_name], "pass" if stub_verdict.startswith("P") else "fail")
        return (text, "", _est_tokens(brief.encode()),
                _est_tokens(text.encode()), cfg["model"])
    user_msg = _inline_packet(packet_dir, manifest)
    try:
        if "hermes_profile" in cfg:
            text, model, tokens_in, tokens_out = _ask_hermes(
                cfg, workdir, brief, user_msg)
            return text, "hermes", tokens_in, tokens_out, model
        return (*_provider_call(cfg, cfg["model"], brief, user_msg,
                                test_mode=test_mode), cfg["model"])
    except DvcReviewError as exc:
        raise DvcReviewError(f"round '{round_name}': {exc}") from exc


def _next_call_number(workdir):
    """One past the highest call-NNNN.json on disk; 1 if a name is odd."""
    try:
        return max([int(p.stem.split("-")[-1])
                    for p in (workdir / REVIEWS_REL).glob("call-*.json")]
                   + [0]) + 1
    except ValueError:
        return 1


def do_review_run(workdir, rounds: list[str],
                  spec_at_define: bytes | None = None,
                  test_mode: bool = False, iteration: int = 0,
                  changed=None, since=None, include=(), pending=(),
                  allow_globs=(), cfg=None, run_id=None,
                  pending_reasons=None) -> dict:
    """One packet, one model call PER ROUND. Returns the iteration's merged
    verdicts, the recorded calls, and the loose envelope facts.

    Each brief asks for exactly one round, so no reviewer ever sees another
    round's verdict: rounds cannot collude on a pass.

    Before every round the standing approval is checked and one audit line is
    written: no approval or no audit line means no send. If approval was taken
    back after an objection was already heard, that becomes a review error
    (the FAIL stays on the record) instead of a park.

    iteration selects the stub's per-iteration script; it never reaches the
    provider (a real call is identical on every iteration).
    """
    # Long because: each round must re-check consent, audit, call, parse, and record in order.
    workdir = Path(workdir)
    cfg = cfg if cfg is not None else _config(test_mode=test_mode)
    packet = do_packet(workdir, spec_at_define, test_mode=test_mode,
                       changed=changed, since=since, include=include,
                       pending=pending, allow_globs=allow_globs,
                       review_mode=True, pending_reasons=pending_reasons)
    packet_dir = Path(packet["dir"])
    manifest = json.loads((packet_dir / "manifest.json").read_text(
        encoding="utf-8"))
    stub_script = _stub_script(test_mode, iteration)
    calls = []
    results = {}
    for i, round_name in enumerate(rounds):
        try:
            round_cfg = {key: value for key, value in cfg.items()
                         if key != "destination"}
            where = dvc_consent.destination(round_cfg, workdir)
            round_cfg["destination"] = where
            grant = dvc_consent.check(round_cfg, workdir)
            dvc_consent.audit(grant, run_id, round_name, where, manifest["files"])
        except dvc_consent.NeedsConsent as stop:
            if any(entry.get("verdict") != "pass" for entry in results.values()):
                raise DvcReviewError(
                    f"round '{round_name}': approval was taken back after an "
                    f"objection was heard ({stop})") from None
            raise
        except dvc_hermes.HermesReviewError as exc:
            raise DvcReviewError(
                f"round '{round_name}': could not read reviewer setting "
                f"({exc}); failing closed") from None
        except OSError as exc:
            raise DvcReviewError(
                f"round '{round_name}': the send log could not be written "
                f"({exc}); failing closed") from None
        brief = build_brief([round_name])
        brief_hash = _sha256_hex(brief.encode())
        stub = None
        if stub_script is not None:
            stub = stub_script[i] if i < len(stub_script) else "P"
        text, response_id, input_tokens, output_tokens, model = _ask_reviewer(
            round_cfg, workdir, brief, round_name, packet_dir, manifest, stub, test_mode)
        request_hash = _request_hash(model, brief, packet_dir, manifest)
        try:
            verdicts = parse_verdicts(text, [round_name])
        except DvcReviewError as exc:
            verdicts = {round_name: ("FAIL", str(exc))}
        call_number = _next_call_number(workdir)
        if stub is not None:
            response_id = f"stub-{call_number:04d}"
        call_record = {"format": FORMAT_CALL, "round": round_name, "rounds": [round_name],
                       "packet_hash": packet["packet_hash"], "packet_dir": packet["dir"],
                       "brief_hash": brief_hash, "request_hash": request_hash,
                       "request": _request_envelope(model, brief, manifest),
                       "response": text, "model": model,
                       "provider_request_id": response_id or f"stub-{call_number:04d}",
                       "tokens_in": input_tokens, "tokens_out": output_tokens,
                       "stub": stub is not None,
                       "results": {r: {"verdict": v.lower(), "note": n}
                                   for r, (v, n) in verdicts.items()},
                       "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        base = workdir / REVIEWS_REL
        base.mkdir(parents=True, exist_ok=True)
        (base / f"call-{call_number:04d}.json").write_text(
            json.dumps(call_record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        calls.append(call_record)
        results.update(call_record["results"])
    return {"format": FORMAT_CALL, "rounds": list(rounds),
            "packet_hash": packet["packet_hash"], "packet_dir": packet["dir"],
            "results": results, "calls": calls,
            "selection": packet["selection"],
            "stub": any(c["stub"] for c in calls)}


# ---------- loop + state (stop rules unchanged) ----------

def state_path_for(workdir):
    return Path(workdir) / STATE_REL


def new_state(run_id):
    """The empty review state for a run: no verdicts, no outcome yet."""
    return {
        "run_id": run_id,
        "rounds": list(ROUNDS),
        "same_round_limit": SAME_ROUND_LIMIT,
        "total_failure_cap": TOTAL_FAILURE_CAP,
        "total_failures": 0,
        "stub": False,  # True once any verdict was stubbed
        # Counts keyed by round within this run file -- never by spec hash,
        # so a mid-run amendment + re-lock cannot reset them.
        "per_round": {
            r: {"fails_consec": 0, "attempts": 0} for r in ROUNDS
        },
        "verdicts": [],
        "outcome": None,
    }


def save_state(workdir, state):
    """Write the review state to .pipeline/goldfish.json."""
    path = state_path_for(workdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def format_failure(state, explanation, round_name):
    """Failure report: the round, verbatim objections, elephant's tries."""
    fails = [verdict for verdict in state["verdicts"]
             if verdict["round"] == round_name and verdict["verdict"] == "FAIL"]
    lines = [
        f"STOP: goldfish loop ends -- FAILURE ({explanation}).",
        f"round that could not pass: {round_name}",
        f"run: {state['run_id']} "
        f"(failures total {state['total_failures']}, "
        f"cap {TOTAL_FAILURE_CAP}; round consecutive {fails[-1]['round_fails_consec'] if fails else '?'} "
        f"of {SAME_ROUND_LIMIT})",
        "objections (verbatim):",
    ]
    for verdict in fails:
        for objection in verdict["objections"]:
            lines.append(f"  - {objection}")
    lines.append("what the elephant tried in response:")
    for i, verdict in enumerate(fails, 1):
        lines.append(f"  - after '{round_name}' failure {i} of {len(fails)}: "
                     f"{verdict['elephant_response']}")
    hashes = ", ".join(_short_hash(verdict["spec_sha"]) for verdict in fails)
    lines.append(f"spec hashes across these failures: {hashes} "
                 f"(count keyed by round within run {state['run_id']}; "
                 f"amendment does not reset it)")
    return "\n".join(lines)


def _spec_sha(workdir):
    """Hash of the spec now on disk, or "?" if unreadable. Audit only."""
    try:
        data = (Path(workdir) / ".pipeline" / "to-spec.md").read_bytes()
    except OSError:
        return "?"
    return _sha256_hex(data)


def _end_as_failed(workdir, state, rule, round_name, explanation):
    """Save a FAIL outcome under `rule`, print the failure report."""
    state["outcome"] = {"result": "FAIL", "rule": rule,
                        "round": round_name, "run_id": state["run_id"],
                        "failures_total": state["total_failures"]}
    save_state(workdir, state)
    print(format_failure(state, explanation, round_name), flush=True)
    return state


def _end_on_review_error(workdir, state, error, review_number):
    """Fail closed: an unusable packet or provider fails the first round."""
    round_name = ROUNDS[0]
    round_tally = state["per_round"][round_name]
    round_tally["attempts"] += 1
    round_tally["fails_consec"] += 1
    state["total_failures"] += 1
    state["verdicts"].append({
        "seq": review_number, "round": round_name, "verdict": "FAIL",
        "spec_sha": _spec_sha(workdir),
        "packet_hash": None,
        "objections": [str(error)],
        "elephant_response": "no rework possible; review error",
        "round_fails_consec": round_tally["fails_consec"],
    })
    save_state(workdir, state)
    return _end_as_failed(workdir, state, "review-error", round_name,
                          f"review error: {error}")


def _record_pass(workdir, state, call, round_name, review_number, spec_sha):
    """A pass resets the round's consecutive-failure count."""
    round_tally = state["per_round"][round_name]
    round_tally["fails_consec"] = 0
    state["verdicts"].append({
        "seq": review_number, "round": round_name, "verdict": "PASS",
        "spec_sha": spec_sha,
        "packet_hash": call["packet_hash"],
        "objections": [],
        "elephant_response": None,
    })
    save_state(workdir, state)
    stub_mark = " STUB" if call.get("stub") else ""
    print(f"goldfish {round_name}: no objection{stub_mark} "
          f"(attempt {round_tally['attempts']}, spec {_short_hash(spec_sha)}, "
          f"packet {call['packet_hash'][:12]})", flush=True)


def _record_objection(workdir, state, call, round_name, review_number,
                      spec_sha, elephant_respond):
    """Count the failure, hand the objection to the elephant, save both."""
    round_tally = state["per_round"][round_name]
    note = call["results"][round_name]["note"]
    objection = (f"OBJECTION {round_name}: {note}"
                 if note else f"OBJECTION {round_name}: no reason given.")
    if call.get("stub"):
        objection += " [STUB — canned verdict, no model consulted]"
    print(objection, flush=True)
    round_tally["fails_consec"] += 1
    state["total_failures"] += 1
    response = (elephant_respond(round_name, [objection]) if elephant_respond
                else "nothing: no rework happens in this run")
    state["verdicts"].append({
        "seq": review_number, "round": round_name, "verdict": "FAIL",
        "spec_sha": spec_sha,
        "packet_hash": call["packet_hash"],
        "objections": [objection],
        "elephant_response": response,
        "round_fails_consec": round_tally["fails_consec"],
    })
    save_state(workdir, state)


def _end_as_passed(workdir, state):
    """Save the PASS outcome: every round of one iteration had no objection."""
    state["outcome"] = {"result": "PASS", "run_id": state["run_id"],
                        "rounds": list(ROUNDS),
                        "failures_total": state["total_failures"]}
    save_state(workdir, state)
    stub_mark = " STUB — no model consulted" if state["stub"] else ""
    print(f"goldfish loop: PASS{stub_mark} -- {len(ROUNDS)} rounds, "
          f"{state['total_failures']} objection(s) answered, "
          f"run {state['run_id']}", flush=True)
    return state


def _apply_stop_rules(workdir, state, first_failed_round, can_rework):
    """Return the final state if a stop rule fired, else None.

    With nobody to rework the files, the first FAIL is final. Otherwise the
    same-round rule is checked before the total cap.
    """
    if not can_rework:
        return _end_as_failed(
            workdir, state, "first-fail", first_failed_round,
            "first-fail rule: nothing is reworked in this run, "
            "so the reviewer is not asked again")
    round_tally = state["per_round"][first_failed_round]
    if round_tally["fails_consec"] >= SAME_ROUND_LIMIT:
        return _end_as_failed(
            workdir, state, "same-round", first_failed_round,
            "same-round rule: "
            f"'{first_failed_round}' failed twice, no third attempt")
    if state["total_failures"] >= TOTAL_FAILURE_CAP:
        return _end_as_failed(
            workdir, state, "total-cap", first_failed_round,
            "total failure cap: "
            f"{state['total_failures']} failures "
            f"(cap {TOTAL_FAILURE_CAP})")
    return None


def run_loop(workdir, elephant_respond, run_id, spec_at_define=None,
             test_mode=False, changed=None, since=None, include=(),
             pending=(), allow_globs=(), cfg=None, pending_reasons=None):
    """Run rounds until no objection (PASS) or a stop rule fires (FAIL).

    Each iteration assembles a fresh packet from the workdir and makes one
    model call per round, so rounds never see each other's verdicts.
    ``elephant_respond``(round, objections) reworks the files (never the
    spec) and returns a response text. Pass None when nothing can rework
    them: the first FAIL then ends the loop, after every round was asked.
    Returns the state dict (outcome.result is PASS/FAIL).
    spec_at_define (bytes) freezes the spec entry at the Define version —
    the reviewer judges that, never the current file.
    test_mode (bool) comes from the explicit --test-mode CLI flag: only
    then may the canned-verdict stub stand in for the provider,
    and every stubbed verdict is marked STUB.
    changed/since/include/pending/allow_globs pick the review set; None
    changed keeps every workdir file. Raises NeedsConsent when nothing may
    be sent; state["selection"] names what was reviewed and what was not.
    """
    # Long because: the retry loop tracks iteration counts, verdicts, and stop rules together.
    workdir = Path(workdir)
    state = new_state(run_id)
    review_number = 0
    iteration = 0
    while True:
        try:
            call = do_review_run(workdir, list(ROUNDS),
                                 spec_at_define=spec_at_define,
                                 test_mode=test_mode, iteration=iteration,
                                 changed=changed, since=since, include=include,
                                 pending=pending, allow_globs=allow_globs,
                                 cfg=cfg, run_id=run_id,
                                 pending_reasons=pending_reasons)
        except DvcReviewError as exc:
            return _end_on_review_error(workdir, state, exc,
                                        review_number + 1)
        iteration += 1
        state["selection"] = call.get("selection")
        spec_sha = _spec_sha(workdir)
        if call.get("stub"):
            state["stub"] = True
            print("STUB — canned verdict, no model consulted "
                  f"(packet {call['packet_hash'][:12]})", flush=True)
        failed_rounds = [r for r in ROUNDS
                         if call["results"][r]["verdict"] != "pass"]
        for round_name in ROUNDS:
            review_number += 1
            state["per_round"][round_name]["attempts"] += 1
            if call["results"][round_name]["verdict"] == "pass":
                _record_pass(workdir, state, call, round_name, review_number,
                             spec_sha)
            else:
                _record_objection(workdir, state, call, round_name,
                                  review_number, spec_sha, elephant_respond)
        if not failed_rounds:
            return _end_as_passed(workdir, state)
        if _apply_stop_rules(workdir, state, failed_rounds[0],
                             elephant_respond is not None) is not None:
            return state
        print("elephant reworks the artifact; "
              "re-reviewing from the top", flush=True)
        # loop: fresh packet, fresh call; consecutive counts persist.


def make_run_id():
    """A new id from the time, process id and a random number."""
    return (f"{int(time.time())}x{os.getpid()}x{random.randint(0, 65535):04x}")


def cmd_packet(args):
    """Assemble a packet for a workdir; print its path and hash.

    Returns 0, or 2 when the packet is refused, such as for a missing spec.
    """
    try:
        packet = do_packet(args.workdir)
    except DvcReviewError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(f"packet: {packet['dir']}")
    print(f"hash: {packet['packet_hash']} "
          f"({packet['files']} files, ~{packet['tokens']} tokens)")
    return 0


def main(argv=None):
    """Command line: the `packet` command only."""
    parser = argparse.ArgumentParser(description="Blind goldfish review (no approve)")
    subcommands = parser.add_subparsers(dest="cmd", required=True)
    packet_parser = subcommands.add_parser("packet", help="assemble the hash-locked review packet")
    packet_parser.add_argument("--workdir", default=".")
    args = parser.parse_args(argv)
    if args.cmd == "packet":
        return cmd_packet(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
