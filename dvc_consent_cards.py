"""One isolated Hermes adapter for DVC consent cards on Telegram.

This is the only DVC file that touches Hermes host internals: the gateway's
Telegram bot, ptb's inline keyboards, and the plugin host's platform-handler,
button-prefix, command and task registrations. Everything else in DVC uses
the plain consent store. If those internals are missing, this adapter logs an
ERROR, writes ~/.dvc/consent/adapter-status.json and does nothing else; the
terminal `dvc_consent.py grant` command still works.
"""

import asyncio
import inspect
import json
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import dvc_consent  # noqa: E402
import dvc_lock  # noqa: E402

logger = logging.getLogger("gateway.dvc_consent_cards")

BATCH_FORMAT = "dvc-consent-batch-v1"
BATCH_QUIET_SECONDS = 5
BATCH_MAX_WAIT_SECONDS = 10
MAX_REPO_LINES = 12
MAX_CARD_TEXT = 4096
CARD_EDIT_BACKOFF_SECONDS = (2, 4, 8, 16, 32, 60)
LOOKUP_BACKOFF_SECONDS = (0, 2, 4, 8, 16, 32, 60)
LOCAL_PLATFORMS = {"", "local", "cli", "tui", "desktop"}
CHECKING_TEXT = "Checking..."
STILL_WORKING_TEXT = "Still working on your last tap. Check the card."
DID_NOT_SAVE_TEXT = "That didn’t save. Tap again."

_BOOT_ID = os.urandom(4).hex()
_BRIDGE = None
_WATCH_TASK = None
_CTX = None
_LOOKUP_LOCK = threading.Lock()
_LOOKUP_RETRIES = {}


@dataclass
class Bridge:
    bot: object
    adapter: object
    chat_id: str
    thread_id: object
    ctx: object
    boot_id: str
    loop: object = None


class SenderSeat:
    """One account-wide OS lock so only one gateway sends cards across installs."""

    def __init__(self, path=None):
        self._path = Path(path) if path is not None else (
            dvc_consent.consent_dir() / "card-sender.lock")
        self._lock = dvc_lock.FileLock(self._path, blocking=False)
        self._held = False

    def is_held(self):
        return self._held

    def try_acquire(self):
        """Acquire the sender lock without blocking; return False if already held elsewhere."""
        if self._held:
            return True
        try:
            self._lock.acquire()
        except dvc_lock.AlreadyLocked:
            return False
        self._held = True
        return True

    def release(self):
        """Release the sender lock if this seat holds it."""
        if not self._held:
            return
        self._held = False
        self._lock.release()


def _write_status(available, reason, bridge=None):
    """Atomically write consent-card adapter status JSON and return the written dict."""
    status = {"available": bool(available), "reason": str(reason),
              "boot_id": "", "chat_id": "", "updated": int(time.time())}
    if bridge is not None:
        status["boot_id"] = bridge.boot_id
        status["chat_id"] = str(bridge.chat_id)
    dvc_consent._atomic_json(
        dvc_consent.consent_dir() / "adapter-status.json", status)
    return status


def register_consent_cards(ctx):
    """Register the Telegram card handler, /consents, and platform wiring."""
    global _CTX
    for name in ("register_platform_handler", "register_sdk_button", "register_command"):
        if not callable(getattr(ctx, name, None)):
            reason = f"Hermes lacks {name}"
            logger.error("DVC consent cards unavailable: %s; terminal grant still works",
                         reason)
            _write_status(False, reason)
            return False
    _CTX = ctx
    ctx.register_sdk_button(dvc_consent.CARD_PREFIX, _on_tap)
    ctx.register_command("consents", _cmd_consents,
                         description="List, review, or revoke DVC approvals",
                         args_hint="[revoke ID]")
    ctx.register_platform_handler("telegram", _wire)
    return True


def _wire(native, adapter, ctx=None):
    """Called by the Telegram adapter at every connect/rebuild."""
    # Long because: one ordered attach check validates context, bot, chat, allowlist, and Telegram SDK, then builds the bridge and spawns one watcher while recording adapter status on each refusal.
    global _BRIDGE, _WATCH_TASK
    ctx = ctx or _CTX
    if ctx is None:
        reason = "no plugin context"
        logger.error("DVC consent cards unavailable: %s; terminal grant still works",
                     reason)
        _write_status(False, reason)
        return None
    bot = getattr(native, "bot", None)
    home = getattr(getattr(adapter, "config", None), "home_channel", None)
    chat_id = str(getattr(home, "chat_id", "") or "") if home is not None else ""
    if not chat_id:
        chat_id = os.environ.get("TELEGRAM_HOME_CHANNEL", "").strip()
    raw_thread = getattr(home, "thread_id", None) if home is not None else None
    thread_id = str(raw_thread) if raw_thread not in (None, "") else None
    reason = ""
    if bot is None:
        reason = "native bot missing"
    elif not chat_id:
        reason = "home channel chat id missing"
    elif not callable(getattr(adapter, "_is_callback_user_authorized", None)):
        reason = "adapter lacks _is_callback_user_authorized"
    else:
        try:
            from telegram import InlineKeyboardButton, InlineKeyboardMarkup  # noqa: F401
        except Exception as exc:
            reason = f"telegram SDK import failed: {type(exc).__name__}"
    if reason:
        logger.error("DVC consent cards unavailable: %s; terminal grant still works",
                     reason)
        _write_status(False, reason)
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    bridge = Bridge(bot=bot, adapter=adapter, chat_id=chat_id, thread_id=thread_id,
                    ctx=ctx, boot_id=_BOOT_ID, loop=loop)
    _BRIDGE = bridge
    _write_status(True, "", bridge)
    logger.info("dvc_consent_card adapter attached chat=%s boot=%s",
                chat_id, _BOOT_ID)
    if _WATCH_TASK is not None and callable(getattr(_WATCH_TASK, "done", None)) \
            and _WATCH_TASK.done():
        _WATCH_TASK = None
    if _WATCH_TASK is None:
        spawn = getattr(ctx, "spawn_task", None)
        if not callable(spawn):
            reason = "ctx lacks spawn_task"
            logger.error("DVC consent cards unavailable: %s; terminal grant still works",
                         reason)
            _write_status(False, reason, bridge)
            return None
        try:
            _WATCH_TASK = spawn(_watch(ctx, bridge), name="dvc-consent:cards")
        except Exception as exc:
            _WATCH_TASK = None
            reason = f"spawn_task failed: {type(exc).__name__}"
            logger.error("DVC consent cards unavailable: %s; terminal grant still works",
                         reason)
            _write_status(False, reason, bridge)
            return None
    return bridge


async def _watch(ctx, bridge):
    """Poll waiting requests every second while holding the sender lock until cancelled."""
    seat = SenderSeat()
    try:
        while True:
            try:
                if seat.try_acquire():
                    await _watch_once(_BRIDGE or bridge, seat=seat)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("dvc_consent_card watch error: %s", type(exc).__name__)
            await asyncio.sleep(1)
    finally:
        seat.release()


# ---------- batch files ----------

def _batch_path(batch_id):
    return dvc_consent.batches_dir() / f"{batch_id}.json"


def _read_batch(path):
    """Read and validate a batch JSON file; return None if unreadable or malformed."""
    try:
        batch = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(batch, dict) or batch.get("format") != BATCH_FORMAT:
        return None
    if not isinstance(batch.get("id"), str) \
            or not dvc_consent.BATCH_ID_RE.fullmatch(batch["id"]):
        return None
    if not isinstance(batch.get("groups"), list):
        return None
    if not isinstance(batch.get("message_ids", []), list):
        return None
    if not isinstance(batch.get("review_message_ids", {}), dict):
        return None
    return batch


def _all_batches():
    """Return all valid batch records from the batches directory."""
    folder = dvc_consent.batches_dir()
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.json")):
        batch = _read_batch(path)
        if batch is not None:
            found.append(batch)
    return found


def _save_batch(batch):
    dvc_consent._atomic_json(_batch_path(batch["id"]), batch)
    return batch


def _get_batch(batch_id):
    path = _batch_path(batch_id)
    return _read_batch(path) if path.is_file() else None


def _is_broad_pattern(pattern):
    """True when a glob pattern matches effectively every file."""
    text = str(pattern).replace("\\", "/").strip()
    segments = [seg for seg in text.split("/") if seg and seg != "."]
    if not segments:
        return True
    return all(set(seg) <= {"*"} for seg in segments) or segments[-1] == "*.*"


def _lookup_ready(request_id, now):
    """True when a request may retry reading Hermes settings at ``now``."""
    with _LOOKUP_LOCK:
        entry = _LOOKUP_RETRIES.get(request_id)
        if entry is None:
            return True
        return now >= entry["next_retry"]


def _record_lookup_failure(request_id, now):
    """Schedule the next Hermes lookup retry with a growing delay."""
    with _LOOKUP_LOCK:
        previous = _LOOKUP_RETRIES.get(request_id)
        attempts = (previous["attempts"] + 1) if previous else 1
        delay = LOOKUP_BACKOFF_SECONDS[
            min(attempts - 1, len(LOOKUP_BACKOFF_SECONDS) - 1)]
        _LOOKUP_RETRIES[request_id] = {
            "attempts": attempts,
            "next_retry": now + delay,
        }


def _clear_lookup_retry(request_id):
    """Clear backoff state after Hermes settings were read successfully."""
    with _LOOKUP_LOCK:
        _LOOKUP_RETRIES.pop(request_id, None)


def _real_request(request, cache=None, now=None):
    """Recompute real folder, destination and patterns for one pending request.

    Keeps the request waiting on transient lookup errors with growing retry
    delay; discards it as stale only after a successful read shows a change.
    """
    current_time = time.time() if now is None else now
    if not _lookup_ready(request["id"], current_time):
        return None, True
    try:
        where = dvc_consent._read_destination(
            request["cfg"], request["workdir"], cache)
    except dvc_consent.LookupUnavailable:
        _record_lookup_failure(request["id"], current_time)
        logger.warning("dvc_consent_card lookup unavailable request=%s; keeping waiting",
                       request["id"])
        return None, True
    _clear_lookup_retry(request["id"])
    if dvc_consent.fingerprint(where) != request["fingerprint"]:
        dvc_consent.discard_stale(
            request["id"], actor="gateway", via="telegram",
            reason=dvc_consent.DESTINATION_CHANGED_REASON)
        return None, False
    repo = dvc_consent.repo_path(request["workdir"])
    allow = dvc_consent.normalize_allow(request.get("allow", []))
    return {
        "request": request,
        "repo": repo,
        "where": where,
        "fingerprint": dvc_consent.fingerprint(where),
        "owner": dvc_consent._owner(where),
        "allow": allow,
    }, False


def _groups_from_requests(requests, now=None, *, track_deferred=False):
    """Build card group snapshots strictly from real folder, destination and patterns."""
    # Per-build cache only: each profile setting is read once per card build.
    # Taps stay uncached so the destination is checked fresh on every tap.
    cache = {}
    grouped = {}
    deferred = False
    for request in requests:
        real, was_deferred = _real_request(request, cache, now=now)
        if was_deferred:
            deferred = True
        if real is None:
            continue
        key = (os.path.normcase(real["repo"]), real["fingerprint"])
        grouped.setdefault(key, []).append(real)
    groups = []
    for (_repo_key, fingerprint_value), members in sorted(
            grouped.items(), key=lambda item: item[1][0]["repo"]):
        newest = max(members, key=lambda item: (
            item["request"].get("created", 0), item["request"]["id"]))
        combined = dvc_consent.combine_allow([item["allow"] for item in members])
        real_repo = newest["repo"]
        real_where = newest["where"]
        try:
            real_terms = dvc_consent.terms(
                real_repo, newest["request"]["cfg"], real_where,
                newest["request"]["workdir"], combined, None, cache)
        except (dvc_consent.dvc_hermes.HermesReviewError, OSError):
            _record_lookup_failure(newest["request"]["id"],
                                   time.time() if now is None else now)
            deferred = True
            continue
        groups.append({
            "repo": real_repo,
            "fingerprint": fingerprint_value,
            "owner": newest["owner"],
            "destination_text": dvc_consent.describe(real_where),
            "allow": combined,
            "request_ids": sorted(item["request"]["id"] for item in members),
            "terms": real_terms,
        })
    if track_deferred:
        return groups, deferred
    return groups


def _new_batch(requests, bridge, now):
    """Create and persist a new pending batch from verified requests."""
    groups = _groups_from_requests(requests, now=now)
    if not groups:
        return None
    batch = {
        "format": BATCH_FORMAT,
        "id": os.urandom(6).hex(),
        "created": int(now),
        "groups": groups,
        "state": "pending",
        "chat_id": str(bridge.chat_id),
        "thread_id": bridge.thread_id,
        "message_ids": [],
        "review_message_ids": {},
        "last_boot_id": "",
        "sent_at": None,
    }
    return _save_batch(batch)


def _refresh_batch(batch, now=None):
    """Rebuild an unsent batch's snapshots from real pending request files."""
    if batch.get("message_ids"):
        return batch
    requests = []
    for group in batch.get("groups", []):
        for request_id in group.get("request_ids", []):
            if not dvc_consent.request_id_valid(request_id):
                continue
            if (dvc_consent.used_dir() / f"{request_id}.json").is_file():
                continue
            pending_path = dvc_consent.pending_dir() / f"{request_id}.json"
            if not pending_path.is_file():
                continue
            request = dvc_consent._read_request(pending_path)
            if request is not None:
                requests.append(request)
    groups, deferred = _groups_from_requests(requests, now=now, track_deferred=True)
    if deferred and not groups:
        return batch
    batch["groups"] = groups
    return _save_batch(batch)


def _batch_text(batch):
    """Format the Telegram summary text for a batch card, truncated to MAX_CARD_TEXT."""
    groups = batch.get("groups", [])
    count = len(groups)
    lines = [f"{count} repo{'s' if count != 1 else ''} waiting"]
    for group in groups[:MAX_REPO_LINES]:
        repo = str(group.get("repo", ""))
        destination = group.get("destination_text") or ""
        allow = dvc_consent.normalize_allow(group.get("allow", []))
        allow_text = ", ".join(allow) if allow else "none"
        lines.append(f"- {repo} -> {destination}\n  --allow: {allow_text}")
        for pattern in allow:
            if _is_broad_pattern(pattern):
                lines.append(f"  WARNING: {pattern} matches every file.")
    if count > MAX_REPO_LINES:
        lines.append(f"+ {count - MAX_REPO_LINES} more (Review each)")
    lines.append(
        "Only files the build creates or changes are sent; the secret check "
        "tries to catch secret-like files but can miss things; up to 50 files "
        "of 100 KB each; to the destination shown. Tap Review each for the "
        "full terms.")
    text = "\n".join(lines)
    return text if len(text) <= MAX_CARD_TEXT else text[:MAX_CARD_TEXT - 3] + "..."


def _batch_keyboard(batch_id):
    """Build the inline Approve all / Review each / Deny keyboard for a batch card."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    prefix = dvc_consent.CARD_PREFIX
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Approve all",
                              callback_data=f"{prefix}:all:{batch_id}"),
         InlineKeyboardButton("Review each",
                              callback_data=f"{prefix}:each:{batch_id}")],
        [InlineKeyboardButton("Deny", callback_data=f"{prefix}:deny:{batch_id}")],
    ])


def _review_keyboard(batch_id, index):
    """Build the inline Approve / Deny keyboard for one per-repo review card."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    prefix = dvc_consent.CARD_PREFIX
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("Approve",
                             callback_data=f"{prefix}:ar:{batch_id}:{index}"),
        InlineKeyboardButton("Deny",
                             callback_data=f"{prefix}:dr:{batch_id}:{index}"),
    ]])


def _revoke_keyboard(grants):
    """Build inline Revoke buttons for ``grants``, or None when empty."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    prefix = dvc_consent.CARD_PREFIX
    rows = []
    for grant in grants:
        repo = str(grant.get("repo", ""))
        name = Path(repo.rstrip("\\/")).name or repo
        rows.append([InlineKeyboardButton(
            f"Revoke {name}", callback_data=f"{prefix}:revoke:{grant['id']}")])
    return InlineKeyboardMarkup(rows) if rows else None


async def _send_message(bridge, text, keyboard):
    """Send a Telegram card message to the configured chat; raise if nothing is returned."""
    kwargs = {"chat_id": bridge.chat_id, "text": text, "reply_markup": keyboard}
    if bridge.thread_id not in (None, ""):
        try:
            kwargs["message_thread_id"] = int(bridge.thread_id)
        except (TypeError, ValueError):
            kwargs["message_thread_id"] = bridge.thread_id
    result = bridge.bot.send_message(**kwargs)
    if inspect.isawaitable(result):
        result = await result
    if result is None:
        raise RuntimeError("send_message returned nothing")
    return result


async def _edit_message(bridge, message_id, text, keyboard):
    """Edit an existing Telegram card message in the configured chat."""
    kwargs = {"chat_id": bridge.chat_id, "text": text, "reply_markup": keyboard}
    try:
        kwargs["message_id"] = int(message_id)
    except (TypeError, ValueError):
        kwargs["message_id"] = message_id
    result = bridge.bot.edit_message_text(**kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result


def _message_id_of(message):
    return str(getattr(message, "message_id", message))


async def _try_send_batch(bridge, batch, resent, now):
    """Send one batch card to Telegram and record card_sent with request_ids."""
    text = _batch_text(batch)
    keyboard = _batch_keyboard(batch["id"])
    try:
        message = await _send_message(bridge, text, keyboard)
    except Exception as exc:
        logger.warning("dvc_consent_card send failed batch=%s: %s",
                       batch["id"], type(exc).__name__)
        dvc_consent.record_event("card_send_failed", batch=batch["id"],
                                 error=type(exc).__name__, boot_id=bridge.boot_id)
        return False
    message_id = _message_id_of(message)
    batch.setdefault("message_ids", []).append(message_id)
    batch["sent_at"] = int(now)
    batch["last_boot_id"] = bridge.boot_id
    _save_batch(batch)
    request_ids = sorted(
        request_id
        for group in batch.get("groups", [])
        for request_id in group.get("request_ids", [])
        if isinstance(request_id, str)
    )
    request_count = len(request_ids)
    dvc_consent.record_event(
        "card_sent", batch=batch["id"], repos=len(batch.get("groups", [])),
        requests=request_count, request_ids=request_ids,
        message_id=message_id, boot_id=bridge.boot_id, resent=bool(resent))
    logger.info("dvc_consent_card sent batch=%s repos=%s requests=%s message=%s resent=%s",
                batch["id"], len(batch.get("groups", [])), request_count,
                message_id, bool(resent))
    return True


def _group_has_pending(group):
    """True when any request in a card group is still pending on disk."""
    for request_id in group.get("request_ids", []):
        if isinstance(request_id, str) \
                and not (dvc_consent.used_dir() / f"{request_id}.json").is_file() \
                and (dvc_consent.pending_dir() / f"{request_id}.json").is_file():
            return True
    return False


def _batch_has_pending(batch):
    return any(_group_has_pending(group) for group in batch.get("groups", []))


def _due_edit_retries(batches, now):
    """Collect saved card edits whose retry time has arrived."""
    due = []
    for batch in batches:
        pending_edits = batch.get("pending_edits")
        if not isinstance(pending_edits, dict):
            continue
        for message_id, entry in sorted(pending_edits.items()):
            if not isinstance(entry, dict):
                continue
            if now >= entry.get("next_retry", 0):
                due.append((batch["id"], str(message_id), dict(entry)))
    return due


def _rebuild_edit_keyboard(batch_id, entry):
    """Recreate the card keyboard saved with a pending card edit."""
    kind = entry.get("keyboard_kind") or ""
    if kind == "batch":
        return _batch_keyboard(batch_id)
    if kind.startswith("review:"):
        index = kind.split(":", 1)[1]
        if index.isdigit():
            return _review_keyboard(batch_id, int(index))
    grant_ids = entry.get("grant_ids") or []
    if not grant_ids:
        return None
    grants = [grant for grant in _scan_grants() if grant.get("id") in grant_ids]
    return _revoke_keyboard(grants) if grants else None


def _finish_edit_retry(batch_id, message_id, succeeded, now):
    """Clear a landed pending edit or push its next retry delay forward."""
    batch = _get_batch(batch_id)
    if batch is None:
        return
    pending_edits = batch.get("pending_edits")
    if not isinstance(pending_edits, dict) or message_id not in pending_edits:
        return
    if succeeded:
        del pending_edits[message_id]
        if not pending_edits:
            batch.pop("pending_edits", None)
    else:
        entry = pending_edits[message_id]
        retries = int(entry.get("retries", 0)) + 1
        delay = CARD_EDIT_BACKOFF_SECONDS[
            min(retries - 1, len(CARD_EDIT_BACKOFF_SECONDS) - 1)]
        entry["retries"] = retries
        entry["next_retry"] = int(now) + delay
    _save_batch(batch)


def _queue_pending_edit(batch, message_id, text, grant_ids, now, keyboard_kind=""):
    """Persist a failed result edit so later ticks retry only the card update."""
    pending_edits = batch.setdefault("pending_edits", {})
    pending_edits[str(message_id)] = {
        "text": str(text),
        "grant_ids": list(grant_ids),
        "keyboard_kind": keyboard_kind,
        "retries": 0,
        "next_retry": int(now) + CARD_EDIT_BACKOFF_SECONDS[0],
    }
    _save_batch(batch)
    dvc_consent.record_event("card_edit_failed", batch=batch["id"],
                             message_id=str(message_id))
    logger.warning("dvc_consent_card result saved; edit queued for retry batch=%s message=%s",
                   batch["id"], message_id)


def _apply_result_edit(bridge, batch, message_id, text, keyboard,
                       grant_ids=(), keyboard_kind=""):
    """Apply a post-save card edit; retry once inline, then queue on failure."""
    if _try_edit(bridge, message_id, text, keyboard):
        return True
    if _try_edit(bridge, message_id, text, keyboard):
        return True
    _queue_pending_edit(batch, message_id, text, grant_ids, time.time(),
                        keyboard_kind=keyboard_kind)
    return False


def _prepare_watch(bridge, now):
    """Blocking part of one watcher tick; never runs on the gateway loop."""
    batches = _all_batches()
    batched_ids = {request_id
                   for batch in batches
                   for group in batch.get("groups", [])
                   for request_id in group.get("request_ids", [])
                   if isinstance(request_id, str)}
    unbatched = [request for request in dvc_consent.open_requests()
                 if request["id"] not in batched_ids]
    new_ids = set()
    if unbatched:
        newest = max(request.get("created", 0) for request in unbatched)
        oldest = min(request.get("created", 0) for request in unbatched)
        if (now - newest >= BATCH_QUIET_SECONDS
                or now - oldest >= BATCH_MAX_WAIT_SECONDS):
            created = _new_batch(unbatched, bridge, now)
            if created is not None:
                batches.append(created)
                new_ids.add(created["id"])
    sends = []
    for batch in batches:
        if not batch.get("message_ids"):
            if batch["id"] not in new_ids:
                batch = _refresh_batch(batch, now=now)
            if not batch.get("groups") or not _batch_has_pending(batch):
                continue
            sends.append((batch, False))
        elif _batch_has_pending(batch) and batch.get("last_boot_id") != bridge.boot_id:
            sends.append((batch, True))
    return sends, _due_edit_retries(batches, now)


async def _watch_once(bridge, now=None, seat=None):
    """One watcher tick: hold the single sender seat, batch, send, and retry edits."""
    owns_seat = False
    if seat is None:
        seat = SenderSeat()
        if not seat.try_acquire():
            return False
        owns_seat = True
    elif not seat.is_held() and not seat.try_acquire():
        return False
    try:
        now = time.time() if now is None else now
        sends, edit_retries = await asyncio.to_thread(_prepare_watch, bridge, now)
        for batch, resent in sends:
            await _try_send_batch(bridge, batch, resent=resent, now=now)
        for batch_id, message_id, entry in edit_retries:
            keyboard = await asyncio.to_thread(_rebuild_edit_keyboard, batch_id, entry)
            try:
                succeeded = bool(await _edit_message(
                    bridge, message_id, entry.get("text", ""), keyboard))
            except Exception as exc:
                logger.warning("dvc_consent_card edit retry failed message=%s: %s",
                               message_id, type(exc).__name__)
                succeeded = False
            await asyncio.to_thread(
                _finish_edit_retry, batch_id, message_id, succeeded, now)
        return True
    finally:
        if owns_seat:
            seat.release()


# ---------- taps and card editing ----------

def _parse_payload(payload):
    """Parse a callback payload into (action, target_id, index); return None if invalid."""
    if not isinstance(payload, str):
        return None
    parts = payload.split(":")
    action = parts[0]
    if action in ("all", "each", "deny") and len(parts) == 2 \
            and dvc_consent.BATCH_ID_RE.fullmatch(parts[1]):
        return action, parts[1], None
    if action in ("ar", "dr") and len(parts) == 3 \
            and dvc_consent.BATCH_ID_RE.fullmatch(parts[1]) and parts[2].isdigit():
        return action, parts[1], int(parts[2])
    if action == "revoke" and len(parts) == 2 \
            and dvc_consent.GRANT_ID_RE.fullmatch(parts[1]):
        return action, parts[1], None
    return None


def _adapter_allows(bridge, tap):
    """True when the adapter authorizes the tap's user in the DM chat; False on error."""
    auth = getattr(getattr(bridge, "adapter", None),
                   "_is_callback_user_authorized", None)
    if not callable(auth):
        return False
    try:
        return bool(auth(str(tap.user_id), chat_id=str(tap.chat_id), chat_type="dm",
                         thread_id=getattr(tap, "thread_id", None)))
    except Exception:
        return False


def _record_tap(action, batch_id, tap, allowed):
    """Append a tap audit event with user, chat, action, batch, and authorization flag."""
    dvc_consent.record_event("tap", action=str(action),
                             batch=str(batch_id or ""),
                             user_id=str(getattr(tap, "user_id", "")),
                             chat_id=str(getattr(tap, "chat_id", "")),
                             allowed=allowed)


def _scan_grants():
    """Return all valid grant records from the consent directory."""
    found = []
    for path in sorted(dvc_consent.consent_dir().glob("*.json")):
        grant = dvc_consent._read_grant(path)
        if grant is not None:
            found.append(grant)
    return found


def _grant_by_id(grant_id):
    """Return the grant record matching ``grant_id``, or None if absent."""
    for grant in _scan_grants():
        if grant.get("id") == grant_id:
            return grant
    return None


def _batch_grants(batch):
    """Return grants whose normalized repo and fingerprint match groups in ``batch``."""
    pairs = {(os.path.normcase(str(group.get("repo", ""))), group.get("fingerprint"))
             for group in batch.get("groups", [])}
    return [grant for grant in _scan_grants()
            if (os.path.normcase(str(grant.get("repo", ""))),
                grant.get("fingerprint")) in pairs]


def _approved_text_keyboard(grants):
    """Return the approved summary text and revoke keyboard for ``grants``."""
    if not grants:
        return "Approved: none (all revoked)", None
    names = [Path(str(grant.get("repo", "")).rstrip("\\/")).name
             or str(grant.get("repo", "")) for grant in grants]
    return "Approved: " + ", ".join(names), _revoke_keyboard(grants)


def _find_batch_for_message(message_id):
    """Return the batch that owns ``message_id`` as a batch or review card, or None."""
    wanted = str(message_id)
    for batch in _all_batches():
        if any(str(item) == wanted for item in batch.get("message_ids", [])):
            return batch
        if any(str(item) == wanted
               for item in batch.get("review_message_ids", {}).values()):
            return batch
    return None


def _run_on_gateway_loop(bridge, awaitable):
    """Run a coroutine on the gateway's own event loop, never a new loop.

    Falls back to ``asyncio.run`` only for synthetic unit-test bridges that
    never attached a gateway loop.
    """
    loop = getattr(bridge, "loop", None)
    if loop is not None:
        if not loop.is_running():
            awaitable.close()
            raise RuntimeError("gateway event loop is not running")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            awaitable.close()
            raise RuntimeError("cannot block the gateway event loop from itself")
        future = asyncio.run_coroutine_threadsafe(awaitable, loop)
        return future.result(timeout=30)
    return asyncio.run(awaitable)


def _try_edit(bridge, message_id, text, keyboard):
    """Edit one card on the gateway loop; True only when the edit landed."""
    try:
        result = _run_on_gateway_loop(
            bridge, _edit_message(bridge, message_id, text, keyboard))
    except Exception as exc:
        logger.warning("dvc_consent_card edit failed message=%s: %s",
                       message_id, type(exc).__name__)
        return False
    return bool(result)


def _edit_or_raise(bridge, message_id, text, keyboard):
    """Edit a card for a tap result; raise so the tap can roll back."""
    if not _try_edit(bridge, message_id, text, keyboard):
        raise RuntimeError("card edit failed")


def _send_review_safely(bridge, text, keyboard):
    """Send a per-repo review card on the gateway loop; return its message id or None on error."""
    try:
        return _message_id_of(
            _run_on_gateway_loop(bridge, _send_message(bridge, text, keyboard)))
    except Exception as exc:
        logger.warning("dvc_consent_card review send failed: %s",
                       type(exc).__name__)
        return None


def _derive_state(batch):
    """Compute a batch's state ('pending', 'approved', 'denied', or 'partly') from request files."""
    statuses = []
    for group in batch.get("groups", []):
        outcomes = []
        for request_id in group.get("request_ids", []):
            used_path = dvc_consent.used_dir() / f"{request_id}.json"
            if used_path.is_file():
                try:
                    used = json.loads(used_path.read_text(encoding="utf-8"))
                    outcomes.append(used["used"]["outcome"])
                except (OSError, ValueError, KeyError, TypeError):
                    outcomes.append("unknown")
            elif (dvc_consent.pending_dir() / f"{request_id}.json").is_file():
                outcomes.append("pending")
            else:
                outcomes.append("unknown")
        if not outcomes or any(outcome == "pending" for outcome in outcomes):
            statuses.append("pending")
        elif all(outcome == "approved" for outcome in outcomes):
            statuses.append("approved")
        elif all(outcome == "denied" for outcome in outcomes):
            statuses.append("denied")
        else:
            statuses.append("mixed")
    if not statuses:
        return "partly"
    if all(status == "approved" for status in statuses):
        return "approved"
    if all(status == "denied" for status in statuses):
        return "denied"
    if all(status == "pending" for status in statuses):
        return "pending"
    return "partly"


_TAP_LOCK = threading.Lock()
_TAP_IN_FLIGHT = set()
_TAP_THREADS = []


def _join_taps(timeout=10):
    """Wait for background tap work to finish."""
    with _TAP_LOCK:
        threads = list(_TAP_THREADS)
    for thread in threads:
        thread.join(timeout)


def _release_tap(key):
    with _TAP_LOCK:
        _TAP_IN_FLIGHT.discard(key)


def _start_tap(bridge, key, message_id, restore_keyboard, work):
    """Claim the card, show Checking..., run work off-thread, roll back on failure."""
    with _TAP_LOCK:
        if key in _TAP_IN_FLIGHT:
            return STILL_WORKING_TEXT
        _TAP_IN_FLIGHT.add(key)

    def restore():
        _try_edit(bridge, message_id, DID_NOT_SAVE_TEXT, restore_keyboard)

    if not _try_edit(bridge, message_id, CHECKING_TEXT, None):
        restore()
        _release_tap(key)
        return DID_NOT_SAVE_TEXT

    def run():
        try:
            work()
        except Exception as exc:
            logger.warning("dvc_consent_card tap work error: %s",
                           type(exc).__name__)
            restore()
        finally:
            _release_tap(key)

    thread = threading.Thread(target=run, name="dvc-consent-tap", daemon=True)
    with _TAP_LOCK:
        _TAP_THREADS[:] = [item for item in _TAP_THREADS if item.is_alive()]
        _TAP_THREADS.append(thread)
        thread.start()
    return CHECKING_TEXT


def _tap_all(bridge, batch, user_id):
    """Approve every group, then edit the card only after the grants are saved."""
    grants, refused = [], []
    had_transient = False
    cache = {}
    for group in batch.get("groups", []):
        result = dvc_consent.approve_group(group, actor=user_id, via="telegram",
                                           cache=cache)
        if result.get("grant") is not None:
            grants.append(result["grant"])
        if result.get("transient"):
            had_transient = True
        refused.extend(result.get("refused", []))
    reasons = sorted({str(item.get("reason", "")) for item in refused
                      if item.get("reason")})
    if grants:
        text, keyboard = _approved_text_keyboard(grants)
        if had_transient:
            text += f" ({dvc_consent.HERMES_UNAVAILABLE_TEXT})"
            keyboard = _batch_keyboard(batch["id"])
        elif refused:
            text += f" ({len(refused)} refused)"
        logger.info("dvc_consent_card approved batch=%s repos=%s refused=%s",
                    batch["id"], len(grants), len(refused))
    elif had_transient:
        text = dvc_consent.HERMES_UNAVAILABLE_TEXT
        keyboard = _batch_keyboard(batch["id"])
    else:
        text = "Nothing was approved: " + ("; ".join(reasons) if reasons
                                            else "no request remains")
        keyboard = None
    batch["state"] = _derive_state(batch)
    _save_batch(batch)
    grant_ids = [grant["id"] for grant in grants]
    keyboard_kind = "batch" if had_transient else ""
    for message_id in batch.get("message_ids", []):
        _apply_result_edit(bridge, batch, message_id, text, keyboard,
                           grant_ids=grant_ids, keyboard_kind=keyboard_kind)


def _tap_deny(bridge, batch, user_id):
    """Deny every group in a batch and edit its card."""
    for group in batch.get("groups", []):
        dvc_consent.deny_group(group, actor=user_id, via="telegram")
    batch["state"] = _derive_state(batch)
    _save_batch(batch)
    for message_id in batch.get("message_ids", []):
        _apply_result_edit(bridge, batch, message_id,
                           "Denied; nothing was approved", None)
    count = len(batch.get("groups", []))
    logger.info("dvc_consent_card denied batch=%s repos=%s", batch["id"], count)


def _tap_each(bridge, batch):
    """Send one review card per group and remember the message ids."""
    review_ids = batch.setdefault("review_message_ids", {})
    sent_count = 0
    for group_index, group in enumerate(batch.get("groups", [])):
        text = group.get("terms", "")
        keyboard = _review_keyboard(batch["id"], group_index)
        message_id = _send_review_safely(bridge, text, keyboard)
        if message_id is None:
            continue
        review_ids[str(group_index)] = message_id
        sent_count += 1
    _save_batch(batch)
    logger.info("dvc_consent_card review_cards batch=%s sent=%s",
                batch["id"], sent_count)


def _tap_group(bridge, batch, action, index, user_id, message_id=None):
    """Approve or deny one review-card group and edit that review card."""
    group = batch.get("groups", [])[index]
    grant_ids = ()
    if action == "ar":
        result = dvc_consent.approve_group(group, actor=user_id, via="telegram",
                                           cache={})
        grant = result.get("grant")
        keyboard_kind = ""
        if grant is not None:
            text = f"Approved {group.get('repo', '')}"
            keyboard = _revoke_keyboard([grant])
            grant_ids = (grant["id"],)
        elif result.get("transient"):
            text = dvc_consent.HERMES_UNAVAILABLE_TEXT
            keyboard = _review_keyboard(batch["id"], index)
            keyboard_kind = f"review:{index}"
        else:
            reasons = sorted({str(item.get("reason", "")) for item in
                              result.get("refused", []) if item.get("reason")})
            text = f"Not approved {group.get('repo', '')}: " \
                   + ("; ".join(reasons) or "refused")
            keyboard = None
    else:
        dvc_consent.deny_group(group, actor=user_id, via="telegram")
        text = f"Denied {group.get('repo', '')}"
        keyboard = None
        keyboard_kind = ""
    batch["state"] = _derive_state(batch)
    _save_batch(batch)
    review_message_id = batch.get("review_message_ids", {}).get(str(index))
    if review_message_id is None:
        review_message_id = message_id
    if review_message_id is not None:
        _apply_result_edit(bridge, batch, review_message_id, text, keyboard,
                           grant_ids=grant_ids, keyboard_kind=keyboard_kind)


def _tap_revoke(bridge, batch, tap, target, user_id):
    """Remove one grant and re-render the card's remaining revoke buttons."""
    victim = _grant_by_id(target)
    removed = dvc_consent.revoke_grant_by_id(target, actor=user_id, via="telegram")
    remaining = _batch_grants(batch)
    text, keyboard = _approved_text_keyboard(remaining)
    _apply_result_edit(bridge, batch, tap.message_id, text, keyboard,
                       grant_ids=[grant["id"] for grant in remaining])
    if removed:
        logger.info("dvc_consent_card revoked grant=%s repo=%s", target,
                    victim.get("repo", "") if victim else "")


def _on_tap(tap, bridge=None):
    """Handle one allowlist-checked Telegram button tap from disk state."""
    # Long because: it is the single validation gate for every card button,
    # then each action hands its slow work to _start_tap and answers at once.
    bridge = bridge or _BRIDGE
    payload = getattr(tap, "payload", "")
    parsed = _parse_payload(payload)
    if parsed is None:
        _record_tap(str(payload)[:32], "", tap, None)
        logger.info("dvc_consent_card tap malformed user=%s",
                    getattr(tap, "user_id", ""))
        return "This button is not valid."
    action, target, index = parsed
    is_batch_action = action in ("all", "each", "deny", "ar", "dr")
    batch_ref = target if is_batch_action else ""
    if getattr(tap, "platform", "") != "telegram":
        _record_tap(action, batch_ref, tap, None)
        return "This button is not valid."
    if bridge is None:
        _record_tap(action, batch_ref, tap, None)
        logger.warning("dvc_consent_card tap with no active bridge user=%s",
                       getattr(tap, "user_id", ""))
        return "DVC consent is not connected to Telegram right now."
    if not _adapter_allows(bridge, tap):
        _record_tap(action, batch_ref, tap, False)
        logger.info("dvc_consent_card tap action=%s batch=%s user=%s allowed=false",
                    action, batch_ref, tap.user_id)
        return "You are not allowed to approve DVC consent."
    _record_tap(action, batch_ref, tap, True)
    logger.info("dvc_consent_card tap action=%s batch=%s user=%s allowed=true",
                action, batch_ref, tap.user_id)
    user_id = str(tap.user_id)

    message_id = getattr(tap, "message_id", None)
    if action == "revoke":
        batch = _find_batch_for_message(message_id)
        if batch is None or str(tap.chat_id) != str(batch.get("chat_id")):
            return "This approval button is not for this chat."
        _text, restore_keyboard = _approved_text_keyboard(_batch_grants(batch))
        return _start_tap(
            bridge, ("revoke", batch["id"]), message_id, restore_keyboard,
            lambda: _tap_revoke(bridge, batch, tap, target, user_id))

    batch = _get_batch(target)
    if batch is None:
        return "This approval request is no longer available."
    if str(tap.chat_id) != str(batch.get("chat_id")):
        return "This approval button is not for this chat."
    if action in ("ar", "dr"):
        groups = batch.get("groups", [])
        if index is None or not 0 <= index < len(groups):
            return "This button is not valid."
        if not _group_has_pending(groups[index]):
            return "This approval request is already answered."
        restore_keyboard = _review_keyboard(batch["id"], index)
        work = lambda: _tap_group(bridge, batch, action, index, user_id,
                                  message_id=message_id)
    elif action == "each":
        original_text = _batch_text(batch)
        restore_keyboard = _batch_keyboard(batch["id"])

        def work():
            _tap_each(bridge, batch)
            _edit_or_raise(bridge, message_id, original_text, restore_keyboard)
    elif (not _batch_has_pending(batch)
          and batch.get("state") in ("approved", "denied", "partly")):
        return "This approval request is already answered."
    else:
        restore_keyboard = _batch_keyboard(batch["id"])
        if action == "all":
            work = lambda: _tap_all(bridge, batch, user_id)
        else:
            work = lambda: _tap_deny(bridge, batch, user_id)
    # One in-flight key per batch so overlapping taps never race the card.
    return _start_tap(bridge, ("batch", target), message_id,
                      restore_keyboard, work)


# ---------- /consents ----------

def _consents_actor(source):
    """Return the caller's user id as a string, or 'local' when unavailable."""
    if source is not None:
        user_id = getattr(source, "user_id", None)
        if user_id:
            return str(user_id)
    return "local"


def _command_allowed(platform_name, source):
    """Re-check the Telegram allowlist and home chat for any non-local platform."""
    if platform_name in LOCAL_PLATFORMS:
        return True
    if platform_name != "telegram":
        return False
    if source is None or not getattr(source, "user_id", None) or _BRIDGE is None:
        return False
    chat_id = getattr(source, "chat_id", None)
    if chat_id is None or str(chat_id) != str(_BRIDGE.chat_id):
        return False
    auth = getattr(getattr(_BRIDGE, "adapter", None), "_is_callback_user_authorized", None)
    if not callable(auth):
        return False
    try:
        return bool(auth(str(source.user_id), chat_id=str(chat_id),
                         chat_type=getattr(source, "chat_type", "dm") or "dm",
                         thread_id=getattr(source, "thread_id", None),
                         user_name=getattr(source, "user_name", None)))
    except Exception:
        return False


CONSENT_CHOICES = (
    {"value": "approve", "label": "Approve"},
    {"value": "deny", "label": "Deny"},
    {"value": "later", "label": "Not now"},
)


def _prompt_groups_for_consents(requests):
    """Build one verified prompt group per repo without discarding on outages."""
    cache = {}
    grouped = {}
    notes = []
    now = time.time()
    for request in requests:
        try:
            where = dvc_consent._read_destination(
                request["cfg"], request["workdir"], cache)
        except dvc_consent.LookupUnavailable:
            notes.append(f"{request['repo']}: {dvc_consent.HERMES_UNAVAILABLE_TEXT}")
            continue
        if dvc_consent.fingerprint(where) != request["fingerprint"]:
            dvc_consent.discard_stale(
                request["id"], actor="consents", via="consents",
                reason=dvc_consent.DESTINATION_CHANGED_REASON)
            notes.append(f"{request['repo']}: {dvc_consent.DESTINATION_CHANGED_TEXT}")
            continue
        repo = dvc_consent.repo_path(request["workdir"])
        key = (os.path.normcase(repo), dvc_consent.fingerprint(where))
        grouped.setdefault(key, []).append((request, repo, where))
    groups = []
    for (_repo_key, fingerprint_value), members in sorted(
            grouped.items(), key=lambda item: item[1][0][1]):
        newest_req, real_repo, real_where = max(
            members, key=lambda item: (item[0].get("created", 0), item[0]["id"]))
        combined = dvc_consent.combine_allow(
            [item[0].get("allow", []) for item in members])
        try:
            full_terms = dvc_consent.terms(
                real_repo, newest_req["cfg"], real_where,
                newest_req["workdir"], combined, None, cache)
        except (dvc_consent.dvc_hermes.HermesReviewError, OSError):
            notes.append(f"{real_repo}: {dvc_consent.HERMES_UNAVAILABLE_TEXT}")
            continue
        groups.append({
            "repo": real_repo,
            "fingerprint": fingerprint_value,
            "allow": combined,
            "request_ids": sorted(item[0]["id"] for item in members),
            "terms": full_terms,
            "workdir": newest_req["workdir"],
            "cfg": newest_req["cfg"],
            "created": int(now),
        })
    return groups, notes


def _grant_command_for_group(group):
    """Build the terminal grant command matching one /consents prompt group."""
    cfg = group["cfg"]
    return dvc_consent.grant_command(
        group["workdir"], cfg, group["allow"],
        hermes_profile=cfg.get("hermes_profile"))


def _review_waiting_consents(requests, *, actor, via):
    """Ask Approve / Deny / Not now one repo at a time using ctx.ask_choice."""
    groups, lines = _prompt_groups_for_consents(requests)
    ask_choice = getattr(_CTX, "ask_choice", None) if _CTX is not None else None
    for index, group in enumerate(groups):
        choice = (ask_choice(group["terms"], list(CONSENT_CHOICES))
                  if callable(ask_choice) else None)
        if choice == "approve":
            result = dvc_consent.approve_group(
                group, actor=actor, via=via, cache={})
            if result.get("grant") is not None:
                lines.append(f"Approved {group['repo']}")
            elif result.get("transient"):
                lines.append(f"{group['repo']}: {dvc_consent.HERMES_UNAVAILABLE_TEXT}")
            else:
                reasons = sorted({str(item.get("reason", ""))
                                  for item in result.get("refused", [])
                                  if item.get("reason")})
                lines.append(f"Not approved {group['repo']}: "
                             + ("; ".join(reasons) or "refused"))
        elif choice == "deny":
            dvc_consent.deny_group(group, actor=actor, via=via)
            lines.append(f"Denied {group['repo']}")
        elif choice == "later":
            lines.append(f"Left waiting: {group['repo']}")
        else:
            for remaining in groups[index:]:
                command = _grant_command_for_group(remaining)
                lines.append(f"Waiting for approval: {remaining['repo']}\n"
                             f"Run this yourself in a terminal: {command}")
            break
    return "\n".join(lines) if lines else dvc_consent.pending_text()


def _cmd_consents(raw_args, *, platform="", source=None, **kwargs):
    """List grants, interactively review waiting requests, or revoke by id."""
    platform_name = (platform or "").strip().lower()
    if platform_name not in LOCAL_PLATFORMS:
        user_id = getattr(source, "user_id", None) if source is not None else None
        if not user_id:
            return "Open this from a chat so Hermes can check who you are."
        if not _command_allowed(platform_name, source):
            return "You are not allowed to view DVC approvals here."
    args = (raw_args or "").strip().split()
    if not args:
        waiting = dvc_consent.open_requests()
        if waiting:
            return _review_waiting_consents(
                waiting, actor=_consents_actor(source),
                via=platform_name or "local")
        return dvc_consent.list_grants_text()
    if args[0] == "revoke":
        if len(args) != 2:
            return "Use /consents revoke <id>."
        wanted = args[1]
        matches = [grant for grant in _scan_grants()
                   if str(grant.get("id", "")) == wanted
                   or str(grant.get("id", "")).startswith(wanted)]
        if not matches:
            return "No approval with that id."
        if len({grant["id"] for grant in matches}) > 1:
            return "That id is ambiguous; give more characters or the full id."
        match = matches[0]
        removed = dvc_consent.revoke_grant_by_id(
            match["id"], actor=_consents_actor(source), via=platform_name or "local")
        return f"Revoked {match['repo']}" if removed else "No approval with that id."
    return "Use /consents or /consents revoke <id>."
