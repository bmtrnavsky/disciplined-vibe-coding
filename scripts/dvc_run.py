"""DVC autonomous run entry point — Define through Verify, zero human input.

One command takes a job description and drives the pipeline to
completion without stopping: no password prompt, no approval step, no
`input()` anywhere. The run ends by itself, with one of the exit codes
listed below. It never waits for a human.

Order is Define → Plan → Build → Teardown(review) → Verify:
the goldfish reviews the spec, plan and build output. A reviewer that never
sees what was built cannot review the build. This pass is the post-build
DRIFT review: the doctrine's pre-build teardown gate lives in
interactive sessions (`scripts/dvc_stage.py check`), which this runner
cannot hold — its plan is its own boilerplate and no human is present.
The two names are separate jobs, and both docs say so.

No build command means NOT BUILT: a run with no --build built
nothing, so it cannot pass — the run stops at Build with result
NOT BUILT, exit 2, and the goldfish never runs. Undeclared spec drift
at Verify fails gate G7: a build that rewrites the spec to
"do nothing" is caught here, not waved through as SUCCEEDED. A declared
change (`spec_lock.py declare --by NAME --why REASON`) still passes.

The build can never hang on a prompt: stdin is closed
(subprocess.DEVNULL) and the command is killed after the timeout
(DVC_BUILD_TIMEOUT, default 30 min). A timed-out build fails the run.

Spec record: the spec is
hashed at Define via `spec_lock.cmd_lock`, declared changes are
re-hashed with who/why, and Verify fails undeclared drift at gate G7.
Declared drift stays visibility, never a block — unless the declaration
was added during the Build window: the builder cannot declare
its own drift, so G7 fails that.

Gates: every gate the pipeline claims is evaluated by the run
itself via `dvc_gates.py` — G1 spec-locked, G2 rung-declared, G3
plan-shaped, G4 goldfish-pass, G5 proof-green, G6 done-claim-mapped,
G7 spec-stable. A failed gate stops the run and names the
gate. G1-G3 grade artifacts this runner writes itself, so here they are
SELF-CHECKS: G1 grades the --job input against the locked spec, G2 the
declared rung's form, G3 the plan's shape. None can be turned red by a
builder; G4, G5 and G7 grade work the run did not do. What no machine
check can evaluate stays labelled ADVISORY in the Verify output (A1-A6),
with the plain reason why.

Grilled spec: Define writes its micro template only when the spec on
disk is not grill output. The trace is an explicit marker, not a timestamp:
a `grilled-by: grill-with-docs` line means the grill wrote that spec, so
Define locks and loads it instead of overwriting. `--overwrite-grilled-spec`
is the only override and it records a BYPASS in the stage log. A loaded
spec above micro-spec stops OUT OF SCOPE (exit 5).

Parked grill: the grill's headless rule writes its questions to
`.pipeline/grill/<slug>-round-N.md` with a `status: open` or
`status: answered` line (no line counts as open). A run over any round that
is not answered, or over answered rounds with no grilled spec on disk,
stops at Define with NEEDS INPUT: no spec is written, nothing is built.
`--overwrite-grilled-spec` does not override an open round.

Consent: the review sends files to a model, so it needs the user's standing
approval for the repo (`dvc_consent.py grant`, once). Without it the run ends
as NEEDS CONSENT after Build: not a failure, nothing sent, build output and
packet kept. `--review-only` then reviews that saved work without rebuilding.

Exit codes: 0 SUCCEEDED, 1 FAILED, 2 NOT BUILT, 3 REFUSED (the workdir
holds a FAILED run, which `--fresh` overrides; or `--review-only` has no
saved work to review), 4 NEEDS INPUT (a parked grill) or NEEDS CONSENT,
5 OUT OF SCOPE (the spec's rung is above the runner's ceiling), 6 NO CODE
(nothing to review), 7 SETUP NEEDED (stopped before Build), 8 BUSY (another
run holds this folder), 9 PARTLY REVIEWED (some code was not sent).

Report: exits 0, 1, 2, 4, 5, 6, 7 and 9 write `.pipeline/run-report.md` via
`dvc_report.py` and print `report: <path>` as the last line (a refusal,
exit 3, BUSY, exit 8, and a command-line usage error write none), so Brad can find what happened
without having watched. A stopped run says FAILED or NOT BUILT in
plain words, never "completed with notes".

History: every finished run appends to an
outside history file (`~/.dvc/history/<workdir-hash>.json`, hash-chained
so rewrites are detectable; `.pipeline/runs.json` keeps a mirror copy),
and the report cites all runs and names the history path. A
second run over a FAILED run refuses to start -- it names the prior
failure and exits 3 -- unless `--fresh` is passed. A crash or Ctrl-C writes a
FAILED report instead of leaving the previous run's report on disk.

Usage:
    python scripts/dvc_run.py --job "one-line job description"
    python scripts/dvc_run.py --job "..." --workdir PATH --build "make test"
    python scripts/dvc_run.py --job "..." --workdir PATH --fresh
    python scripts/dvc_run.py --workdir PATH --review-only
"""

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import spec_lock  # noqa: E402  (stdlib-only sibling; hash/record logic reused)
import dvc_cleancode  # noqa: E402  (advice on the code the build changed)
import dvc_consent  # noqa: E402  (the user's approval to send anything)
import dvc_env  # noqa: E402  (real home folder and the agent program)
import dvc_gates  # noqa: E402  (automatic checks for every pipeline gate)
import dvc_goldfish  # noqa: E402  (SDDA-shaped packet + one-shot review)
import dvc_hermes  # noqa: E402  (start-up check for the Hermes route)
import dvc_lock  # noqa: E402  (one run per folder; OS lock)
import dvc_report  # noqa: E402  (end-of-run report Brad reads afterwards)
import dvc_select  # noqa: E402  (which files the build made)
import dvc_stage  # noqa: E402  (the stage log; an operator bypass is recorded there)

DEFAULT_SPEC = ".pipeline/to-spec.md"
GRILL_REL = ".pipeline/grill"
GRILL_MARK_RE = re.compile(r"^grilled-by: grill-with-docs[ \t]*$", re.MULTILINE)
ROUND_STATUS_RE = re.compile(r"^status:[ \t]*([A-Za-z-]+)[ \t]*$",
                             re.MULTILINE | re.IGNORECASE)


def _slug(job_description):
    """A short file-name form of the job description."""
    keep = "".join(c.lower() if c.isalnum() else "-" for c in job_description)[:30]
    return "-".join(filter(None, keep.split("-"))) or "job"


def print_stage_heading(name):
    """Print the [Stage] line."""
    print(f"[{name}]", flush=True)


def finish(workdir, run_record, exit_code):
    """Write the run report and print its path; the run's last line."""
    path = dvc_report.write_report(workdir, run_record)
    print(f"report: {path}", flush=True)
    return exit_code


def _round_files(workdir, job_description=None):
    """Round files the grill left for this job, sorted by name.

    A run reads only its own rounds (`<slug>-round-*.md`); job=None
    returns every round file, which is how the runner spots another
    job's leftovers.
    """
    grill = workdir / GRILL_REL
    if not grill.is_dir():
        return []
    pattern = (f"{_slug(job_description)}-round-*.md"
               if job_description is not None else "*-round-*.md")
    return sorted(grill.glob(pattern), key=lambda p: p.name)


def _round_statuses(path):
    """The round's `status:` values in file order; [] if unreadable."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return ROUND_STATUS_RE.findall(text)


def _round_is_answered(path):
    """True only when the round has exactly one `status:` line: answered.

    Zero lines, several lines, an unreadable file, or any other value is
    a round still open: a parked round holds questions, not answers, so
    the check fails closed.
    """
    statuses = _round_statuses(path)
    return len(statuses) == 1 and statuses[0].lower() == "answered"


def _spec_is_grilled(spec):
    """True when the spec carries the grill's own marker line."""
    if not spec.is_file():
        return False
    try:
        text = spec.read_text(encoding="utf-8")
    except OSError:
        return False
    return bool(GRILL_MARK_RE.search(text))


def grill_parked(workdir, job_description):
    """None, or one line naming why a parked round stops this run.

    The runner has no LLM in Define, so it cannot interview. It does
    honor a parked interview for its own --job: an open round, or
    answered rounds with no grilled spec on disk, means the grill's work
    is unfinished. Rounds filed under another job's slug are noted and
    ignored.
    """
    rounds = _round_files(workdir, job_description)
    if not rounds:
        others = _round_files(workdir)
        if others:
            print("note: grill rounds for other jobs ignored: "
                  + ", ".join(round_path.name for round_path in others), flush=True)
        return None
    open_rounds = [round_path for round_path in rounds if not _round_is_answered(round_path)]
    if open_rounds:
        names = []
        for round_path in open_rounds:
            rel = round_path.relative_to(workdir).as_posix()
            count = len(_round_statuses(round_path))
            names.append(f"{rel}: {count} status lines, expected one"
                         if count > 1 else rel)
        return (f"grill round(s) still open: {', '.join(names)}; answer them "
                "in an interactive session and set 'status: answered', or "
                "remove them")
    if not _spec_is_grilled(workdir / DEFAULT_SPEC):
        return ("grill rounds are answered but no grilled spec is on disk "
                "(no 'grilled-by: grill-with-docs' line in "
                f"{DEFAULT_SPEC}); finish the grill's step 8 interactively")
    return None


def cmd_define(workdir, job_description, should_overwrite_grilled=False,
               allow_thin_spec=False, run_id=None):
    """Define stage: write the short spec (or keep a caller/grilled one) and lock it.

    Returns the spec's hash, or None when it could not be locked.
    """
    print_stage_heading("Define")
    spec_rel = DEFAULT_SPEC
    spec = workdir / spec_rel
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec_is_grilled = _spec_is_grilled(spec)
    caller_sections_ok, caller_missing, _ = (
        dvc_gates.check_spec_sections(workdir)
        if spec.is_file() else (False, list(dvc_gates.SPEC_REQUIRED_SECTIONS), "")
    )
    caller_partial = (
        spec.is_file() and not allow_thin_spec
        and len(caller_missing) < len(dvc_gates.SPEC_REQUIRED_SECTIONS)
    )
    if spec_is_grilled and not should_overwrite_grilled:
        # The grilled spec is loaded and locked, not replaced: the gates then
        # grade it as the run's spec (a job it does not record still fails G1).
        print("spec: grilled spec loaded, not overwritten (grilled-by line "
              "found); pass --overwrite-grilled-spec to replace it", flush=True)
    elif (caller_sections_ok or caller_partial) and not should_overwrite_grilled:
        print("spec: existing spec loaded, not overwritten "
              "(Consequences/Alternatives considered preserved)", flush=True)
    else:
        if spec_is_grilled:
            # The flag is the only way in, and the bypass is logged (an
            # unlogged bypass is a pipeline defect).
            dvc_stage.log(workdir, "Define", "G1", "BYPASS",
                          "operator flag replaced a grilled spec",
                          by="operator", bypass_reason="--overwrite-grilled-spec",
                          mode="headless" if run_id else None, run_id=run_id)
            print("spec: BYPASS — operator flag replaced a grilled spec; "
                  "logged in .pipeline/stages.jsonl", flush=True)
        spec.write_text(
            f"# To-spec (micro)\n\nJob: {' '.join(job_description.split())}\n\n"
            "rung: micro-spec, reversible single-file change inside the workdir.\n"
            "Assumptions: defaults taken, no questions asked (autonomous run).\n"
            f"generated-by: dvc_run.py {int(time.time())}\n",
            encoding="utf-8",
        )
    lock_exit_code = spec_lock.cmd_lock(str(workdir), spec_rel)
    if lock_exit_code != 0:
        print("Define FAILED: could not hash spec; stopping.", flush=True)
        return None
    return spec_lock.sha256_file(spec)


def cmd_plan(workdir, job_description):
    """Plan stage: write the fixed three-bullet plan file."""
    print_stage_heading("Plan")
    plans = workdir / ".pipeline" / "plans"
    plans.mkdir(parents=True, exist_ok=True)
    plan = plans / f"01-{_slug(job_description)}.md"
    plan.write_text(
        "# Plan (micro: 3 bullets)\n\n"
        "- Build exactly the to-spec, nothing more.\n"
        "- Prove it with one local check.\n"
        "- Verify against the spec; note drift, never block on it.\n",
        encoding="utf-8",
    )
    print(f"plan: {plan.relative_to(workdir).as_posix()}", flush=True)


def _declaration_keys(workdir):
    """Declaration identities recorded before the Build window.

    G7 treats any declaration NOT in this pre-Build set as added during
    Build — the builder declaring its own drift. Tuple of
    (old, new) hash pairs, never raising: an unreadable lock just means
    an empty pre-Build set.
    """
    try:
        lock = spec_lock.read_lock(spec_lock.lock_path_for(workdir))
    except Exception:
        return ()
    declarations = lock.get("declarations") or []
    keys = []
    for declaration in declarations:
        if isinstance(declaration, dict):
            keys.append((declaration.get("old"), declaration.get("new")))
        else:
            keys.append((None, None))
    return tuple(keys)


def _define_spec_bytes(workdir):
    """Spec bytes as locked at Define; None when unreadable."""
    try:
        return (Path(workdir) / DEFAULT_SPEC).read_bytes()
    except OSError:
        return None


def cmd_teardown_review(workdir, run_id, spec_at_define, test_mode=False,
                        changed=None, since=None, include=(), pending=(),
                        allow_globs=(), cfg=None, pending_reasons=None):
    """Teardown stage: run the blind review of the build output.

    Returns the review state; its outcome is PASS or FAIL. Raises
    NeedsConsent when nothing may be sent.
    """
    # Goldfish: the reviewer assembles a hash-locked packet of
    # spec + plan + BUILD OUTPUT and reviews it with one model call per
    # round (SDDA-shaped). It runs AFTER Build, because a reviewer
    # that never sees what was built cannot review the build. That makes
    # it the post-build DRIFT review, not the doctrine's pre-build
    # teardown (see the module docstring). Nothing here can rework the
    # build, so there is no elephant_respond: the first FAIL ends the run.
    # The packet uses the spec as locked at Define, never the
    # current file: a build that hollowed the spec gets judged against
    # the real one.
    print_stage_heading("Teardown")

    state = dvc_goldfish.run_loop(workdir, None, run_id,
                                  spec_at_define=spec_at_define,
                                  test_mode=test_mode, changed=changed,
                                  since=since, include=include, pending=pending,
                                  allow_globs=allow_globs, cfg=cfg,
                                  pending_reasons=pending_reasons)
    return state


GATE_TO_STAGE = {
    "G1": "Define",
    "G2": "Economy",
    "G3": "Plan",
    "G4": "Teardown",
    "G5": "Build",
    "G6": "Verify",
    "G7": "Verify",
}


def gate_or_stop(workdir, run_record, gate_id, name, gate_passed, reason, next_stage,
                 should_record=True):
    """Evaluate one gate: pass records PASS, fail records FAIL.

    Returns gate_passed; on False the caller stops the run.

    should_record=False prints the line without touching the report record --
    for Verify's own mapping line, which main() already recorded.
    """
    result = "PASS" if gate_passed else "FAIL"
    if should_record:
        run_record["gates"].append({"id": gate_id, "name": name,
                                   "outcome": result,
                                   "reason": reason})
        stage_name = GATE_TO_STAGE.get(gate_id)
        if stage_name and run_record.get("run_id"):
            dvc_stage.log(workdir, stage_name, gate_id, result, reason,
                          mode="headless", run_id=run_record["run_id"])
    dvc_gates.wayfinder_append(workdir, gate_id, result, reason)
    if gate_passed:
        print(f"GATE PASS: {gate_id} {name} — {reason}.", flush=True)
        return True
    print(dvc_gates.fail_report(gate_id, name, reason, next_stage), flush=True)
    return False


def advisory_lines():
    """One printable line per check that no machine can make."""
    return [f"ADVISORY {advisory_id} {name}: {reason}."
            for advisory_id, name, reason in dvc_gates.ADVISORIES]


def _build_timeout():
    """Seconds before the build is killed. DVC_BUILD_TIMEOUT overrides."""
    try:
        return max(1, int(os.environ.get("DVC_BUILD_TIMEOUT", "") or
                          dvc_gates.BUILD_TIMEOUT_S))
    except ValueError:
        return dvc_gates.BUILD_TIMEOUT_S


def _kill_tree(proc):
    """Kill the build and anything it spawned.

    `shell=True` starts a shell with the real command as its child; on a
    timeout killing only the shell leaves the grandchild holding the
    pipes open, and the run waits anyway. So the whole tree dies:
    taskkill /T on Windows, killpg on POSIX.
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=30)
        else:
            os.killpg(proc.pid, 15)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _minimal_build_env():
    """Explicit minimal env for the build subprocess.

    The build never inherits the parent env: the reviewer key and any
    operator credentials in it are unreachable from build commands.
    Only path/locale/temp keys the child needs to spawn and run.
    """
    allow = ("PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT", "SYSTEMDRIVE",
             "HOME", "USERPROFILE", "TEMP", "TMP",
             "LANG", "LC_ALL", "LC_CTYPE", "LANGUAGE")
    return {k: v for k, v in os.environ.items() if k in allow}


def cmd_build(workdir, build_cmd):
    """Build stage: run the --build command with no input and a time limit.

    Returns its exit code, "not-built" when no command was given, or
    "timeout" after killing the whole process tree. Writes build-log.txt
    whenever a command ran.
    """
    # Long because: one sequence, start to kill to log, that must stay in order.
    print_stage_heading("Build")
    timeout = _build_timeout()
    if not build_cmd:
        # NOT BUILT: nothing was built, so the run
        # stops here. Returning a sentinel the gate refuses keeps the
        # "no builder in that path" case from ever reading as a pass.
        print("build: no --build command; NOT BUILT, stopping before "
              "Teardown(review)", flush=True)
        return "not-built"
    # Popen (not run): on timeout the tree must die before communicate()
    # returns, or a grandchild holding the pipes keeps the run waiting.
    new_session = os.name != "nt"
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) \
        if os.name == "nt" else 0
    proc = subprocess.Popen(build_cmd, shell=True, cwd=workdir,
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            start_new_session=new_session,
                            creationflags=flags,
                            env=_minimal_build_env())
    try:
        # stdin closed: a build asking for input gets EOF, never
        # an overnight hang. The timeout kills a stuck command instead of
        # waiting for morning.
        stdout_text, stderr_text = proc.communicate(timeout=timeout)
        build_result = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            stdout_text, stderr_text = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            stdout_text, stderr_text = "", ""
        dvc_report.safe_write_text(
            workdir, workdir / "build-log.txt",
            f"$ {build_cmd}\nexit: timeout after {timeout}s\n"
            f"--- stdout ---\n{stdout_text or ''}"
            f"--- stderr ---\n{stderr_text or ''}")
        print(f"build: TIMED OUT after {timeout}s; killed — failing the "
              f"run (DVC_BUILD_TIMEOUT={timeout})", flush=True)
        return "timeout"
    print(stdout_text, end="", flush=True)
    print(stderr_text, end="", file=sys.stderr, flush=True)
    print(f"build: exit {build_result}", flush=True)
    # Execution evidence the reviewer can see: the packet carries the
    # build output, so the command and its captured output are recorded
    # as a workdir file (a reviewer that never sees what was built, or
    # that it ran at all, cannot review the build).
    dvc_report.safe_write_text(
        workdir, workdir / "build-log.txt",
        f"$ {build_cmd}\nexit: {build_result}\n"
        f"--- stdout ---\n{stdout_text}"
        f"--- stderr ---\n{stderr_text}",
    )
    return build_result


GATE_IDS_BEFORE_VERIFY = ("G1", "G2", "G3", "G4", "G5")


def cmd_verify(workdir, run_record, locked_hash, declared_during_build=()):
    """Verify stage: gates G6 and G7.

    Returns False when an earlier gate is not recorded PASS, or when the
    spec changed without a declaration made outside the Build stage.
    """
    # G6 done-claim-mapped: derived from the in-run gate RECORD, not
    # from control flow. Every earlier gate id must be recorded PASS; a
    # record with one missing or FAIL makes G6 record FAIL and Verify
    # return False. The gate writes its own line, so the line and the
    # record cannot disagree.
    # G7 spec-stable: undeclared drift FAILS the run here. A
    # build that rewrote the spec to "do nothing" is caught by this
    # gate — Verify returns False and the caller reports FAILED.
    # A declaration added during the Build window fails too —
    # declared_during_build holds the Build-window delta (the keys added while the
    # builder held the workdir), so G7 can tell a legitimate mid-run
    # amendment from the builder declaring itself.
    print_stage_heading("Verify")
    recorded = {g["id"]: g["outcome"] for g in run_record["gates"]}
    gates_passed = all(recorded.get(g) == "PASS" for g in GATE_IDS_BEFORE_VERIFY)
    gate_or_stop(workdir, run_record, "G6", "verify/done-claim-mapped",
                 gates_passed,
                 "Define, Economy, Plan, Build and Teardown all recorded PASS; "
                 "this Verify maps to them"
                 if gates_passed else
                 "Verify reached with an earlier gate not recorded PASS",
                 "run end")
    if not gates_passed:
        # Unreachable through main() — earlier stops return first — but a
        # caller that bypasses the chain must still be named, not trusted.
        return False
    for line in advisory_lines():
        print(line, flush=True)
    spec_is_stable, reason = dvc_gates.check_spec_stable(workdir, locked_hash,
                                                         declared_during_build)
    gate_or_stop(workdir, run_record, "G7", "verify/spec-stable", spec_is_stable, reason,
                 "run end")
    if spec_is_stable:
        print(f"spec stable: {reason}", flush=True)
        return True
    print(f"spec drift: {reason}", flush=True)
    return False


def _run_lock_path(workdir):
    """Where the one-run-per-folder OS lock lives; it vanishes if the holder dies."""
    digest = hashlib.sha256(
        str(Path(workdir).resolve()).encode("utf-8")).hexdigest()[:16]
    return dvc_env.dvc_home() / "locks" / f"run-{digest}.lock"


def _state_write_probe():
    """None when DVC can write its state folders, else a plain reason."""
    history = Path(os.environ.get(dvc_report.HISTORY_ENV)
                   or dvc_env.dvc_home() / "history")
    for base in (history, dvc_consent.consent_dir()):
        try:
            base.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(prefix=".dvc-probe-", dir=str(base))
            os.close(handle)
            os.unlink(name)
        except OSError as exc:
            return f"DVC cannot write its state folder {base} ({exc})"
    return None


def _suggest_profile():
    """A Hermes profile folder to name in a --hermes-profile command, or None."""
    env = os.environ.get("HERMES_HOME", "").strip()
    if env and (Path(env) / "config.yaml").is_file():
        return Path(env)
    base = dvc_env.real_home() / ".hermes-home" / "profiles"
    if base.is_dir():
        candidates = sorted(p for p in base.iterdir()
                            if (p / "config.yaml").is_file())
        for folder in candidates:
            if (folder / "plugins" / "dvc").is_dir():
                return folder
        if candidates:
            return candidates[0]
    return None


def _quote_windows(arg):
    """One argument for cmd.exe; embedded quotes use backslash quoting."""
    if arg and not any(ch in arg for ch in ' \t\r\n"&|<>^()%!'):
        return arg
    quoted = '"'
    slashes = 0
    for char in arg:
        if char == "\\":
            slashes += 1
        elif char == '"':
            quoted += "\\" * (slashes * 2 + 1) + '"'
            slashes = 0
        else:
            quoted += "\\" * slashes + char
            slashes = 0
    return quoted + "\\" * (slashes * 2) + '"'


def _shell_command(argv, windows=None):
    """A command line that keeps each argument whole in this platform's shell."""
    if windows is None:
        windows = os.name == "nt"
    if windows:
        return " ".join(_quote_windows(str(arg)) for arg in argv)
    return shlex.join(str(arg) for arg in argv)


def _rerun_command(args, workdir, extra=()):
    """The exact command an agent can rerun without a person."""
    scripts = Path(__file__).resolve().parent
    argv = ["python", scripts / "dvc_run.py"]
    if args.job:
        argv += ["--job", args.job]
    argv += ["--workdir", workdir.resolve()]
    if getattr(args, "build", ""):
        argv += ["--build", args.build]
    profile = (getattr(args, "hermes_profile", None)
               or getattr(args, "hermes_profile_suggested", None))
    if profile:
        argv += ["--hermes-profile", Path(profile)]
    argv += list(extra)
    if os.name == "nt":
        # Forward-slash paths in double quotes run in cmd.exe and Git Bash;
        # --job and --build keep cmd quoting.
        return " ".join(f'"{arg.as_posix()}"' if isinstance(arg, Path)
                        else _quote_windows(str(arg)) for arg in argv)
    return _shell_command(argv)


def _preflight(args, workdir, run_record):
    """Before Build: a reviewer route, a writable state folder, and hermes starts.

    Returns (exit code or None, cfg or None).
    """
    try:
        cfg = dvc_goldfish._config(test_mode=args.test_mode,
                                   hermes_profile=args.hermes_profile)
    except dvc_goldfish.NoRouteError as exc:
        profile = _suggest_profile()
        args.hermes_profile_suggested = profile
        command = _rerun_command(args, workdir)
        print(f"STOP: NO REVIEWER — {exc}. {command}", flush=True)
        return _stop_run(
            workdir, run_record, "NO REVIEWER",
            f"The run stopped before Build: {exc}. Run this exact command "
            f"instead: {command}", 7), None
    except dvc_goldfish.DvcReviewError as exc:
        print(f"STOP: SETUP NEEDED — {exc}", flush=True)
        return _stop_run(workdir, run_record, "SETUP NEEDED",
                         f"The run stopped before Build: {exc}.", 7), None
    if args.since:
        try:
            dvc_select.git_changed_since(workdir, args.since)
        except ValueError as exc:
            print(f"STOP: SETUP NEEDED — {exc}", flush=True)
            return _stop_run(workdir, run_record, "SETUP NEEDED",
                             f"The run stopped before Build: {exc}.", 7), None
    problem = _state_write_probe()
    if problem:
        print(f"STOP: SETUP NEEDED — {problem}", flush=True)
        return _stop_run(workdir, run_record, "SETUP NEEDED",
                         f"The run stopped before Build: {problem}.", 7), None
    try:
        cfg["destination"] = dvc_consent.destination(cfg, workdir)
    except (dvc_hermes.HermesReviewError, dvc_goldfish.DvcReviewError) as exc:
        print(f"STOP: SETUP NEEDED — hermes could not start: {exc}", flush=True)
        return _stop_run(
            workdir, run_record, "SETUP NEEDED",
            f"The run stopped before Build: hermes could not be started "
            f"({exc}).", 7), None
    return None, cfg


def main(argv=None):
    """Read the flags and run the pipeline; return its exit code.

    Refuses (exit 3) to start over a FAILED run without --fresh. A crash
    or Ctrl-C still writes a FAILED report. One run per folder: the second
    caller exits at once with BUSY (exit 8) and is not FAILED.
    """
    # Long because: CLI parsing, folder lock, refusal guard, and crash reporting stay together.
    parser = argparse.ArgumentParser(description="DVC autonomous run (no input)")
    parser.add_argument("--job", help="one-line job description")
    parser.add_argument("--workdir", default=".", help="build workdir")
    parser.add_argument("--build", default="", help="optional build command")
    parser.add_argument("--fresh", action="store_true",
                        help="start a new run even over a FAILED one; "
                             "the new run cites it in the history")
    parser.add_argument("--overwrite-grilled-spec", action="store_true",
                        help="replace a grilled .pipeline/to-spec.md with the "
                             "runner's micro template; the bypass is logged")
    parser.add_argument("--allow-thin-spec", action="store_true",
                        help="skip the check requiring filled Consequences and "
                             "Alternatives considered sections in the spec")
    parser.add_argument("--review-only", action="store_true",
                        help="review the saved work of a NEEDS CONSENT run; "
                             "nothing is rebuilt")
    parser.add_argument("--since", metavar="REF", default=None,
                        help="also review tracked files that differ from REF, "
                             "committed or not")
    parser.add_argument("--include", metavar="GLOB", action="append", default=[],
                        help="also review new files matching GLOB, only when an "
                             "approved --allow pattern matches them")
    parser.add_argument("--hermes-profile", metavar="PATH", default=None,
                        help="use this Hermes profile's reviewer (any copy)")
    parser.add_argument("--test-mode", action="store_true",
                        help="allow the canned-verdict reviewer stub "
                             "(needs DVC_TEST_MODE=1 too); every stubbed "
                             "verdict is marked STUB. Never for real runs.")
    args = parser.parse_args(argv)

    workdir = Path(args.workdir)
    start_time = time.time()
    try:
        lock = dvc_lock.FileLock(_run_lock_path(workdir), blocking=False).acquire()
    except dvc_lock.AlreadyLocked:
        print("BUSY: another DVC run is already going in this folder. Wait for "
              "it, or use your own git worktree (git worktree add <path>).",
              flush=True)
        return 8
    try:
        parked = None
        if args.review_only:
            parked = _load_parked(workdir)
            problem = _why_not_reviewable(workdir, parked)
            if problem:
                print(f"REFUSED: {problem}", flush=True)
                return 3
            args.job = parked["job"]
        elif not args.job:
            parser.error("the following arguments are required: --job")
        # Refuse to start over a FAILED run: retrying with tweaked
        # text until green must not erase the failure from the record.
        elif not args.fresh:
            prior = dvc_report.last_failed_run(workdir)
            if prior is not None:
                print(dvc_report.refusal_text(prior), flush=True)
                print(f"prior report: {workdir / dvc_report.REPORT_REL}",
                      flush=True)
                return 3
        run_record = dvc_report.new_record(args.job)
        run_record["program"] = dvc_env.agent_program()
        run_record["advisories"] = dvc_gates.ADVISORIES
        run_record["build_cmd"] = args.build
        print(f"dvc_run: job={args.job!r} workdir={workdir}", flush=True)
        try:
            if parked:
                return _review_saved_work(args, workdir, run_record, parked,
                                          start_time)
            return _run_pipeline(args, workdir, run_record, start_time)
        except KeyboardInterrupt:
            # Ctrl-C may come after the reviewer said FAIL: record the run as
            # FAILED so the next one is refused, then stop as Ctrl-C always does.
            run_record["stop"] = {
                "result": "FAILED",
                "sentence": ("The run was interrupted (Ctrl-C) before it could "
                             "finish; nothing after this point ran.")}
            dvc_report.write_report(workdir, run_record)
            raise
        except Exception as exc:
            # A crash must not leave the previous run's report on disk as
            # the newest: write FAILED now, naming the crash. Write before
            # printing: the crash may be that printing no longer works.
            run_record["stop"] = {
                "result": "FAILED",
                "sentence": (f"The run crashed before it could finish ({exc}); "
                             "nothing after this point ran.")}
            path = dvc_report.write_report(workdir, run_record)
            print(f"CRASH: {exc}; writing a FAILED report.", flush=True)
            print(f"report: {path}", flush=True)
            return 1
    finally:
        lock.release()


def _stop_run(workdir, run_record, result, sentence, exit_code):
    """Record why the run ended, write the report, return the exit code."""
    run_record["stop"] = {"result": result, "sentence": sentence}
    return finish(workdir, run_record, exit_code)


def _stop_unless_gate_passes(workdir, run_record, gate_id, name, check_result,
                             next_stage):
    """Record one planning gate. None when it passed, else the exit code."""
    gate_passed, reason = check_result
    if gate_or_stop(workdir, run_record, gate_id, name, gate_passed, reason,
                    next_stage):
        return None
    return _stop_run(workdir, run_record, "FAILED",
                     f"The run failed at gate {gate_id} ({name}): {reason}. "
                     f"It stopped before {next_stage}.", 1)


def _stop_if_grill_parked(args, workdir, run_record):
    """None to go on; exit code 4 when a grill round is unfinished."""
    # Parked grill: a round file holds questions, not a spec, and the
    # runner cannot interview. Stop before Define writes anything at all.
    parked = grill_parked(workdir, args.job)
    if not parked:
        return None
    print_stage_heading("Define")
    print(f"STOP: NEEDS INPUT — {parked}", flush=True)
    if args.overwrite_grilled_spec:
        print("--overwrite-grilled-spec does not override an open grill "
              "round", flush=True)
    return _stop_run(workdir, run_record, "NEEDS INPUT",
                     f"The run did not start: {parked}. No spec was "
                     "written and nothing was built.", 4)


def _stop_unless_spec_defined(args, workdir, run_record, run_id=None):
    """Define stage, rung ceiling, and required spec sections check."""
    locked_hash = cmd_define(
        workdir, args.job, args.overwrite_grilled_spec,
        allow_thin_spec=args.allow_thin_spec, run_id=run_id)
    if locked_hash is None:
        return _stop_run(workdir, run_record, "FAILED",
                         "The run failed at Define: the spec "
                         "could not be hashed, so nothing else ran.", 1)
    run_record["locked_hash"] = locked_hash
    # The runner cannot honor a spec above micro-spec (one micro plan,
    # a post-build review only). Stop before any gate, plan or build; the
    # spec on disk is kept as written; this is a result, not a gate.
    rung_is_supported, reason = dvc_gates.check_runner_rung(workdir)
    if not rung_is_supported:
        print(f"STOP: OUT OF SCOPE — {reason}", flush=True)
        return _stop_run(workdir, run_record, "OUT OF SCOPE",
                         f"The run did not plan or build: {reason}. "
                         "The spec on disk was kept as written.", 5)
    if not args.allow_thin_spec:
        sections_ok, missing, section_reason = dvc_gates.check_spec_sections(workdir)
        if not sections_ok:
            template = dvc_gates.spec_sections_template(missing)
            print(f"STOP: SETUP NEEDED — spec missing: {', '.join(missing)}",
                  flush=True)
            print(template, flush=True)
            return _stop_run(
                workdir, run_record, "SETUP NEEDED",
                f"The run stopped before Build: {section_reason}. "
                f"Fill these sections in {DEFAULT_SPEC} and rerun "
                "(or pass --allow-thin-spec):\n\n" + template, 7)
    return None


def _stop_unless_plan_ready(args, workdir, run_record):
    """Gates G1 and G2, the Plan stage, then gate G3."""
    exit_code = _stop_unless_gate_passes(
        workdir, run_record, "G1", "define/spec-locked",
        dvc_gates.check_spec_locked(workdir, args.job), "Plan")
    if exit_code is not None:
        return exit_code
    exit_code = _stop_unless_gate_passes(
        workdir, run_record, "G2", "economy/rung-declared",
        dvc_gates.check_rung_declared(workdir), "Plan")
    if exit_code is not None:
        return exit_code
    cmd_plan(workdir, args.job)
    return _stop_unless_gate_passes(
        workdir, run_record, "G3", "plan/shaped",
        dvc_gates.check_plan_shaped(workdir), "Teardown")


def _code_snapshot(workdir):
    """The code in the workdir now, or the exception that prevented a look."""
    try:
        return dvc_cleancode.snapshot(workdir)
    except Exception as exc:
        return exc


def _clean_code_advice(before_build, after_build):
    """Advice lines on what the build changed.

    Advice must never change how a run ends, so any failure only becomes a
    line in the report.
    """
    try:
        for code in (before_build, after_build):
            if isinstance(code, Exception):
                raise code
        return dvc_cleancode.compare(before_build, after_build)
    except Exception as exc:
        return [f"Not checked: the clean-code check failed ({type(exc).__name__})."]


def _build_and_watch_spec(args, workdir, run_record):
    """Run the Build stage, noting what the builder declared meanwhile.

    Returns (spec_at_define, declared_during_build).
    """
    # Snapshot before Build. The declaration keys recorded here
    # are the only ones G7 counts as legitimate; anything added while
    # the builder holds the workdir is the builder declaring itself.
    # The Define spec bytes travel to the reviewer for the same reason:
    # the packet judges the locked spec, never the hollowed file.
    declarations_before_build = _declaration_keys(workdir)
    spec_at_define = _define_spec_bytes(workdir)
    code_before_build = _code_snapshot(workdir)
    files_before_build = dvc_select.snapshot(workdir)
    run_record["build_rc"] = cmd_build(workdir, args.build)
    run_record["changed"] = dvc_select.changed_since(files_before_build,
                                                     dvc_select.snapshot(workdir))
    _add_unreviewed(workdir, args.job, run_record["changed"])
    run_record["clean_code"] = _clean_code_advice(code_before_build,
                                                  _code_snapshot(workdir))
    # The Build window delta: declarations the builder added while it
    # held the workdir. G7 fails on any of these; a declaration from
    # outside this window stays a pass.
    declared_during_build = tuple(k for k in _declaration_keys(workdir)
                                  if k not in set(declarations_before_build))
    return spec_at_define, declared_during_build


def _stop_unless_build_passed(args, workdir, run_record):
    """Gate G5: not built, timed out and a non-zero exit all stop the run."""
    build_result = run_record["build_rc"]
    if build_result == "not-built":
        # NOT BUILT: no builder in this path, so nothing may
        # pass. Exit 2 (not 1) so it never reads as a build failure
        # either — it is the absence of a build. The goldfish never runs.
        gate_or_stop(workdir, run_record, "G5", "build/proof-green", False,
                     "NOT BUILT: no --build command; nothing executed",
                     "Teardown(review)")
        print("STOP: NOT BUILT — no --build command; run ends here.",
              flush=True)
        return _stop_run(
            workdir, run_record, "NOT BUILT",
            "The run built nothing: no --build command was "
            "given, so no builder ran. It stopped at Build "
            "before the goldfish review.", 2)
    if build_result == "timeout":
        gate_or_stop(workdir, run_record, "G5", "build/proof-green", False,
                     f"build timed out after {_build_timeout()}s; killed "
                     "so an unattended run cannot hang",
                     "Teardown(review)")
        print("STOP: build timed out; run ends here.", flush=True)
        return _stop_run(
            workdir, run_record, "FAILED",
            f"The run failed at Build: the build command "
            f"timed out after {_build_timeout()}s and was "
            f"killed. It stopped before the goldfish review.", 1)
    gate_passed, reason = dvc_gates.check_build(
        build_result, bool(args.build), _build_timeout())
    if gate_or_stop(workdir, run_record, "G5", "build/proof-green",
                    gate_passed, reason, "Teardown(review)"):
        return None
    print("STOP: build command failed; run ends here.", flush=True)
    return _stop_run(workdir, run_record, "FAILED",
                     "The run failed at Build: the build "
                     f"command exited {build_result}. "
                     "It stopped before the goldfish review.", 1)


# ---------- parked for consent ----------

def _parked_path(workdir):
    """Saved work awaiting approval. Beside the history, outside the workdir."""
    return dvc_report.history_path_for(workdir).with_suffix(".parked.json")


def _load_parked(workdir):
    """Load saved parked-work metadata for ``workdir``; return None if missing or malformed."""
    try:
        parked = json.loads(_parked_path(workdir).read_text(encoding="utf-8"))
        parked["job"], parked["run_id"], parked["changed"], parked["kept"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return parked


def _current_hash(workdir, rel):
    found = dvc_select.fingerprint_file(workdir / rel)
    return found[1] if found else None


def _why_not_reviewable(workdir, parked):
    """None when the parked work is still exactly what the build left."""
    if parked is None:
        return "there is no saved work waiting for review in this workdir"
    history = dvc_report.load_history(workdir)
    latest = history[-1] if history else {}
    if (dvc_report.history_integrity(workdir) == "tampered"
            or latest.get("run_id") != parked["run_id"]
            or latest.get("outcome") != "NEEDS CONSENT"):
        return "another run has happened here since; run the job again"
    for rel, sha in {**parked["changed"], **parked["kept"]}.items():
        if sha and _current_hash(workdir, rel) != sha:
            return f"{rel} changed since the run parked; run the job again"
    return None


def _add_unreviewed(workdir, job_description, changed):
    """Add what a parked run of the same job built and nobody has reviewed.

    A second run of the job may rebuild the same bytes. Without this they
    would count as untouched, and the review would get nothing.
    """
    parked = _load_parked(workdir)
    if parked and parked["job"] == job_description:
        for rel, sha in parked["changed"].items():
            if sha and _current_hash(workdir, rel) == sha:
                changed.setdefault(rel, sha)


def _matching_open_request_id(repo, where, allow=()):
    """Return the newest pending request id matching repo, destination, and allow patterns."""
    match = dvc_consent.find_open_request(repo, where, allow)
    return match["id"] if match else None


def _park_for_consent(args, workdir, run_record, spec_at_define, declared, stop,
                      cfg=None):
    """End the run as NEEDS CONSENT (exit 4), file/reuse a waiting request, and save review state."""
    kept = [dvc_report.LOCK_REL, "build-log.txt"]
    kept += [p.relative_to(workdir).as_posix()
             for p in (workdir / dvc_report.PLANS_REL).glob("*.md")]
    parked = {key: run_record[key] for key in
              ("job", "run_id", "gates", "build_cmd", "build_rc", "locked_hash",
               "clean_code", "changed")}
    parked["spec"] = base64.b64encode(spec_at_define or b"").decode("ascii")
    parked["declared_during_build"] = declared
    parked["program"] = dvc_env.agent_program()
    parked["since"] = args.since
    parked["include"] = list(args.include or ())
    parked["kept"] = {rel: _current_hash(workdir, rel) for rel in kept}
    path = _parked_path(workdir)
    dvc_report._atomic_write_json(path, parked)
    run_record["not_sent"] = stop.not_sent

    scripts = Path(__file__).resolve().parent
    where_flag = f'--workdir "{workdir.resolve()}"'
    review = f'python "{scripts / "dvc_run.py"}" --review-only {where_flag}'
    if args.hermes_profile:
        review += f' --hermes-profile "{args.hermes_profile}"'
    if stop.can_approve:
        cfg = cfg or dvc_goldfish._config(test_mode=args.test_mode,
                                          hermes_profile=args.hermes_profile)
        destination = cfg.get("destination") or dvc_consent.destination(cfg, workdir)
        repo = dvc_consent.repo_path(workdir)
        grant = dvc_consent.load_grant(workdir, destination)
        allow = grant["allow"] if grant else ()
        approve = dvc_consent.grant_command(
            workdir, cfg, allow, hermes_profile=args.hermes_profile)
        matching_id = None
        filing_error = None
        try:
            with dvc_consent._request_lock():
                matching_id = _matching_open_request_id(repo, destination, allow)
                if matching_id is None:
                    request = dvc_consent.write_request(
                        workdir, cfg, destination, allow, dvc_env.agent_program())
                    matching_id = request["id"]
        except (OSError, dvc_hermes.HermesReviewError) as exc:
            matching_id = None
            filing_error = " ".join(str(exc).split())
        block = dvc_consent.approval_message(
            repo, destination, approve, request_id=matching_id, review_cmd=review)
        if filing_error is not None:
            request_cmd = f'python "{scripts / "dvc_consent.py"}" request {where_flag}'
            for glob in allow:
                request_cmd += f' --allow "{glob}"'
            if args.hermes_profile:
                request_cmd += f' --hermes-profile "{args.hermes_profile}"'
            elif "hermes_profile" not in cfg:
                request_cmd += f' --base-url "{cfg["base_url"]}" --model "{cfg["model"]}"'
            detail = f" ({filing_error})" if filing_error else ""
            block += (f"\nNote: the waiting request could not be filed{detail}; "
                      f"run {request_cmd}")
        print(f"{block}\nReason: {stop}", flush=True)
        return _stop_run(
            workdir, run_record, "NEEDS CONSENT",
            f"The review is waiting, the run has not failed: {stop}. "
            f"The build output and the review packet were kept.\n{block}", 4)
    advice = "Fix that, then run the job again."
    print(f"STOP: NEEDS CONSENT — {stop}. {advice}", flush=True)
    return _stop_run(workdir, run_record, "NEEDS CONSENT",
                     f"The review is waiting, the run has not failed: {stop}. "
                     f"The build output and the review packet were kept. {advice}", 4)


def _review_selection(args, workdir, cfg, run_record):
    """Which code files this run would review, and which it would leave out."""
    where = cfg.get("destination") or dvc_consent.destination(cfg, workdir)
    grant = dvc_consent.load_grant(workdir, where)
    allow = grant["allow"] if grant else ()
    return dvc_select.review_plan(
        workdir, changed=run_record["changed"], since=args.since,
        include=args.include, pending=dvc_report.load_pending(workdir),
        allow_globs=allow,
        pending_reasons=dvc_report.load_pending_reasons(workdir)), list(allow)


def _no_code_stop(args, workdir, run_record, selection, allow):
    """Nothing to review: stop before any model call, never a pass, not FAILED."""
    run_record["not_sent"] = {"withheld": [], "left_out": selection["left_out"]}
    extra = []
    untracked = set()
    try:
        if dvc_select.git_changed_since(workdir, "HEAD"):
            extra = ["--since", "HEAD"]
    except ValueError:
        pass
    if not extra:
        untracked, _ = dvc_select.git_untracked(workdir)
        for pattern in allow or ():
            if any(dvc_select.fnmatch.fnmatch(rel, pattern) for rel in untracked):
                extra = ["--include", pattern]
                break
    command = _rerun_command(args, workdir, extra)
    advice = ""
    if untracked and not allow:
        advice = (" No --allow pattern is approved, so new files are not sent; "
                  "approve a pattern first with dvc_consent.py grant --allow GLOB.")
    print(f"STOP: NO CODE — no code file is in the review set.{advice} "
          f"Rerun with: {command}", flush=True)
    return _stop_run(
        workdir, run_record, "NO CODE",
        "The run reviewed nothing: no code file is in the review set (no file "
        "the build changed, no --since ref, no approved new file match, nothing "
        "kept from an earlier review)." + advice + " Rerun with: " + command, 6)


def _partial_pending_entries(selection):
    """Paths and saved reasons for files withheld or left out as partial."""
    paths = ([entry["path"] for entry in selection.get("withheld_code", [])]
             + [entry["path"] for entry in selection.get("left_out", [])
                if entry.get("partial")])
    reasons = {entry["path"]: entry["why"]
               for entry in selection.get("withheld_code", [])
               if entry.get("why")}
    reasons.update({entry["path"]: entry["why"]
                    for entry in selection.get("left_out", [])
                    if entry.get("partial") and entry.get("why")})
    return paths, reasons


PENDING_REVIEW_REASON = "review not yet passed"
FAILED_REVIEW_REASON = "review failed"


def _planned_pending_entries(selection, pending, pending_reasons, changed):
    """Paths and reasons to persist before the first model call."""
    planned_paths = set(pending) | set(selection.get("code", ()))
    changed_set = set(changed or ())
    planned_reasons = {
        path: reason for path, reason in (pending_reasons or {}).items()
        if not (path in changed_set and reason == dvc_select.NEEDS_OPT_IN_REASON)
    }
    for entry in selection.get("left_out", []):
        if entry.get("partial"):
            planned_paths.add(entry["path"])
            if entry.get("why"):
                planned_reasons[entry["path"]] = entry["why"]
    for path in planned_paths:
        if path in changed_set and planned_reasons.get(path) == dvc_select.NEEDS_OPT_IN_REASON:
            planned_reasons[path] = PENDING_REVIEW_REASON
        planned_reasons.setdefault(path, PENDING_REVIEW_REASON)
    return planned_paths, planned_reasons


def _save_review_pending(workdir, planned_paths, planned_reasons, selection, outcome):
    """Persist planned, sent, and partial files with a reason for each path."""
    sent_code = set(selection.get("sent_code", ()))
    left_for_pending, left_reasons = _partial_pending_entries(selection)
    all_paths = planned_paths | sent_code | set(left_for_pending)
    kept_reasons = dict(planned_reasons)
    if outcome.get("rule") != "review-error":
        for path in sent_code:
            kept_reasons[path] = FAILED_REVIEW_REASON
    kept_reasons.update(left_reasons)
    for path in all_paths:
        kept_reasons.setdefault(path, PENDING_REVIEW_REASON)
    dvc_report.save_pending(workdir, all_paths, kept_reasons)


def _stop_unless_review_passed(args, workdir, run_record, spec_at_define,
                               declared_during_build=(), cfg=None):
    """Teardown(review) stage and gate G4."""
    # Long because: selects, persists pending, runs review, handles consent park, and records G4.
    selection, allow = _review_selection(args, workdir, cfg, run_record)
    run_record["not_sent"] = {"withheld": [], "left_out": selection["left_out"]}
    if not selection["code"]:
        return _no_code_stop(args, workdir, run_record, selection, allow)
    # If the review never finishes, the report quotes the answers from here on.
    run_record["first_review_call"] = dvc_goldfish._next_call_number(workdir)
    pending = dvc_report.load_pending(workdir)
    pending_reasons = dvc_report.load_pending_reasons(workdir)
    planned_paths, planned_reasons = _planned_pending_entries(
        selection, pending, pending_reasons, run_record["changed"])
    # Save the review set before the first model call so no outage drops it.
    dvc_report.save_pending(workdir, planned_paths, planned_reasons)
    try:
        state = cmd_teardown_review(workdir, run_record["run_id"], spec_at_define,
                                    test_mode=args.test_mode,
                                    changed=run_record["changed"],
                                    since=args.since, include=args.include,
                                    pending=pending, allow_globs=allow, cfg=cfg,
                                    pending_reasons=pending_reasons)
    except dvc_consent.NeedsConsent as stop:
        return _park_for_consent(args, workdir, run_record, spec_at_define,
                                 declared_during_build, stop, cfg)
    _parked_path(workdir).unlink(missing_ok=True)  # reviewed: nothing waits
    run_record["goldfish_state"] = state
    sel = state.get("selection") or {}
    run_record["not_sent"] = {
        "withheld": list(sel.get("withheld_code", []))
                    + list(sel.get("withheld_other", [])),
        "left_out": list(sel.get("left_out", []))}
    left_for_pending, left_reasons = _partial_pending_entries(sel)
    stub_mark = " STUB — no model consulted" if state.get("stub") else ""
    if state["outcome"]["result"] == "PASS":
        if sel.get("partial"):
            run_record["partial"] = True
            dvc_report.save_pending(workdir, left_for_pending, left_reasons)
            gate_or_stop(workdir, run_record, "G4", "teardown/goldfish-pass", True,
                         f"goldfish loop PASS{stub_mark}, but "
                         f"{len(left_for_pending)} file(s) were not reviewed "
                         "(partly reviewed)",
                         "Verify")
            return None
        dvc_report.clear_pending(workdir)
        gate_or_stop(workdir, run_record, "G4", "teardown/goldfish-pass", True,
                     f"goldfish loop PASS{stub_mark}, no standing objection",
                     "Verify")
        return None
    _save_review_pending(workdir, planned_paths, planned_reasons, sel,
                         state.get("outcome") or {})
    gate_or_stop(workdir, run_record, "G4", "teardown/goldfish-pass", False,
                 f"goldfish loop ended in FAILURE{stub_mark} "
                 "(see objections above)",
                 "Verify")
    rule = state["outcome"].get("rule", "?")
    round_name = state["outcome"].get("round", "?")
    print("STOP: goldfish loop ended in FAILURE; Verify never runs.",
          flush=True)
    return _stop_run(workdir, run_record, "FAILED",
                     "The run failed at Teardown: the goldfish "
                     f"stopped it by the {rule} rule on round "
                     f"'{round_name}'. It stopped before Verify.", 1)


def _verify_and_finish(workdir, run_record, declared_during_build, start_time):
    """Verify stage (G6, G7) and the run's final result."""
    if not cmd_verify(workdir, run_record, run_record["locked_hash"],
                      declared_during_build):
        # G7 spec-stable: undeclared drift — e.g. a build that
        # rewrote the spec to "do nothing" — fails the run at Verify.
        # A Build-window self-declaration fails here too.
        print("STOP: the spec changed with no legitimate declaration; "
              "run ends here as FAILED.",
              flush=True)
        return _stop_run(workdir, run_record, "FAILED",
                         "The run failed at Verify: the spec "
                         "moved mid-run with no legitimate "
                         "declaration. "
                         "It stopped at the end, not as a pass.", 1)
    print(f"[Verify] done in {time.time() - start_time:.1f}s — "
          f"Define through Verify, zero human input.", flush=True)
    if run_record.get("partial"):
        names = [entry["path"] for entry in
                 (run_record.get("not_sent") or {}).get("withheld", [])]
        names += [entry["path"] for entry in
                  (run_record.get("not_sent") or {}).get("left_out", [])]
        print("STOP: PARTLY REVIEWED — the review passed, but files were not "
              "sent to the reviewer: " + ", ".join(names), flush=True)
        return _stop_run(
            workdir, run_record, "PARTLY REVIEWED",
            "The review passed, but these files were not reviewed: "
            + ", ".join(names)
            + ". The run is partly reviewed, not failed; the report names "
              "every file not sent, and the next run keeps them in the review "
              "set.", 9)
    return _stop_run(workdir, run_record, "SUCCEEDED",
                     "The run succeeded: all seven gates passed "
                     "and the goldfish raised no standing "
                     "objection.", 0)


def _review_saved_work(args, workdir, run_record, parked, start_time):
    """--review-only: Teardown and Verify on a parked run, with no rebuild."""
    for key in ("run_id", "gates", "build_cmd", "build_rc", "locked_hash",
                "clean_code", "changed"):
        run_record[key] = parked[key]
    if args.since is None:
        args.since = parked.get("since")
    if not args.include:
        args.include = list(parked.get("include") or ())
    declared = tuple(tuple(pair) for pair in parked["declared_during_build"])
    print(f"review only: run {parked['run_id']}; nothing is rebuilt", flush=True)
    exit_code, cfg = _preflight(args, workdir, run_record)
    if exit_code is not None:
        return exit_code
    exit_code = _stop_unless_review_passed(
        args, workdir, run_record, base64.b64decode(parked["spec"]), declared,
        cfg=cfg)
    if exit_code is not None:
        return exit_code
    return _verify_and_finish(workdir, run_record, declared, start_time)


def _run_pipeline(args, workdir, run_record, start_time):
    """Run every stage in order; return the exit code of where it ended."""
    exit_code = _stop_if_grill_parked(args, workdir, run_record)
    if exit_code is not None:
        return exit_code
    run_id = dvc_goldfish.make_run_id()
    exit_code = _stop_unless_spec_defined(args, workdir, run_record, run_id=run_id)
    if exit_code is not None:
        return exit_code
    run_record["run_id"] = run_id
    print(f"run: {run_id}", flush=True)
    exit_code = _stop_unless_plan_ready(args, workdir, run_record)
    if exit_code is not None:
        return exit_code
    exit_code, cfg = None, None
    if args.build:
        # No --build stops NOT BUILT before any reviewer setup is needed.
        exit_code, cfg = _preflight(args, workdir, run_record)
        if exit_code is not None:
            return exit_code
    spec_at_define, declared_during_build = _build_and_watch_spec(
        args, workdir, run_record)
    exit_code = _stop_unless_build_passed(args, workdir, run_record)
    if exit_code is not None:
        return exit_code
    exit_code = _stop_unless_review_passed(args, workdir, run_record,
                                           spec_at_define, declared_during_build,
                                           cfg=cfg)
    if exit_code is not None:
        return exit_code
    return _verify_and_finish(workdir, run_record, declared_during_build,
                              start_time)


if __name__ == "__main__":
    sys.exit(main())
