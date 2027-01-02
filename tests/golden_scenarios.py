"""Recorded runs: what each command prints, returns and saves.

Each scenario drives a real entry point in a temporary workdir and returns one
text transcript, with times, ids, hashes and machine paths masked. The suite
compares it with tests/golden/<name>.txt, so a refactor that changes any
output, exit code or saved field shows up as a diff.

Re-record only for an intended behaviour change:
    python tests/golden_scenarios.py --write
"""

import io
import os
import re
import shutil
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import dvc_consent  # noqa: E402
import dvc_gates  # noqa: E402
import dvc_goldfish  # noqa: E402
import dvc_report  # noqa: E402
import dvc_run  # noqa: E402
import dvc_stage  # noqa: E402
import dvc_tickets  # noqa: E402
import spec_lock  # noqa: E402

GOLDEN_DIR = ROOT / "tests" / "golden"
PY = f'"{sys.executable}"'
BUILD_OK = f"{PY} -c \"open('out.txt','wb').write(b'built')\""


class Session:
    """One temporary workdir plus the transcript of everything done in it."""

    def __init__(self, root):
        self.root = Path(root)
        self.work = self.root / "work"
        self.work.mkdir()
        self.lines = []

    def call(self, label, function, *args, **kwargs):
        """Run one entry point; record its output and result."""
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                result = f"returned {function(*args, **kwargs)!r}"
            except SystemExit as exc:
                result = f"SystemExit {exc.code!r}"
            except Exception as exc:
                result = f"raised {type(exc).__name__}: {exc}"
        self.lines += [f"$ {label}", "--- stdout", out.getvalue(),
                       "--- stderr", err.getvalue(), f"--- {result}"]

    def run(self, job="add a retry", build=BUILD_OK, extra=()):
        """One unattended run in test mode."""
        argv = ["--job", job, "--workdir", str(self.work), "--test-mode",
                "--allow-thin-spec"]
        if build:
            argv += ["--build", build]
        argv += list(extra)
        self.call(f"dvc_run {job!r} {list(extra)}", dvc_run.main, argv)

    def put(self, rel, text):
        """Write one file in the workdir."""
        path = self.work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def dump_saved_files(self):
        """Append sorted workdir and history files (masking packet contents) to the transcript."""
        for base, tag in ((self.work, "work"), (self.root / "history", "history")):
            for path in sorted(base.rglob("*"), key=lambda p: p.as_posix()):
                if not path.is_file() or path.name == "manifest.json":
                    continue
                rel = path.relative_to(base).as_posix()
                if "/packets/" in f"/{rel}":
                    self.lines.append(f"=== {tag}: packet file {path.name}")
                    continue
                self.lines += [f"=== {tag}: {rel}",
                               path.read_text(encoding="utf-8", errors="replace")]

    def transcript(self):
        """Everything recorded, with times, ids, hashes and paths masked."""
        text = "\n".join(self.lines).replace("\r\n", "\n")
        for real, mark in ((str(self.root), "<tmp>"),
                           (str(self.root.resolve()), "<tmp>"),
                           (str(ROOT), "<repo>"),
                           (sys.executable, "<python>")):
            for form in (real.replace("\\", "\\\\"), real):
                text = text.replace(form, mark)
        # JSON doubles the backslashes of a Windows path: a pair is one separator.
        text = text.replace("\\\\", "/").replace("\\", "/")
        for pattern, mark in (
                # Windows words "file not found" its own way.
                (r"\[WinError [23]\] [^:\n]+:", "[Errno 2] No such file or directory:"),
                (r"\d{9,}x\d+x[0-9a-f]{4}", "<run>"),
                (r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d)?([+-]\d{4})?", "<date>"),
                (r"\b[0-9a-f]{12,64}\b", "<hex>"),
                (r"\b1[6-9]\d{8}\b", "<epoch>"),
                (r"\b\d+\.\d+s\b", "<secs>s"),
                (r"\b\d+ bytes\b", "<n> bytes"),
                (r"~\d+ tokens", "~<n> tokens"),
                (r'("(tokens_in|tokens_out|tokens|bytes)": )\d+', r"\1<n>")):
            text = re.sub(pattern, mark, text)
        # Packet folders are named by content hash, so their order is not stable.
        text = re.sub(r"(<tmp>/work/)?\.pipeline/packets/<hex>/(, \.pipeline/packets/<hex>/)*",
                      ".pipeline/packets/<hex>/", text)
        return text.rstrip() + "\n"


# ---------- the autonomous run ----------

def run_success(session):
    session.run()


def run_not_built(session):
    session.run(build="")


def run_build_fails_then_refused_then_fresh(session):
    """A failed build, a refused rerun, then --fresh."""
    session.run(build="exit 3")
    session.run()
    session.run(extra=["--fresh"])


def run_build_timeout(session):
    """The build outlives its time limit."""
    os.environ["DVC_BUILD_TIMEOUT"] = "1"
    session.run(build=f'{PY} -c "import time; time.sleep(20)"')


def run_both_rounds_fail(session):
    """Both questions get a FAIL."""
    os.environ["DVC_GOLDFISH_STUB"] = "F,F"
    session.run()


def run_first_round_fails(session):
    """Only the first question gets a FAIL."""
    os.environ["DVC_GOLDFISH_STUB"] = "F,P;P,F;F,P"
    session.run()


def run_fail_is_not_asked_again(session):
    """A waiting PASS must not be reached after a FAIL."""
    os.environ["DVC_GOLDFISH_STUB"] = "F,P;P,P"
    session.run()


def _reworking_loop(session, stub):
    """The review loop for a caller that changes the files between passes."""
    os.environ["DVC_GOLDFISH_STUB"] = stub
    session.put(".pipeline/to-spec.md", "# To-spec\n\nJob: add a retry\n\nrung: micro-spec\n")
    session.put(".pipeline/plans/01.md", "# Plan (micro)\n\n- a step\n")
    session.put("out.txt", "built\n")

    def rework(round_name, objections):
        text = (session.work / "out.txt").read_bytes().decode()
        session.put("out.txt", text + f"answered {round_name}\n")
        return f"reworked out.txt for {round_name}"

    def loop_then_report():
        state = dvc_goldfish.run_loop(session.work, rework, "rework-probe",
                                      test_mode=True)
        print("\n".join(dvc_report._section_responses(state)
                        + dvc_report._section_rounds(state)))

    session.call(f"run_loop with rework, {stub}", loop_then_report)


def loop_same_round_stop(session):
    _reworking_loop(session, "F,F")


def loop_total_cap_stop(session):
    _reworking_loop(session, "F,P;P,F;F,P")


def loop_objection_answered(session):
    _reworking_loop(session, "F,P;P,P")


def run_review_error(session):
    """Simulate a reviewer error during the run."""
    with mock.patch.object(dvc_goldfish, "do_review_run",
                           side_effect=dvc_goldfish.DvcReviewError("no provider")):
        session.run()


def run_undeclared_drift(session):
    session.run(build=(f"{PY} -c \"open('.pipeline/to-spec.md','ab').write(b'x'); "
                       f"open('out.txt','w').write('built')\""))


def run_self_declared_drift(session):
    """The build changes the spec and declares it itself."""
    build = (f"{PY} -c \"open('.pipeline/to-spec.md','ab').write(b'x'); "
             f"open('out.txt','w').write('built')\" && "
             f"{PY} \"{ROOT / 'spec_lock.py'}\" --workdir . declare "
             "--by builder --why convenient")
    session.run(build=build)


def run_crash(session):
    """Simulate an unexpected crash inside the spec-lock gate."""
    with mock.patch.object(dvc_gates, "check_spec_locked",
                           side_effect=RuntimeError("boom")):
        session.run()


def run_grill_parked(session):
    """An open interview round stops the run."""
    session.put(".pipeline/grill/add-a-retry-round-1.md", "status: open\n")
    session.put(".pipeline/grill/add-a-retry-round-2.md", "status: open\nstatus: answered\n")
    session.run(extra=["--overwrite-grilled-spec"])


def run_grill_answered_without_spec(session):
    """Answered rounds, but nobody wrote the spec."""
    session.put(".pipeline/grill/add-a-retry-round-1.md", "status: answered\n")
    session.put(".pipeline/grill/other-job-round-1.md", "status: open\n")
    session.run()


def run_other_jobs_rounds_ignored(session):
    """Rounds of another job do not stop this one."""
    session.put(".pipeline/grill/other-job-round-1.md", "status: open\n")
    session.run()


def _grilled(session, body):
    session.put(".pipeline/to-spec.md",
          f"# To-spec\ngrilled-by: grill-with-docs\n\n{body}")


def run_grilled_out_of_scope(session):
    """A full-size spec is refused before any gate."""
    _grilled(session, "Job: add a retry\n\nrung: full-spec\n")
    session.run()


def run_grilled_fails_g1(session):
    """The spec names a different job."""
    _grilled(session, "rung: micro-spec\n")
    session.run()


def run_grilled_fails_g2(session):
    """The spec names no size."""
    _grilled(session, "Job: add a retry\n\nrung: probe\n")
    session.run()


def run_fails_g3(session):
    """Simulate a failing G3 plan-shape gate."""
    with mock.patch.object(dvc_gates, "check_plan_shaped",
                           return_value=(False, "no plan shape")):
        session.run()


def run_overwrite_grilled(session):
    """A person's spec replaced on request."""
    _grilled(session, "Job: something else\n")
    session.run(extra=["--overwrite-grilled-spec"])


def run_tampered_history(session):
    """Edited history blocks the next run."""
    session.run()
    for path in (session.root / "history").glob("*.json"):
        path.write_text("not json", encoding="utf-8")
    session.run()


# ---------- the other commands ----------

def cli_spec_lock(session):
    """Every spec_lock.py command, good and bad."""
    workdir = str(session.work)
    base = ["--workdir", workdir]
    session.call("check, no lock", spec_lock.main, base + ["check"])
    session.call("declare, no lock", spec_lock.main,
           base + ["declare", "--by", "Brad", "--why", "w"])
    session.call("lock, no spec", spec_lock.main, base + ["lock"])
    session.put(".pipeline/to-spec.md", "one\n")
    session.call("lock outside", spec_lock.main, base + ["lock", "--spec", "../x"])
    session.call("lock", spec_lock.main, base + ["lock"])
    session.call("check clean", spec_lock.main, base + ["check"])
    session.put(".pipeline/to-spec.md", "two\n")
    session.call("check drift", spec_lock.main, base + ["check"])
    session.call("check outside", spec_lock.main, base + ["check", "--spec", "../x"])
    session.call("declare outside", spec_lock.main,
           base + ["declare", "--spec", "../x", "--by", "B", "--why", "w"])
    session.call("declare", spec_lock.main,
           base + ["declare", "--by", "Brad", "--why", "scope grew"])
    session.call("check again", spec_lock.main, base + ["check"])
    session.put(".pipeline/spec.lock", "{}")
    session.call("check broken lock", spec_lock.main, base + ["check"])


def cli_stage(session):
    """Every dvc_stage.py command, good and bad."""
    workdir = str(session.work)

    def stage(label, *argv):
        session.call(label, dvc_stage.main, ["--workdir", workdir, *argv])

    def log(name, gate, result, *more):
        stage(f"log {name} {result}", "log", "--stage", name, "--gate", gate,
              "--result", result, *more)

    stage("check, no log", "check")
    session.put(dvc_stage.LOG_REL, "\n")
    stage("check, empty log", "check")
    session.put(dvc_stage.LOG_REL, "not json\n")
    stage("check, bad line", "check")
    session.put(dvc_stage.LOG_REL, '{"stage": "Nope"}\n')
    stage("check, bad stage", "check")
    (session.work / dvc_stage.LOG_REL).unlink()
    log("Nope", "G1", "PASS")
    session.call("log bad result", dvc_stage.log, workdir, "Define", "G1", "MAYBE")
    stage("bypass without reason", "bypass", "--stage", "Define", "--gate", "G1",
          "--by", " ", "--why", " ")
    log("Define", "G1", "PASS")
    session.put(".pipeline/to-spec.md", "# To-spec\n\nJob: probe\n")
    session.call("lock spec", spec_lock.main, ["--workdir", workdir, "lock"])
    log("Define", "G1", "PASS")
    stage("check before Plan", "check", "--before", "Plan")
    stage("check all, missing", "check")
    stage("check bad stage name", "check", "--before", "Nope")
    log("Economy", "G2", "FAIL")
    stage("check uncleared fail", "check", "--before", "Plan")
    log("Economy", "G2", "PASS")
    log("Plan", "G3", "PASS")
    log("Build", "G5", "PASS")
    stage("check build without teardown", "check")
    (session.work / dvc_stage.LOG_REL).unlink()
    for name, gate in (("Define", "G1"), ("Economy", "G2"), ("Plan", "G3")):
        log(name, gate, "PASS")
    stage("bypass teardown", "bypass", "--stage", "Teardown", "--gate", "G4",
          "--by", "Brad", "--why", "small")
    log("Build", "G5", "PASS")
    stage("check late", "check", "--before", "Build")
    log("Verify", "G7", "PASS")
    stage("check all ok", "check")
    log("Define", "G1", "PASS")
    stage("check second loop", "check")
    log("Plan", "G3", "PASS")
    log("Economy", "G2", "PASS")
    stage("check step back", "check")
    session.put("plan.md", "# Plan\n\n- a\n")
    log("Teardown", "G4", "PASS", "--plan", "../nope.md")
    log("Teardown", "G4", "PASS", "--plan", "missing.md")
    log("Teardown", "G4", "PASS", "--plan", "plan.md")


def cli_tickets(session):
    """Every dvc_tickets.py command, good and bad."""
    workdir = str(session.work)

    def tickets(label, *argv, ids="T1,T2"):
        session.call(label, dvc_tickets.main, ["--workdir", workdir, "--tickets", ids, *argv])

    tickets("check, no plan", "check")
    session.put(".pipeline/plans/01.md", "# Plan\n\n- a\n")
    tickets("check, no approval", "check")
    tickets("check, no ids", "check", ids=" ")
    tickets("approve headless", "approve")
    tickets("approve unnamed", "--interactive", "approve")
    tickets("approve no ids", "--interactive", "--by", "Brad", "approve", ids=",")
    tickets("approve plan missing", "--interactive", "--by", "Brad",
            "--plan", "nope.md", "approve")
    tickets("approve plan outside", "--interactive", "--by", "Brad",
            "--plan", "../nope.md", "approve")
    tickets("check plan missing", "--plan", "nope.md", "check")
    tickets("approve", "--interactive", "--by", "Brad", "approve")
    tickets("check, no teardown", "check")
    session.call("teardown", dvc_stage.log, workdir, "Teardown", "G4", "PASS",
           plan=".pipeline/plans/01.md")
    tickets("check ok", "check")
    tickets("check fewer tickets", "check", ids="T1")
    tickets("check more tickets", "check", ids="T1,T2,T3")
    session.put(".pipeline/plans/01.md", "# Plan\n\n- b\n")
    tickets("check changed plan", "check")
    session.put(".pipeline/plans/02.md", "# Plan\n")
    tickets("check two plans", "check")
    session.put(dvc_tickets.APPROVALS_REL, "junk")
    tickets("check junk approvals", "--plan", ".pipeline/plans/01.md", "check")


def cli_goldfish_packet(session):
    """The packet command, without and with a spec."""
    session.call("packet, no spec", dvc_goldfish.main,
           ["packet", "--workdir", str(session.work)])
    session.put(".pipeline/to-spec.md", "one\n")
    session.put("out.txt", "built\n")
    session.put("data.bin", "")
    (session.work / "data.bin").write_bytes(b"\xff\xfe")
    session.call("packet", dvc_goldfish.main, ["packet", "--workdir", str(session.work)])


SCENARIOS = {name: fn for name, fn in globals().items()
             if name.startswith(("run_", "loop_", "cli_"))}


def play(name):
    """Run one scenario in a fresh directory and return its transcript."""
    tmp = Path(tempfile.mkdtemp(prefix="dvc-golden-"))
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("DVC_", "ANTIGRAVITY_", "CODE_"))
           and not k.startswith(("CODEX_", "CLAUDE_CODE_"))
           and k not in ("CLAUDECODE", "AI_AGENT", "HERMES_AGENT",
                         "_HERMES_GATEWAY", "HERMES_KANBAN_TASK",
                         "HERMES_DELEGATED_CHILD_CONTEXT")}
    env.update(DVC_HISTORY_DIR=str(tmp / "history"), DVC_TEST_MODE="1",
               DVC_GOLDFISH_STUB="P,P", DVC_BUILD_TIMEOUT="60",
               HERMES_REAL_HOME=str(tmp / "home"))
    try:
        with mock.patch.dict(os.environ, env, clear=True):
            session = Session(tmp)
            # The runner needs a standing approval, as a person would give it.
            dvc_consent.save_grant(
                session.work,
                dvc_consent.destination(dvc_goldfish._config(test_mode=True),
                                        session.work))
            SCENARIOS[name](session)
            session.dump_saved_files()
            return session.transcript()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        sys.exit("usage: python tests/golden_scenarios.py --write")
    GOLDEN_DIR.mkdir(exist_ok=True)
    for scenario in SCENARIOS:
        (GOLDEN_DIR / f"{scenario}.txt").write_bytes(play(scenario).encode("utf-8"))
        print(f"recorded {scenario}")
