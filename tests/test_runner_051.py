"""Regression tests for DVC 0.5.1 runner fixes (items 2, 3, 5, 7, 11)."""

import contextlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
for entry in (str(ROOT), str(ROOT / "scripts"), str(ROOT / "hooks")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import dvc_consent as consent  # noqa: E402
import dvc_goldfish as goldfish  # noqa: E402
import dvc_hermes as hermes  # noqa: E402
import dvc_report as report  # noqa: E402
import dvc_run as runner  # noqa: E402
import dvc_select as selection  # noqa: E402

LOCAL_APPROVAL = {"actor": "test-person", "via": "desktop"}


class RunnerBaseCase(unittest.TestCase):
    """Isolated temp workdir, profile, consent store, and fake Hermes reviewer."""

    def setUp(self):
        """Isolate environment, folders, consent store, and reviewer fakes."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self._make_folder("sample")
        self.profile = self._make_folder("profile")
        (self.profile / "config.yaml").write_text("model: demo\n", encoding="utf-8")
        home = str(self._make_folder("home"))
        env_updates = {
            "HOME": home,
            "USERPROFILE": home,
            "HERMES_REAL_HOME": home,
            "HERMES_HOME": str(self.profile),
            "DVC_HISTORY_DIR": str(self.root / "history"),
        }
        self.enterContext(patch.dict(os.environ, env_updates))
        for key in list(os.environ):
            if key.startswith("DVC_GOLDFISH_") or key == "DVC_TEST_MODE":
                del os.environ[key]
        for marker in ("HERMES_AGENT", "_HERMES_GATEWAY", "HERMES_KANBAN_TASK",
                       "HERMES_DELEGATED_CHILD_CONTEXT", "AI_AGENT", "CLAUDECODE",
                       "CLAUDE_CODE_ENTRYPOINT", "CODEX_CI", "CODEX_THREAD_ID",
                       "CODEX_TOOL_CALL_ID", "CODEX_SANDBOX"):
            os.environ.pop(marker, None)
        self.assertTrue(consent.consent_dir().is_relative_to(self.root))
        self.cfg = {"hermes_profile": str(self.profile), "model": "chosen by Hermes"}
        self.model = "alpha"
        self.calls = []
        self.first_reply = "PASS"
        self.after_first = None
        self.first_error = False
        self.second_error = False
        self.enterContext(patch.object(hermes, "_run_hermes", self._fake_hermes))
        self.enterContext(patch.object(
            goldfish, "_provider_call",
            side_effect=AssertionError("no external calls allowed"),
        ))
        self.enterContext(patch.object(selection, "git_ignored", return_value=set()))
        self.enterContext(patch.object(
            selection, "git_untracked", return_value=(set(), set()),
        ))
        self.enterContext(patch.object(
            selection, "git_changed_since", return_value=[],
        ))

    def _make_folder(self, name):
        """Create and return a subfolder inside the isolated test root."""
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _fake_hermes(self, profile, workdir, command, request=b""):
        """Simulate Hermes config queries and dvc-review calls offline."""
        if command[0] == "config":
            settings = {
                "auxiliary.dvc_reviewer": {"provider": "test", "model": self.model},
                "model": {"provider": "test", "default": "main"},
                "fallback_providers": [],
            }
            return json.dumps(settings[command[2]]), "", 0
        self.assertEqual(command, ["dvc-review"])
        body = json.loads(request)
        round_name = re.search(r"ROUND (\w+):", body["system"])[1]
        files = re.findall(r"^===== FILE (.+?\.py) =====", body["user"], re.M)
        current_model = self.model
        self.calls.append((current_model, files))
        if round_name == "consequence" and self.first_error:
            return "", "fixture: round one reviewer unavailable", 1
        if round_name == "consequence" and self.after_first:
            self.after_first()
        if round_name == "alternatives" and self.second_error:
            return "", "fixture: round two reviewer unavailable", 1
        verdict = self.first_reply if round_name == "consequence" else "PASS"
        reply = {
            "text": f"ROUND {round_name}: {verdict} - fixture",
            "model": "test/" + current_model,
            "tokens_in": 1,
            "tokens_out": 1,
        }
        return "DVC-REVIEW " + json.dumps(reply), "", 0

    def _approve(self, patterns=()):
        """Create and approve an isolated test consent request for the repo."""
        destination = consent.destination(self.cfg, self.repo)
        request = consent.write_request(
            self.repo, self.cfg, destination, patterns, "test",
        )
        return consent.approve_request(request["id"], **LOCAL_APPROVAL)

    def _run_pipeline(self, *flags, outputs=None, job="Add hello.py that prints hello"):
        """Invoke dvc_run.main with a mocked build step and return (code, stdout)."""
        def fake_build(folder, command):
            for name, content in (outputs or {"hello.py": "print('hello')\n"}).items():
                (folder / name).write_text(content, encoding="utf-8")
            (folder / "build-log.txt").write_text("exit: 0\n", encoding="utf-8")
            return 0

        argv = ["--workdir", str(self.repo), "--hermes-profile", str(self.profile), *flags]
        if "--review-only" not in flags:
            argv.extend(["--job", job, "--build", "fixture"])
        buffer = io.StringIO()
        with patch.object(runner, "cmd_build", fake_build), \
                contextlib.redirect_stdout(buffer):
            exit_code = runner.main(argv)
        output = buffer.getvalue()
        self.assertNotIn("CRASH:", output)
        return exit_code, output


class TestPendingOptInReasons(RunnerBaseCase):
    """Item 2: files held back for lack of an approved --allow pattern stay held back."""

    def test_excluded_untracked_file_stays_held_back_with_saved_reason(self):
        self._approve()
        (self.repo / "draft.py").write_text("print(2)\n", encoding="utf-8")
        selection.git_untracked.return_value = ({"draft.py"}, set())
        first_code, _ = self._run_pipeline("--include", "draft.py")
        self.assertEqual(first_code, 9)
        self.assertTrue(all("draft.py" not in files for _, files in self.calls))
        reasons = report.load_pending_reasons(self.repo)
        self.assertIn("draft.py", reasons)
        self.assertEqual(reasons["draft.py"], selection.NEEDS_ALLOW_REASON)
        self.calls.clear()
        second_code, _ = self._run_pipeline(outputs={"other.py": "print(3)\n"})
        self.assertEqual(second_code, 9)
        for _, files in self.calls:
            self.assertNotIn("draft.py", files)
        self.assertIn("draft.py", report.load_pending(self.repo))
        self.assertEqual(
            report.load_pending_reasons(self.repo).get("draft.py"),
            selection.NEEDS_ALLOW_REASON,
        )

    def test_held_back_file_is_sent_once_allow_pattern_covers_it(self):
        self._approve()
        (self.repo / "draft.py").write_text("print(2)\n", encoding="utf-8")
        selection.git_untracked.return_value = ({"draft.py"}, set())
        self.assertEqual(self._run_pipeline("--include", "draft.py")[0], 9)
        self._approve(patterns=["*.py"])
        self.calls.clear()
        exit_code, _ = self._run_pipeline(outputs={"other.py": "print(3)\n"})
        self.assertEqual(exit_code, 0)
        self.assertTrue(all("draft.py" in files for _, files in self.calls))
        self.assertEqual(report.load_pending(self.repo), [])

    def test_held_back_file_is_sent_when_later_build_changes_it(self):
        self._approve()
        (self.repo / "draft.py").write_text("print(2)\n", encoding="utf-8")
        selection.git_untracked.return_value = ({"draft.py"}, set())
        self.assertEqual(self._run_pipeline("--include", "draft.py")[0], 9)
        self.calls.clear()
        exit_code, _ = self._run_pipeline(outputs={"draft.py": "print('updated')\n"})
        self.assertEqual(exit_code, 0)
        self.assertTrue(all("draft.py" in files for _, files in self.calls))
        self.assertEqual(report.load_pending(self.repo), [])


class TestReviewerChangeBeforeRound(RunnerBaseCase):
    """Item 3: re-read reviewer setting before every review round."""

    def test_reviewer_change_mid_review_stops_second_send_and_keeps_grant(self):
        grant = self._approve()
        self.after_first = lambda: setattr(self, "model", "beta")
        exit_code, _ = self._run_pipeline()
        self.assertEqual([model for model, _ in self.calls], ["alpha"])
        self.assertEqual(exit_code, 4)
        self.assertIsNotNone(consent.load_grant(self.repo))
        self.assertEqual(consent.load_grant(self.repo)["id"], grant["id"])

    def test_unchanged_reviewer_sends_both_rounds_without_new_request(self):
        self._approve()
        exit_code, _ = self._run_pipeline()
        self.assertEqual(exit_code, 0)
        self.assertEqual([model for model, _ in self.calls], ["alpha", "alpha"])
        self.assertEqual(consent.open_requests(), [])


class TestPendingSurvivesOutagesAndParking(RunnerBaseCase):
    """Item 5: pending review files are saved before calls and survive outages."""

    def test_round_one_outage_keeps_pending_list(self):
        self._approve()
        self.first_error = True
        exit_code, _ = self._run_pipeline()
        self.assertEqual(exit_code, 1)
        self.assertIn("hello.py", report.load_pending(self.repo))

    def test_round_two_outage_preserves_round_one_rejection(self):
        self._approve()
        self.first_reply = "FAIL"
        self.second_error = True
        exit_code, _ = self._run_pipeline()
        self.assertEqual(exit_code, 1)
        self.assertIn("hello.py", report.load_pending(self.repo))

    def test_older_pending_file_survives_round_one_outage(self):
        self._approve()
        (self.repo / "older.py").write_text("print('old')\n", encoding="utf-8")
        report.save_pending(self.repo, ["older.py"])
        self.first_error = True
        exit_code, _ = self._run_pipeline(outputs={"new.py": "print('new')\n"})
        self.assertEqual(exit_code, 1)
        pending = report.load_pending(self.repo)
        self.assertIn("older.py", pending)
        self.assertIn("new.py", pending)

    def test_older_pending_file_survives_round_two_outage(self):
        self._approve()
        (self.repo / "older.py").write_text("print('old')\n", encoding="utf-8")
        report.save_pending(self.repo, ["older.py"])
        self.second_error = True
        exit_code, _ = self._run_pipeline(outputs={"new.py": "print('new')\n"})
        self.assertEqual(exit_code, 1)
        pending = report.load_pending(self.repo)
        self.assertIn("older.py", pending)
        self.assertIn("new.py", pending)

    def test_pending_list_saved_before_first_model_call(self):
        self._approve()
        seen_during_call = []

        def record_pending():
            seen_during_call.extend(report.load_pending(self.repo))

        self.after_first = record_pending
        exit_code, _ = self._run_pipeline()
        self.assertEqual(exit_code, 0)
        self.assertIn("hello.py", seen_during_call)
        self.assertEqual(report.load_pending(self.repo), [])

    def test_parked_run_saves_and_restores_since_and_include(self):
        (self.repo / "extra.py").write_text("print(2)\n", encoding="utf-8")
        (self.repo / "added.py").write_text("print(3)\n", encoding="utf-8")
        selection.git_changed_since.return_value = ["extra.py"]
        selection.git_untracked.return_value = ({"added.py"}, set())
        first_code, _ = self._run_pipeline("--since", "HEAD", "--include", "added.py")
        self.assertEqual(first_code, 4)
        self.assertFalse(self.calls)
        parked = runner._load_parked(self.repo)
        self.assertEqual(parked.get("since"), "HEAD")
        self.assertEqual(parked.get("include"), ["added.py"])
        self._approve(patterns=["*.py"])
        resumed_code, _ = self._run_pipeline("--review-only")
        self.assertEqual(resumed_code, 0)
        self.assertTrue(self.calls)
        self.assertIn("extra.py", self.calls[0][1])
        self.assertIn("added.py", self.calls[0][1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
