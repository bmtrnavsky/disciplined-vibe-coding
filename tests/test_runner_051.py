"""Regression tests for unattended runner consent, review, and gate behavior."""

import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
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
import spec_lock  # noqa: E402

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

    def _run_pipeline(self, *flags, outputs=None, job="Add hello.py that prints hello",
                      allow_thin_spec=True):
        """Invoke dvc_run.main with a mocked build step and return (code, stdout)."""
        def fake_build(folder, command):
            for name, content in (outputs or {"hello.py": "print('hello')\n"}).items():
                (folder / name).write_text(content, encoding="utf-8")
            (folder / "build-log.txt").write_text("exit: 0\n", encoding="utf-8")
            return 0

        argv = ["--workdir", str(self.repo), "--hermes-profile", str(self.profile)]
        if allow_thin_spec and "--allow-thin-spec" not in flags and "--review-only" not in flags:
            argv.append("--allow-thin-spec")
        argv.extend(flags)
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
    """Files held back for lack of an approved --allow pattern stay held back."""

    def test_excluded_untracked_file_stays_held_back_with_saved_reason(self):
        self._approve()
        (self.repo / "draft.py").write_text("print(2)\n", encoding="utf-8")
        selection.git_untracked.return_value = ({"draft.py"}, set())
        first_code, _ = self._run_pipeline("--include", "draft.py")
        self.assertEqual(first_code, 9)
        self.assertTrue(all("draft.py" not in files for _, files in self.calls))
        reasons = report.load_pending_reasons(self.repo)
        self.assertIn("draft.py", reasons)
        self.assertEqual(reasons["draft.py"], selection.NEEDS_OPT_IN_REASON)
        self.calls.clear()
        second_code, _ = self._run_pipeline(outputs={"other.py": "print(3)\n"})
        self.assertEqual(second_code, 9)
        for _, files in self.calls:
            self.assertNotIn("draft.py", files)
        self.assertIn("draft.py", report.load_pending(self.repo))
        self.assertEqual(
            report.load_pending_reasons(self.repo).get("draft.py"),
            selection.NEEDS_OPT_IN_REASON,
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

    def test_tracked_since_file_excluded_by_narrow_allow_runs_under_repo_wide_grant(self):
        self._approve(patterns=["app.py"])
        (self.repo / "tracked.py").write_text("print(2)\n", encoding="utf-8")
        selection.git_changed_since.return_value = ["tracked.py"]
        first_code, _ = self._run_pipeline("--since", "HEAD", outputs={"app.py": "print(1)\n"})
        self.assertEqual(first_code, 9)
        self.assertEqual(
            report.load_pending_reasons(self.repo).get("tracked.py"),
            selection.NEEDS_ALLOW_REASON,
        )
        selection.git_changed_since.return_value = []
        self._approve(patterns=())
        self.calls.clear()
        second_code, _ = self._run_pipeline(outputs={"app.py": "print(3)\n"})
        self.assertEqual(second_code, 0)
        self.assertTrue(all("tracked.py" in files for _, files in self.calls))
        self.assertEqual(report.load_pending(self.repo), [])


class TestReviewerChangeBeforeRound(RunnerBaseCase):
    """Re-read reviewer setting before every review round."""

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
    """Pending review files are saved before calls and survive outages."""

    def test_round_one_outage_keeps_pending_list(self):
        self._approve()
        self.first_error = True
        exit_code, _ = self._run_pipeline()
        self.assertEqual(exit_code, 1)
        self.assertIn("hello.py", report.load_pending(self.repo))
        self.assertEqual(
            report.load_pending_reasons(self.repo).get("hello.py"),
            runner.PENDING_REVIEW_REASON,
        )

    def test_round_two_outage_preserves_round_one_rejection(self):
        self._approve()
        self.first_reply = "FAIL"
        self.second_error = True
        exit_code, _ = self._run_pipeline()
        self.assertEqual(exit_code, 1)
        self.assertIn("hello.py", report.load_pending(self.repo))
        self.assertEqual(
            report.load_pending_reasons(self.repo).get("hello.py"),
            runner.PENDING_REVIEW_REASON,
        )

    def test_review_failure_records_failed_reason(self):
        self._approve()
        self.first_reply = "FAIL"
        exit_code, _ = self._run_pipeline()
        self.assertEqual(exit_code, 1)
        self.assertIn("hello.py", report.load_pending(self.repo))
        self.assertEqual(
            report.load_pending_reasons(self.repo).get("hello.py"),
            runner.FAILED_REVIEW_REASON,
        )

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


class TestSpecSectionsCheck(RunnerBaseCase):
    """Require filled Consequences and Alternatives considered sections."""

    def _write_spec(self, content):
        """Write .pipeline/to-spec.md in the isolated repo workdir."""
        spec = self.repo / ".pipeline" / "to-spec.md"
        spec.parent.mkdir(parents=True, exist_ok=True)
        spec.write_text(content, encoding="utf-8")
        return spec

    def test_thin_spec_stops_setup_needed_with_template(self):
        self._approve()
        exit_code, output = self._run_pipeline(allow_thin_spec=False)
        self.assertEqual(exit_code, 7)
        self.assertIn("SETUP NEEDED", output)
        self.assertIn("Consequences", output)
        self.assertIn("Alternatives considered", output)
        self.assertIn("## Consequences", output)
        self.assertIn("## Alternatives considered", output)
        self.assertFalse((self.repo / "hello.py").exists())
        self.assertFalse(self.calls)
        report_text = (self.repo / ".pipeline" / "run-report.md").read_text(encoding="utf-8")
        self.assertIn("Result: SETUP NEEDED", report_text)
        self.assertNotIn("Result: FAILED", report_text)

    def test_partial_spec_names_only_missing_section(self):
        self._approve()
        self._write_spec(
            "# To-spec (micro)\n\n"
            "Job: Add hello.py that prints hello\n\n"
            "rung: micro-spec\n\n"
            "## Consequences\n"
            "- Adds one new script with no existing caller impact.\n\n"
            "## Alternatives considered\n"
            "- [TODO]\n"
        )
        exit_code, output = self._run_pipeline(allow_thin_spec=False)
        self.assertEqual(exit_code, 7)
        self.assertIn("Alternatives considered", output)
        self.assertNotIn("missing: Consequences", output)
        self.assertFalse(self.calls)

    def test_caller_spec_with_both_sections_kept_without_grilled_by(self):
        self._approve()
        original = (
            "# To-spec (micro)\n\n"
            "Job: Add hello.py that prints hello\n\n"
            "rung: micro-spec\n\n"
            "CALLER-SPEC-MARKER\n\n"
            "## Consequences\n"
            "- Adds hello.py; no existing files change.\n\n"
            "## Alternatives considered\n"
            "- Could print from an existing module, but a dedicated file is cleaner.\n"
        )
        spec = self._write_spec(original)
        exit_code, _ = self._run_pipeline(allow_thin_spec=False)
        self.assertEqual(exit_code, 0)
        self.assertIn("CALLER-SPEC-MARKER", spec.read_text(encoding="utf-8"))
        self.assertTrue(self.calls)

    def test_caller_spec_with_both_sections_still_enforces_g1_job_match(self):
        self._approve()
        self._write_spec(
            "# To-spec (micro)\n\n"
            "Job: Different unrelated task\n\n"
            "rung: micro-spec\n\n"
            "## Consequences\n"
            "- Adds hello.py.\n\n"
            "## Alternatives considered\n"
            "- Inline print instead of a file.\n"
        )
        exit_code, output = self._run_pipeline(allow_thin_spec=False)
        self.assertEqual(exit_code, 1)
        self.assertIn("G1", output)
        self.assertFalse(self.calls)

    def test_allow_thin_spec_restores_old_behavior(self):
        self._approve()
        exit_code, _ = self._run_pipeline("--allow-thin-spec")
        self.assertEqual(exit_code, 0)
        self.assertTrue(self.calls)

    def test_pasted_template_prompts_still_stop_setup_needed(self):
        """Pasting spec_sections_template unchanged must still stop with exit 7 (SETUP NEEDED)."""
        import dvc_gates
        self._approve()
        template = dvc_gates.spec_sections_template()
        self._write_spec(
            "# To-spec (micro)\n\n"
            "Job: Add hello.py that prints hello\n\n"
            "rung: micro-spec\n\n"
            + template + "\n"
        )
        exit_code, output = self._run_pipeline(allow_thin_spec=False)
        self.assertEqual(exit_code, 7, output)
        self.assertIn("SETUP NEEDED", output)
        self.assertIn("Consequences", output)
        self.assertIn("Alternatives considered", output)
        self.assertFalse(self.calls)

        # Single section containing only the prompt (different spacing/case) also fails.
        self._write_spec(
            "# To-spec (micro)\n\n"
            "Job: Add hello.py that prints hello\n\n"
            "rung: micro-spec\n\n"
            "## Consequences\n"
            "- Adds hello.py with no impact on existing callers.\n\n"
            "## Alternatives considered\n"
            "*   WHAT ELSE solves this, and why is this option stronger?  \n"
        )
        partial_code, partial_output = self._run_pipeline(allow_thin_spec=False)
        self.assertEqual(partial_code, 7, partial_output)
        self.assertIn("Alternatives considered", partial_output)
        self.assertNotIn("missing: Consequences", partial_output)
        self.assertFalse(self.calls)


class TestRunnerStageLogWithDoneHook(RunnerBaseCase):
    """Runner logs real gate results so dvc_done allows passing jobs only."""

    def _done_decision(self, task_id, started_at):
        """Invoke hooks/dvc_done.decide for kanban_complete on this repo."""
        import dvc_done
        payload = {
            "hook_event_name": "pre_tool_call",
            "tool_name": "kanban_complete",
            "cwd": str(self.repo),
            "tool_input": {"task_id": task_id},
        }
        with patch.object(dvc_done, "_card_started_at", return_value=started_at), \
                patch.object(dvc_done, "_which_git", return_value=None):
            return dvc_done.decide(payload)

    def test_passing_runner_job_completes_with_done_hook_on(self):
        import time
        started_at = time.time() - 2
        self._approve()
        exit_code, _ = self._run_pipeline("--allow-thin-spec")
        self.assertEqual(exit_code, 0)
        stage_log = self.repo / ".pipeline" / "stages.jsonl"
        self.assertTrue(stage_log.is_file())
        entries = [json.loads(line) for line in stage_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        stages_in_order = [entry["stage"] for entry in entries]
        self.assertEqual(stages_in_order[:5], ["Define", "Economy", "Plan", "Build", "Teardown"])
        self.assertEqual(stages_in_order[-1], "Verify")
        self.assertTrue(all(entry["result"] == "PASS" for entry in entries))
        decision = self._done_decision("card-pass", started_at)
        self.assertEqual(decision, {})

    def test_failing_runner_job_is_still_refused_by_done_hook(self):
        import time
        started_at = time.time() - 2
        self._approve()
        self.first_reply = "FAIL"
        exit_code, _ = self._run_pipeline("--allow-thin-spec")
        self.assertEqual(exit_code, 1)
        stage_log = self.repo / ".pipeline" / "stages.jsonl"
        self.assertTrue(stage_log.is_file())
        entries = [json.loads(line) for line in stage_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertTrue(any(entry["stage"] == "Teardown" and entry["result"] == "FAIL" for entry in entries))
        self.assertFalse(any(entry["stage"] == "Verify" and entry["result"] == "PASS" for entry in entries))
        decision = self._done_decision("card-fail", started_at)
        self.assertEqual(decision.get("action"), "block")

    def _lock_spec(self, folder):
        """Write a to-spec in ``folder`` and lock it for Define PASS records."""
        spec = folder / ".pipeline" / "to-spec.md"
        spec.parent.mkdir(parents=True, exist_ok=True)
        spec.write_text("# To-spec (micro)\n\nJob: probe\n", encoding="utf-8")
        self.assertEqual(spec_lock.cmd_lock(str(folder), ".pipeline/to-spec.md"), 0)

    def test_interactive_and_missing_run_id_still_require_pre_build_teardown(self):
        import dvc_stage
        interactive_dir = self._make_folder("interactive")
        self._lock_spec(interactive_dir)
        for stage, gate in (("Define", "G1"), ("Economy", "G2"), ("Plan", "G3"),
                            ("Build", "G5"), ("Teardown", "G4"), ("Verify", "G7")):
            dvc_stage.log(interactive_dir, stage, gate, "PASS", "out of order")
        passed, reason = dvc_stage.check(interactive_dir)
        self.assertFalse(passed)
        self.assertIn("pre-build gate", reason)

        spoof_dir = self._make_folder("spoof")
        self._lock_spec(spoof_dir)
        for stage, gate in (("Define", "G1"), ("Economy", "G2"), ("Plan", "G3"),
                            ("Build", "G5"), ("Teardown", "G4"), ("Verify", "G7")):
            dvc_stage.log(spoof_dir, stage, gate, "PASS", "no run id", mode="headless")
        spoof_passed, spoof_reason = dvc_stage.check(spoof_dir)
        self.assertFalse(spoof_passed)
        self.assertIn("pre-build gate", spoof_reason)

    def test_headless_check_before_uses_headless_stage_order(self):
        import dvc_stage
        headless_dir = self._make_folder("headless-before")
        self._lock_spec(headless_dir)
        for stage, gate in (("Define", "G1"), ("Economy", "G2"), ("Plan", "G3")):
            dvc_stage.log(headless_dir, stage, gate, "PASS", "ok",
                          mode="headless", run_id="run-1")
        passed, reason = dvc_stage.check(headless_dir, before="Build")
        self.assertTrue(passed, reason)
        self.assertIn("3 stage(s)", reason)
        teardown_ok, teardown_reason = dvc_stage.check(headless_dir, before="Teardown")
        self.assertFalse(teardown_ok)
        self.assertIn("Build", teardown_reason)
        dvc_stage.log(headless_dir, "Build", "G5", "PASS", "built",
                      mode="headless", run_id="run-1")
        teardown_ok, teardown_reason = dvc_stage.check(headless_dir, before="Teardown")
        self.assertTrue(teardown_ok, teardown_reason)
        self.assertIn("4 stage(s)", teardown_reason)

    def test_park_for_consent_prints_shared_approval_message_truthfully(self):
        """Parking for consent prints the shared approval block and gates Telegram on card_sent."""
        exit_code, output = self._run_pipeline("--allow-thin-spec")
        self.assertEqual(exit_code, 4, output)
        self.assertIn(f"Repo: {consent.repo_path(self.repo)}", output)
        self.assertIn("Reviewer model: test/alpha", output)
        self.assertIn('dvc_consent.py" grant --workdir', output)
        self.assertIn("--review-only", output)
        self.assertNotIn("Tap Approve in Telegram, or", output)

        waiting = consent.open_requests()
        self.assertEqual(len(waiting), 1, waiting)
        request = waiting[0]
        consent.record_event("card_sent", request_ids=[request["id"]])
        exit_code_two, output_two = self._run_pipeline("--review-only")
        self.assertEqual(exit_code_two, 4, output_two)
        self.assertIn("Tap Approve in Telegram, or", output_two)
        self.assertIn(f"Request: {request['id']}", output_two)


class TestAutoFiledAndDeduplicatedConsentRequests(RunnerBaseCase):
    """Unapproved runs file one waiting request and reuse duplicates."""

    def test_needs_consent_run_files_one_waiting_request_and_reuses_it(self):
        """An unapproved run writes exactly one pending request, no grant, and reuses it."""
        exit_code, output = self._run_pipeline("--allow-thin-spec")
        self.assertEqual(exit_code, 4, output)
        self.assertIsNone(consent.load_grant(self.repo))
        waiting = consent.open_requests()
        self.assertEqual(len(waiting), 1, waiting)
        first_request = waiting[0]
        self.assertIn(f"Request: {first_request['id']}", output)
        self.assertEqual(first_request["repo"], consent.repo_path(self.repo))
        self.assertEqual(first_request["cfg"]["hermes_profile"], os.path.realpath(self.profile))
        self.assertEqual(first_request["allow"], [])

        exit_code_two, output_two = self._run_pipeline("--review-only")
        self.assertEqual(exit_code_two, 4, output_two)
        self.assertIsNone(consent.load_grant(self.repo))
        waiting_after = consent.open_requests()
        self.assertEqual([item["id"] for item in waiting_after], [first_request["id"]])
        self.assertIn(f"Request: {first_request['id']}", output_two)

    def test_dvc_consent_request_reuses_matching_open_request(self):
        """Repeated consent request calls reuse a matching waiting request instead of duplicating."""
        buf_one = io.StringIO()
        with contextlib.redirect_stdout(buf_one):
            code_one = consent.main([
                "request", "--workdir", str(self.repo),
                "--hermes-profile", str(self.profile),
            ])
        self.assertEqual(code_one, 4)
        waiting_one = consent.open_requests()
        self.assertEqual(len(waiting_one), 1)

        buf_two = io.StringIO()
        with contextlib.redirect_stdout(buf_two):
            code_two = consent.main([
                "request", "--workdir", str(self.repo),
                "--hermes-profile", str(self.profile),
            ])
        self.assertEqual(code_two, 4)
        waiting_two = consent.open_requests()
        self.assertEqual([item["id"] for item in waiting_two], [waiting_one[0]["id"]])
        self.assertIn(f"Request: {waiting_one[0]['id']}", buf_two.getvalue())
        self.assertIsNone(consent.load_grant(self.repo))

        other_repo = self._make_folder("other-repo")
        buf_three = io.StringIO()
        with contextlib.redirect_stdout(buf_three):
            code_three = consent.main([
                "request", "--workdir", str(other_repo),
                "--hermes-profile", str(self.profile),
            ])
        self.assertEqual(code_three, 4)
        self.assertEqual(len(consent.open_requests()), 2)

    def test_find_and_request_require_matching_allow_patterns(self):
        """Matching open request reuse requires normalized allow patterns to match."""
        where = consent.destination(self.cfg, self.repo)
        repo = consent.repo_path(self.repo)
        first = consent.write_request(self.repo, self.cfg, where, ["src/*.py"], "test")
        self.assertIsNone(consent.find_open_request(repo, where, []))
        self.assertIsNone(consent.find_open_request(repo, where, ["docs/*.md"]))
        matched = consent.find_open_request(repo, where, ["src\\*.py", "src/*.py"])
        self.assertIsNotNone(matched)
        self.assertEqual(matched["id"], first["id"])

        # CLI request with a different allow list must write a new request, not reuse first.
        buf_diff = io.StringIO()
        with contextlib.redirect_stdout(buf_diff):
            code_diff = consent.main([
                "request", "--workdir", str(self.repo),
                "--hermes-profile", str(self.profile),
                "--allow", "docs/*.md",
            ])
        self.assertEqual(code_diff, 4)
        waiting_after_diff = consent.open_requests()
        self.assertEqual(len(waiting_after_diff), 2)
        second = [item for item in waiting_after_diff if item["id"] != first["id"]][0]
        self.assertEqual(second["allow"], ["docs/*.md"])

        # CLI request with empty allow list must not reuse either patterned request.
        buf_empty = io.StringIO()
        with contextlib.redirect_stdout(buf_empty):
            code_empty = consent.main([
                "request", "--workdir", str(self.repo),
                "--hermes-profile", str(self.profile),
            ])
        self.assertEqual(code_empty, 4)
        self.assertEqual(len(consent.open_requests()), 3)

        # CLI request with normalized-equivalent allow list reuses first.
        buf_same = io.StringIO()
        with contextlib.redirect_stdout(buf_same):
            code_same = consent.main([
                "request", "--workdir", str(self.repo),
                "--hermes-profile", str(self.profile),
                "--allow", "src\\*.py",
            ])
        self.assertEqual(code_same, 4)
        self.assertEqual(len(consent.open_requests()), 3)
        self.assertIn(f"Request: {first['id']}", buf_same.getvalue())

    def test_needs_consent_run_preserves_existing_grant_allow_patterns(self):
        """An expired grant's allow patterns carry into the waiting request filed by dvc_run."""
        where = consent.destination(self.cfg, self.repo)
        (self.repo / "src").mkdir(exist_ok=True)
        consent.save_grant(self.repo, where, globs=("src/*.py",), until=1)
        exit_code, output = self._run_pipeline(
            "--allow-thin-spec", outputs={"src/app.py": "print('hello')\n"})
        self.assertEqual(exit_code, 4, output)
        waiting = consent.open_requests()
        self.assertEqual(len(waiting), 1, waiting)
        self.assertEqual(waiting[0]["allow"], ["src/*.py"])
        self.assertIn('--allow "src/*.py"', output)

    def test_needs_consent_end_to_end_visible_to_telegram_desktop_and_consents(self):
        """One unapproved run request is visible to Telegram cards, desktop route, and /consents."""
        import asyncio
        import time
        from types import SimpleNamespace
        import dvc_consent_cards as cards
        import dvc_consent_desktop as desktop_page
        import dvc_desktop_routes as desktop_routes

        class FakeBot:
            """In-memory Telegram bot recording sent approval cards."""

            def __init__(self):
                """Initialize the empty list of sent messages."""
                self.sent = []

            async def send_message(self, **message):
                """Record one sent message and return a synthetic message id."""
                self.sent.append(message)
                return SimpleNamespace(message_id=len(self.sent))

        class FakeAdapter:
            """Minimal Telegram adapter allowing the test user id."""

            def _is_callback_user_authorized(self, *args, **kwargs):
                """Allow callback interactions in this isolated test."""
                return True

        exit_code, output = self._run_pipeline("--allow-thin-spec")
        self.assertEqual(exit_code, 4, output)
        self.assertIsNone(consent.load_grant(self.repo))
        waiting = consent.open_requests()
        self.assertEqual(len(waiting), 1, waiting)
        req_id = waiting[0]["id"]

        # Telegram watcher/card path sees the single request.
        bot = FakeBot()
        bridge = cards.Bridge(bot, FakeAdapter(), "1", None, None, "test-boot")
        old_bridge, old_ctx = cards._BRIDGE, cards._CTX
        self.addCleanup(lambda: setattr(cards, "_BRIDGE", old_bridge))
        self.addCleanup(lambda: setattr(cards, "_CTX", old_ctx))
        cards._BRIDGE = bridge
        asyncio.run(cards._watch_once(bridge, now=time.time() + 20))
        self.assertEqual(len(bot.sent), 1)
        self.assertTrue(consent.card_sent_for_request(req_id))

        # Desktop read-only route and standalone desktop page both see it.
        api_items = desktop_routes.list_waiting_requests()
        self.assertEqual([item["id"] for item in api_items], [req_id])
        page = object.__new__(desktop_page.DesktopHandler)
        page.server = SimpleNamespace(snapshots={}, snapshot_lock=None)
        html = page._listing("/nonce/")
        self.assertIn(consent.repo_path(self.repo), html)

        # /consents sees it, shows full terms, and approval lets --review-only finish.
        seen_questions = []

        def fake_ask(question, _choices):
            """Record the prompt text and approve it."""
            seen_questions.append(question)
            return "approve"

        cards._CTX = SimpleNamespace(ask_choice=fake_ask)
        source = SimpleNamespace(user_id="1", chat_id="1", chat_type="dm", thread_id=None)
        reply = cards._cmd_consents("", platform="telegram", source=source)
        self.assertEqual(len(seen_questions), 1)
        self.assertIn(waiting[0]["terms"], seen_questions[0])
        self.assertIn("Approved", reply)

        resumed_code, resumed_output = self._run_pipeline("--review-only")
        self.assertEqual(resumed_code, 0, resumed_output)
        self.assertTrue(self.calls)

    def _assert_park_fallback_recovers_on_review_only(self, error_patch_target, error):
        """Verify parking survives a find-or-file error and --review-only skips rebuild."""
        with patch(error_patch_target, side_effect=error):
            exit_code, output = self._run_pipeline("--allow-thin-spec")
        self.assertEqual(exit_code, 4, output)
        parked_path = runner._parked_path(self.repo)
        self.assertTrue(parked_path.is_file(), f"missing parked file: {parked_path}")
        parked = runner._load_parked(self.repo)
        self.assertIsNotNone(parked)
        self.assertEqual(parked["job"], "Add hello.py that prints hello")
        self.assertIn("hello.py", parked["changed"])
        self.assertIn("STOP: NEEDS CONSENT — waiting for approval.", output)
        self.assertIn(f"Repo: {consent.repo_path(self.repo)}", output)
        self.assertIn('dvc_consent.py" grant --workdir', output)
        self.assertIn("--review-only", output)
        self.assertIsNone(re.search(r"^Request:\s+", output, re.M), output)
        fallback_lines = [
            line for line in output.splitlines()
            if "could not be filed" in line
        ]
        self.assertEqual(len(fallback_lines), 1, output)
        self.assertIn("dvc_consent.py", fallback_lines[0])
        self.assertIn("request", fallback_lines[0])
        self.assertIn(str(self.repo.resolve()), fallback_lines[0])
        self.assertFalse(self.calls)

        self._approve()
        build_calls = []

        def forbid_build(folder, command):
            build_calls.append(command)
            raise AssertionError("build command must not re-run during --review-only")

        buffer = io.StringIO()
        with patch.object(runner, "cmd_build", forbid_build), \
                contextlib.redirect_stdout(buffer):
            resumed_code = runner.main([
                "--workdir", str(self.repo),
                "--hermes-profile", str(self.profile),
                "--review-only",
            ])
        resumed_output = buffer.getvalue()
        self.assertEqual(resumed_code, 0, resumed_output)
        self.assertEqual(build_calls, [])
        self.assertTrue(self.calls)

    def test_park_for_consent_fallback_on_oserror(self):
        """An OSError while finding the waiting request still parks and resumes cleanly."""
        self._assert_park_fallback_recovers_on_review_only(
            "dvc_consent.find_open_request",
            OSError("disk full reading pending requests"),
        )

    def test_park_for_consent_fallback_on_hermes_review_error(self):
        """A HermesReviewError while filing the waiting request still parks and resumes cleanly."""
        self._assert_park_fallback_recovers_on_review_only(
            "dvc_consent.write_request",
            hermes.HermesReviewError("hermes config lookup failed"),
        )


class TestInstalledProfileConsentRequest(unittest.TestCase):
    """Installed Hermes profile config is JSON-serializable for requests."""

    def _build_installed_env(self):
        """Create an isolated temp home, plugin copy, workdir, and fake hermes CLI."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        tmp_home = base / "hermes-home"
        profile = tmp_home / "profiles" / "demo"
        plugin = profile / "plugins" / "disciplined-vibe-coding"
        scripts = plugin / "scripts"
        shutil.copytree(ROOT / "scripts", scripts,
                        ignore=shutil.ignore_patterns("__pycache__"))
        (profile / "config.yaml").write_text("model: demo\n", encoding="utf-8")
        workdir = base / "repo"
        workdir.mkdir(parents=True, exist_ok=True)
        fake_bin = base / "fake-bin"
        fake_bin.mkdir(parents=True, exist_ok=True)
        stub_script = fake_bin / "fake_hermes.py"
        stub_script.write_text(
            "import json, sys\n"
            "if 'config' in sys.argv:\n"
            "    key = sys.argv[sys.argv.index('get') + 1]\n"
            "    values = {\n"
            "        'auxiliary.dvc_reviewer': {'provider': 'test', 'model': 'alpha'},\n"
            "        'model': {'provider': 'test', 'default': 'main'},\n"
            "        'fallback_providers': [],\n"
            "    }\n"
            "    if key not in values:\n"
            "        print('Config key not set: ' + key, file=sys.stderr)\n"
            "        sys.exit(1)\n"
            "    print(json.dumps(values[key]))\n"
            "    sys.exit(0)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        if sys.platform == "win32":
            (fake_bin / "hermes.cmd").write_text(
                f'@"{sys.executable}" "{stub_script}" %*\n', encoding="utf-8")
        else:
            launcher = fake_bin / "hermes"
            launcher.write_text(
                f'#!/bin/sh\nexec "{sys.executable}" "{stub_script}" "$@"\n',
                encoding="utf-8")
            launcher.chmod(0o755)
        env = {
            "HOME": str(tmp_home),
            "USERPROFILE": str(tmp_home),
            "HERMES_REAL_HOME": str(tmp_home),
            "HERMES_HOME": str(profile),
            "PATH": str(fake_bin),
            "DVC_HISTORY_DIR": str(base / "history"),
            "PYTHONIOENCODING": "utf-8",
        }
        if sys.platform == "win32":
            for key in ("SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP"):
                if key in os.environ:
                    env[key] = os.environ[key]
        return tmp_home, profile, scripts, workdir, env

    def test_request_from_installed_plugin_without_profile_flag_saves_waiting_request(self):
        """Running dvc_consent.py request from an installed profile saves JSON and exits 4."""
        tmp_home, profile, scripts, workdir, env = self._build_installed_env()
        result = subprocess.run(
            [sys.executable, "-B", str(scripts / "dvc_consent.py"),
             "request", "--workdir", str(workdir)],
            cwd=str(workdir),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(
            result.returncode, 4,
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        self.assertNotIn("not JSON serializable", result.stderr)
        self.assertIn("waiting for approval", result.stdout)
        pending_files = list((tmp_home / ".dvc" / "consent" / "pending").glob("*.json"))
        self.assertEqual(len(pending_files), 1, pending_files)
        saved = json.loads(pending_files[0].read_text(encoding="utf-8"))
        self.assertIsInstance(saved["cfg"]["hermes_profile"], str)
        self.assertEqual(saved["cfg"]["hermes_profile"], os.path.realpath(profile))

    def test_config_returns_string_profile_and_ask_hermes_passes_path(self):
        """_config returns str profile paths and _ask_hermes converts back to Path."""
        tmp_home, profile, _scripts, workdir, env = self._build_installed_env()
        clean_env = {key: value for key, value in os.environ.items()
                     if not key.startswith("DVC_GOLDFISH_")}
        clean_env.update(env)
        with patch.dict(os.environ, clean_env, clear=True):
            named_cfg = goldfish._config(hermes_profile=profile)
            self.assertIsInstance(named_cfg["hermes_profile"], str)
            self.assertEqual(named_cfg["hermes_profile"], os.path.realpath(profile))
            with patch.object(hermes, "installed_in", return_value=profile):
                installed_cfg = goldfish._config()
            self.assertIsInstance(installed_cfg["hermes_profile"], str)
            self.assertEqual(installed_cfg["hermes_profile"], os.path.realpath(profile))
            seen_profiles = []

            def fake_ask(profile_arg, _workdir, _system, _user):
                seen_profiles.append(profile_arg)
                return ("ROUND consequence: PASS", "test/alpha", 1, 1)

            with patch.object(hermes, "ask", side_effect=fake_ask):
                goldfish._ask_hermes(installed_cfg, workdir, "brief", "user")
            self.assertEqual(len(seen_profiles), 1)
            self.assertIsInstance(seen_profiles[0], Path)
            self.assertEqual(seen_profiles[0], Path(os.path.realpath(profile)))
            self.assertTrue(tmp_home.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
