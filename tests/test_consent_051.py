"""Regression tests for consent approvals, cards, desktop prompt, and /consents.

Run from the repo root:
    python -B tests/test_consent_051.py -v
Isolates HOME/USERPROFILE/HERMES_REAL_HOME/HERMES_HOME/DVC_HISTORY_DIR so no
real ~/.dvc or ~/.hermes-home is ever touched.
"""
import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import dvc_consent as consent  # noqa: E402
import dvc_consent_cards as cards  # noqa: E402
import dvc_consent_desktop as desktop  # noqa: E402
import dvc_hermes as hermes  # noqa: E402

LOCAL = dict(actor="test-person", via="desktop")


class FakeTelegramBot:
    """In-memory Telegram bot double supporting controllable edit failures."""

    def __init__(self):
        self.screens = {}
        self.keyboards = {}
        self.sent_count = 0
        self.fail_result_edits = 0

    async def send_message(self, **message):
        """Record one sent message and return a synthetic message id."""
        self.sent_count += 1
        number = self.sent_count
        self.screens[number] = message["text"]
        self.keyboards[number] = message.get("reply_markup")
        return SimpleNamespace(message_id=number)

    async def edit_message_text(self, **message):
        """Update one recorded message unless configured to fail result edits."""
        message_id = message["message_id"]
        text = message["text"]
        if self.fail_result_edits > 0 and text != cards.CHECKING_TEXT:
            self.fail_result_edits -= 1
            raise TimeoutError("fixture: telegram edit failed")
        self.screens[message_id] = text
        self.keyboards[message_id] = message.get("reply_markup")
        return True


class FakeAdapter:
    """Minimal Telegram adapter double with configurable callback auth."""

    def __init__(self, allowed=True):
        self.allowed = allowed

    def _is_callback_user_authorized(self, *args, **kwargs):
        return self.allowed


class Consent051Tests(unittest.TestCase):
    """Tests covering desktop snapshots, card edit retries, lookup outages, chat block, and /consents."""

    def setUp(self):
        """Create isolated temp homes, fake Hermes, and a test bridge."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.folder("sample")
        self.profile = self.folder("profile")
        (self.profile / "config.yaml").write_text("model: demo\n", encoding="utf-8")
        home = str(self.folder("home"))
        self.enterContext(patch.dict(os.environ, {
            "HOME": home, "USERPROFILE": home, "HERMES_REAL_HOME": home,
            "HERMES_HOME": str(self.profile), "DVC_HISTORY_DIR": str(self.root / "history"),
        }))
        self.assertTrue(consent.consent_dir().is_relative_to(self.root))
        self.cfg = {"hermes_profile": str(self.profile), "model": "chosen by Hermes"}
        self.model = "alpha"
        self.unavailable = False
        self.bot = FakeTelegramBot()
        self.adapter = FakeAdapter(allowed=True)
        self.bridge = cards.Bridge(self.bot, self.adapter, "1", None, None, "test-boot")
        self.enterContext(patch.object(hermes, "_run_hermes", self.fake_hermes))
        self.old_bridge = cards._BRIDGE
        self.old_ctx = cards._CTX
        self.addCleanup(self._restore_cards_state)
        self.addCleanup(cards._join_taps)
        cards._BRIDGE = self.bridge
        cards._LOOKUP_RETRIES.clear() if hasattr(cards, "_LOOKUP_RETRIES") else None

    def _restore_cards_state(self):
        """Reset module globals touched by the test case."""
        cards._BRIDGE = self.old_bridge
        cards._CTX = self.old_ctx
        if hasattr(cards, "_LOOKUP_RETRIES"):
            cards._LOOKUP_RETRIES.clear()

    def folder(self, name):
        """Create and return a named subdirectory under the temp root."""
        path = self.root / name
        path.mkdir(exist_ok=True)
        return path

    def fake_hermes(self, profile, workdir, command, request=b""):
        """Serve configurable fake Hermes settings without touching real Hermes."""
        if command[0] == "config":
            if self.unavailable:
                return "", "temporarily unavailable", 1
            settings = {
                "auxiliary.dvc_reviewer": {"provider": "test", "model": self.model},
                "model": {"provider": "test", "default": "main"},
                "fallback_providers": [],
            }
            return json.dumps(settings[command[2]]), "", 0
        raise AssertionError(f"unexpected command: {command}")

    def make_request(self, folder=None, patterns=()):
        """Write one pending consent request against the fake Hermes profile."""
        folder = folder or self.repo
        where = consent.destination(self.cfg, folder)
        return consent.write_request(folder, self.cfg, where, patterns, "test")

    def tick(self, now=None):
        asyncio.run(cards._watch_once(
            self.bridge, now=(time.time() + 20 if now is None else now)))

    # ---------- Desktop page snapshot ----------

    def test_item1_approve_all_covers_only_displayed_requests_and_terms(self):
        first = self.make_request(self.repo, patterns=("src/*.py",))
        second = self.make_request(self.folder("second"), patterns=("lib/*.py",))
        page = object.__new__(desktop.DesktopHandler)
        page._send = Mock()
        page.server = SimpleNamespace(snapshots={}, snapshot_lock=None)
        html = page._listing("/nonce/")
        self.assertIn("Approve all", html)
        late = self.folder("late")
        self.make_request(late)
        self.assertNotIn(str(late), html)
        # Mutate the first request's terms on disk after rendering.
        first_path = consent.pending_dir() / f"{first['id']}.json"
        mutated = json.loads(first_path.read_text(encoding="utf-8"))
        mutated["allow"] = []
        consent._atomic_json(first_path, mutated)

        page._post("approve-all", "/nonce/")
        self.assertIsNone(consent.load_grant(late), "late arrival must not be approved")
        self.assertIsNone(consent.load_grant(self.repo), "changed allow terms must not be approved")
        self.assertIsNotNone(consent.load_grant(self.root / "second"), "unchanged displayed repo approved")
        self.assertTrue((consent.pending_dir() / f"{second['id']}.json").exists() is False)

    def test_item1_approve_all_rejects_unknown_snapshot_token(self):
        self.make_request()
        self.make_request(self.folder("second"))
        page = object.__new__(desktop.DesktopHandler)
        page._send = Mock()
        page.server = SimpleNamespace(snapshots={})
        page._form = {"snapshot": ["bogus-token"]}
        page._post("approve-all", "/nonce/")
        self.assertEqual(page._send.call_args[0][0], 409)
        self.assertEqual(len(consent.open_requests()), 2)

    # ---------- Card edit failure after approval saved ----------

    def test_item4_persistent_edit_failure_retries_only_card_update(self):
        self.make_request()
        self.tick()
        batch, = cards._all_batches()
        self.bot.fail_result_edits = 5
        real_approve = consent.approve_group
        approve_calls = 0

        def count_approve(*args, **kwargs):
            nonlocal approve_calls
            approve_calls += 1
            return real_approve(*args, **kwargs)

        tap = SimpleNamespace(payload="all:" + batch["id"], platform="telegram",
                              user_id="1", chat_id="1", message_id="1", thread_id=None)
        with patch.object(consent, "approve_group", side_effect=count_approve):
            cards._on_tap(tap, self.bridge)
            cards._join_taps()
            self.assertIsNotNone(consent.load_grant(self.repo))
            self.assertNotEqual(self.bot.screens[1], cards.DID_NOT_SAVE_TEXT)
            self.assertEqual(approve_calls, 1)
            # Clear edit failures and tick; only the card update should retry.
            self.bot.fail_result_edits = 0
            self.tick(now=time.time() + 120)
            self.assertEqual(approve_calls, 1, "retry must not re-run approve_group")
            self.assertTrue(self.bot.screens[1].startswith("Approved:"), self.bot.screens[1])

    def test_item4_review_card_edit_failure_never_says_did_not_save(self):
        self.make_request()
        self.tick()
        batch, = cards._all_batches()
        cards._tap_each(self.bridge, batch)
        batch = cards._get_batch(batch["id"])
        review_msg_id = batch["review_message_ids"]["0"]
        self.bot.fail_result_edits = 1
        tap = SimpleNamespace(payload=f"ar:{batch['id']}:0", platform="telegram",
                              user_id="1", chat_id="1", message_id=review_msg_id,
                              thread_id=None)
        cards._on_tap(tap, self.bridge)
        cards._join_taps()
        self.assertIsNotNone(consent.load_grant(self.repo))
        self.assertNotEqual(self.bot.screens[int(review_msg_id)], cards.DID_NOT_SAVE_TEXT)

    # ---------- Transient Hermes settings failure ----------

    def test_item6_transient_lookup_retries_with_growing_delay_and_keeps_request(self):
        request = self.make_request()
        self.unavailable = True
        lookups = 0
        real_hermes = self.fake_hermes

        def count_hermes(profile, workdir, command, request_bytes=b""):
            nonlocal lookups
            if command[0] == "config":
                lookups += 1
            return real_hermes(profile, workdir, command, request_bytes)

        with patch.object(hermes, "_run_hermes", side_effect=count_hermes):
            base = time.time() + 20
            self.tick(now=base)
            self.assertEqual(len(consent.open_requests()), 1)
            first_lookups = lookups
            self.assertGreater(first_lookups, 0)
            # Second failure schedules a growing backoff (> 0s).
            self.tick(now=base)
            self.assertGreater(lookups, first_lookups)
            second_lookups = lookups
            # Immediate tick before backoff elapses skips the lookup.
            self.tick(now=base + 0.5)
            self.assertEqual(lookups, second_lookups, "should wait for growing backoff delay")
            # Recover after delay elapses.
            self.unavailable = False
            self.tick(now=base + 120)
        self.assertEqual(len(self.bot.screens), 1)
        self.assertEqual(len(consent.open_requests()), 1)
        self.assertEqual(consent.open_requests()[0]["id"], request["id"])

    def test_item6_settings_unreadable_during_tap_keeps_request_and_prompts_retry(self):
        request = self.make_request()
        self.tick()
        batch, = cards._all_batches()
        self.unavailable = True
        tap = SimpleNamespace(payload="all:" + batch["id"], platform="telegram",
                              user_id="1", chat_id="1", message_id="1", thread_id=None)
        cards._on_tap(tap, self.bridge)
        cards._join_taps()
        self.assertIsNone(consent.load_grant(self.repo))
        self.assertEqual([item["id"] for item in consent.open_requests()], [request["id"]])
        self.assertIn("Hermes didn't answer", self.bot.screens[1])
        self.assertIsNotNone(self.bot.keyboards[1], "buttons must remain for tap again")
        # Recover and tap again.
        self.unavailable = False
        cards._on_tap(tap, self.bridge)
        cards._join_taps()
        self.assertIsNotNone(consent.load_grant(self.repo))

    def test_item6_real_change_marks_request_stale_only_after_successful_read(self):
        request = self.make_request()
        self.unavailable = True
        self.tick()
        self.assertEqual([item["id"] for item in consent.open_requests()], [request["id"]])
        self.unavailable = False
        self.model = "beta"
        self.tick()
        self.assertEqual(consent.open_requests(), [])
        used = json.loads((consent.used_dir() / f"{request['id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(used["used"]["outcome"], "stale")

    def test_item6_approve_request_raises_transient_error_without_marking_stale(self):
        request = self.make_request()
        self.unavailable = True
        with self.assertRaises(consent.LookupUnavailable):
            consent.approve_request(request["id"], **LOCAL)
        self.assertEqual([item["id"] for item in consent.open_requests()], [request["id"]])
        self.assertFalse((consent.used_dir() / f"{request['id']}.json").exists())

    # ---------- Shared approval message ----------

    def test_item8_approval_message_gates_card_sent_and_consents(self):
        request = self.make_request()
        where = consent.destination(self.cfg, self.repo)
        cmd = consent.grant_command(self.repo, self.cfg, hermes_profile=str(self.profile))
        expected_consents = (
            "Or type /consents in a Hermes chat. If this chat started in Telegram, "
            "approve there or start a new Hermes chat."
        )
        # No adapter, no card_sent -> never claims card sent, never mentions /consents.
        msg_none = consent.approval_message(
            str(self.repo), where, cmd, request_id=request["id"],
            wait_seconds=0, consents_available=False)
        self.assertIn(str(self.repo), msg_none)
        self.assertIn("test/alpha", msg_none)
        self.assertIn(cmd, msg_none)
        self.assertNotIn("Tap Approve in Telegram, or", msg_none)
        self.assertNotIn("/consents", msg_none)
        self.assertNotIn(expected_consents, msg_none)

        # card_sent for a DIFFERENT request must NOT trigger the Telegram line.
        consent.record_event("card_sent", batch="aaaaaaaaaaaa",
                             request_ids=["0000000000000000"], repos=1, requests=1,
                             message_id="1", boot_id="test", resent=False)
        msg_other = consent.approval_message(
            str(self.repo), where, cmd, request_id=request["id"],
            wait_seconds=0, consents_available=False)
        self.assertNotIn("Tap Approve in Telegram, or", msg_other)
        self.assertNotIn(expected_consents, msg_other)

        # card_sent for THIS request enables "Tap Approve in Telegram, or".
        consent.record_event("card_sent", batch="bbbbbbbbbbbb",
                             request_ids=[request["id"]], repos=1, requests=1,
                             message_id="2", boot_id="test", resent=False)
        msg_sent = consent.approval_message(
            str(self.repo), where, cmd, request_id=request["id"],
            wait_seconds=0, consents_available=True)
        self.assertIn("Tap Approve in Telegram, or", msg_sent)
        self.assertIn(cmd, msg_sent)
        self.assertIn(expected_consents, msg_sent)

    def test_item8_card_sent_event_records_request_ids(self):
        request = self.make_request()
        self.tick()
        self.assertTrue(consent.card_sent_for_request(request["id"]))

    def test_item8_request_cli_uses_shared_message_without_fake_card_claim(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = consent.main([
                "request", "--workdir", str(self.repo),
                "--hermes-profile", str(self.profile),
            ])
        self.assertEqual(code, 4)
        text = out.getvalue()
        self.assertIn("NEEDS CONSENT", text)
        self.assertIn("dvc_consent.py\" grant --workdir", text)
        self.assertNotIn("Tap Approve in Telegram, or", text)
        self.assertNotIn("phone card sent", text.lower())

    def test_wait_for_card_sent_waits_past_12s_and_stops_on_card_sent(self):
        request = self.make_request()
        consent._atomic_json(
            consent.consent_dir() / "adapter-status.json",
            {"available": True, "reason": "ok"},
        )
        real_time = consent.time.time

        class FakeClock:
            def __init__(self):
                self.now = 0.0
                self.recorded = False

            def time(self):
                return real_time()

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds
                if not self.recorded and self.now >= 15.0:
                    self.recorded = True
                    consent.record_event("card_sent", request_ids=[request["id"]])

        clock = FakeClock()
        with patch.object(consent, "time", clock):
            found = consent.wait_for_card_sent(request["id"])
        self.assertTrue(found)
        self.assertGreaterEqual(clock.now, 15.0)
        self.assertLess(clock.now, 16.0)
        self.assertEqual(consent.CARD_WAIT_SECONDS, 30)

    def test_wait_for_card_sent_does_not_wait_without_telegram(self):
        request = self.make_request()
        calls = []

        class RecordingClock:
            def monotonic(self):
                calls.append("monotonic")
                return 0.0

            def sleep(self, seconds):
                calls.append(("sleep", seconds))

        status_path = consent.consent_dir() / "adapter-status.json"
        for label, status in (
            ("missing", None),
            ("unavailable", {"available": False, "reason": "no telegram"}),
        ):
            with self.subTest(status=label):
                calls.clear()
                if status is None:
                    status_path.unlink(missing_ok=True)
                else:
                    consent._atomic_json(status_path, status)
                with patch.object(consent, "time", RecordingClock()):
                    self.assertFalse(consent.wait_for_card_sent(request["id"]))
                self.assertEqual(calls, [])

    # ---------- /consents interactive choice ----------

    def test_item9_consents_typed_approve_is_always_refused(self):
        request = self.make_request()
        ask = Mock(return_value="approve")
        cards._CTX = SimpleNamespace(ask_choice=ask)
        source = SimpleNamespace(user_id="1", chat_id="1", chat_type="dm", thread_id=None)
        for bad_args in ("approve", f"approve {request['id']}", "yes", "deny", "  APPROVE "):
            reply = cards._cmd_consents(bad_args, platform="telegram", source=source)
            self.assertIn("Use /consents", reply)
        ask.assert_not_called()
        self.assertIsNone(consent.load_grant(self.repo))
        self.assertEqual(len(consent.open_requests()), 1)

    def test_item9_consents_asks_one_repo_at_a_time_with_full_terms(self):
        first = self.make_request(self.repo)
        second_repo = self.folder("second")
        second = self.make_request(second_repo)
        third_repo = self.folder("third")
        third = self.make_request(third_repo)
        questions = []

        def fake_ask(question, choices):
            questions.append((question, choices))
            if str(self.repo) in question:
                return "approve"
            if str(second_repo) in question:
                return "deny"
            return "later"

        cards._CTX = SimpleNamespace(ask_choice=fake_ask)
        source = SimpleNamespace(user_id="1", chat_id="1", chat_type="dm", thread_id=None)
        reply = cards._cmd_consents("", platform="telegram", source=source)
        self.assertEqual(len(questions), 3)
        self.assertIn(first["terms"], questions[0][0])
        self.assertIn(second["terms"], questions[1][0])
        self.assertIn(third["terms"], questions[2][0])
        self.assertIsNotNone(consent.load_grant(self.repo))
        self.assertIsNone(consent.load_grant(second_repo))
        used_second = json.loads((consent.used_dir() / f"{second['id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(used_second["used"]["outcome"], "denied")
        self.assertEqual([item["id"] for item in consent.open_requests()], [third["id"]])
        self.assertIn("Approved", reply)
        self.assertIn("Denied", reply)

    def test_item9_consents_none_choice_changes_nothing_and_prints_command(self):
        request = self.make_request()
        cards._CTX = SimpleNamespace(ask_choice=Mock(return_value=None))
        source = SimpleNamespace(user_id="1", chat_id="1", chat_type="dm", thread_id=None)
        reply = cards._cmd_consents("", platform="telegram", source=source)
        self.assertIsNone(consent.load_grant(self.repo))
        self.assertEqual([item["id"] for item in consent.open_requests()], [request["id"]])
        self.assertIn("dvc_consent.py\" grant --workdir", reply)

    def test_item9_consents_unauthorized_sender_never_gets_choice(self):
        self.make_request()
        self.adapter.allowed = False
        ask = Mock(return_value="approve")
        cards._CTX = SimpleNamespace(ask_choice=ask)
        source = SimpleNamespace(user_id="999", chat_id="1", chat_type="dm", thread_id=None)
        reply = cards._cmd_consents("", platform="telegram", source=source)
        self.assertEqual(reply, "You are not allowed to view DVC approvals here.")
        ask.assert_not_called()
        self.assertIsNone(consent.load_grant(self.repo))

    def test_item9_consents_transient_settings_failure_keeps_request(self):
        request = self.make_request()
        self.unavailable = True
        cards._CTX = SimpleNamespace(ask_choice=Mock(return_value="approve"))
        source = SimpleNamespace(user_id="1", chat_id="1", chat_type="dm", thread_id=None)
        reply = cards._cmd_consents("", platform="telegram", source=source)
        self.assertIsNone(consent.load_grant(self.repo))
        self.assertEqual([item["id"] for item in consent.open_requests()], [request["id"]])
        self.assertIn("Hermes didn't answer", reply)

    def test_item9_consents_rejects_non_telegram_remote_platform(self):
        self.make_request()
        ask = Mock(return_value="approve")
        cards._CTX = SimpleNamespace(ask_choice=ask)
        source = SimpleNamespace(user_id="1", chat_id="1", chat_type="dm", thread_id=None)
        reply = cards._cmd_consents("", platform="discord", source=source)
        self.assertEqual(reply, "You are not allowed to view DVC approvals here.")
        ask.assert_not_called()
        self.assertIsNone(consent.load_grant(self.repo))

    # ---------- /consents mention gated on Hermes install ----------

    def test_approval_message_mentions_consents_in_hermes_without_adapter_status(self):
        """When installed in Hermes with no adapter-status.json, /consents is still mentioned."""
        request = self.make_request()
        where = consent.destination(self.cfg, self.repo)
        cmd = consent.grant_command(self.repo, self.cfg, hermes_profile=str(self.profile))
        status_path = consent.consent_dir() / "adapter-status.json"
        self.assertFalse(status_path.exists())
        with patch.object(hermes, "installed_in", return_value=self.profile):
            msg = consent.approval_message(
                str(self.repo), where, cmd, request_id=request["id"], wait_seconds=0)
        self.assertIn(
            "Or type /consents in a Hermes chat. If this chat started in Telegram, "
            "approve there or start a new Hermes chat.",
            msg,
        )
        self.assertNotIn("Tap Approve in Telegram, or", msg)

    def test_approval_message_mentions_consents_in_hermes_when_telegram_unavailable(self):
        """When installed in Hermes with Telegram unavailable, /consents is still mentioned."""
        request = self.make_request()
        where = consent.destination(self.cfg, self.repo)
        cmd = consent.grant_command(self.repo, self.cfg, hermes_profile=str(self.profile))
        consent._atomic_json(
            consent.consent_dir() / "adapter-status.json",
            {"available": False, "reason": "home channel chat id missing"},
        )
        with patch.object(hermes, "installed_in", return_value=self.profile):
            msg = consent.approval_message(
                str(self.repo), where, cmd, request_id=request["id"], wait_seconds=0)
        self.assertIn("/consents", msg)
        self.assertIn("phone approval is not available", msg)
        self.assertNotIn("Tap Approve in Telegram, or", msg)

        consent.record_event("card_sent", request_ids=[request["id"]])
        with patch.object(hermes, "installed_in", return_value=self.profile):
            msg_sent = consent.approval_message(
                str(self.repo), where, cmd, request_id=request["id"], wait_seconds=0)
        self.assertIn("/consents", msg_sent)
        self.assertIn("Tap Approve in Telegram, or", msg_sent)

    def test_approval_message_omits_consents_outside_hermes(self):
        """An install outside Hermes never mentions /consents regardless of adapter-status."""
        request = self.make_request()
        where = {"route": "direct", "base_url": "https://example.invalid", "model": "demo"}
        cmd = consent.grant_command(self.repo, where)
        with patch.object(hermes, "installed_in", return_value=None):
            msg_none = consent.approval_message(
                str(self.repo), where, cmd, request_id=request["id"], wait_seconds=0)
            consent._atomic_json(
                consent.consent_dir() / "adapter-status.json",
                {"available": False, "reason": "no telegram"},
            )
            msg_false = consent.approval_message(
                str(self.repo), where, cmd, request_id=request["id"], wait_seconds=0)
            consent._atomic_json(
                consent.consent_dir() / "adapter-status.json",
                {"available": True, "reason": "ok"},
            )
            msg_true = consent.approval_message(
                str(self.repo), where, cmd, request_id=request["id"], wait_seconds=0)
        for text in (msg_none, msg_false, msg_true):
            self.assertNotIn("/consents", text)
            self.assertNotIn("Tap Approve in Telegram, or", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
