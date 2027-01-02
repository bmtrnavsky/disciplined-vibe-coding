"""Stage-gate record for interactive DVC sessions.

The skills say a failed gate blocks the next stage. In an interactive
session nothing enforced that: the gate list was prose. This makes the
sequence a record a machine can check.

    python scripts/dvc_stage.py --workdir . log --stage Plan --gate G3 \
        --result PASS --reason "plan file is in writing-plan shape"
    python scripts/dvc_stage.py --workdir . bypass --stage Teardown \
        --gate G4 --by Brad --why "small reversible change, review skipped"
    python scripts/dvc_stage.py --workdir . check            # whole pipeline
    python scripts/dvc_stage.py --workdir . check --before Build

`check` (run by `verify`, before any done-claim) reads the log as a sequence
of loops, one per Define-to-Verify pass, and exits 1 on any of:

1. a stage in STAGES with no PASS or logged BYPASS line in its loop — a
   skipped stage cannot be told from a silent bypass, so it counts as an
   UNLOGGED BYPASS and is a pipeline defect (SKILL.md, Gate enforcement);
2. a FAIL line that the same gate at the same stage never clears with a
   later PASS (the fix) or BYPASS (the waiver);
3. a step backward that is not rework: rework may step back only right after
   a FAIL, and a new loop starts with Define right after a Verify pass;
4. a Build with no Teardown PASS or BYPASS since the last Define, Economy or
   Plan record — the pre-build review gate the doctrine requires, so a
   re-plan needs a fresh teardown;
5. a loop that recorded Define PASS while `.pipeline/spec.lock` is missing or
   no longer hashes `.pipeline/to-spec.md` — a Define BYPASS needs no lock,
   and `log` already refuses a Define PASS with no current lock.

Every PASS is still self-attested: `check` proves a record was written, not
that the review behind it was good.

A malformed or unknown line is a defect too: the log is an audit trail,
not advice. `bypass` requires --by and --why, so the tool itself cannot
write an unlogged bypass; not running the tool is the only silent path,
and `check` reports every stage it has no line for.
"""

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

STAGES = ("Define", "Economy", "Plan", "Teardown", "Build", "Verify")
HEADLESS_STAGES = ("Define", "Economy", "Plan", "Build", "Teardown", "Verify")
SPEC_OR_PLAN = ("Define", "Economy", "Plan")
LOG_REL = ".pipeline/stages.jsonl"
SPEC_REL = ".pipeline/to-spec.md"
LOCK_REL = ".pipeline/spec.lock"
FORMAT = "dvc-stage-v1"

# The plan digest leaves out exactly two kinds of bookkeeping: the Status
# line and the card id published on a ticket heading. Both are strictly
# patterned, so any other edit still changes the digest.
PLAN_STATUS_RE = re.compile(r"^Status:[ \t]*(?:DRAFT|APPROVED)[ \t]*(?:\n|$)",
                            re.MULTILINE)
PLAN_CARD_RE = re.compile(
    r"^(###[ \t]+T\d+\b.*?)[ \t]+(?:—|--)[ \t]+card:[ \t]*[A-Za-z0-9_-]+[ \t]*$",
    re.MULTILINE)


def plan_digest(path):
    """sha256 of a plan file with its Status line and card ids left out."""
    # read_text normalises CRLF to LF, so line endings cannot move the digest.
    text = Path(path).read_text(encoding="utf-8")
    text = PLAN_CARD_RE.sub(r"\1", text)
    text = PLAN_STATUS_RE.sub("", text)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stage_position(stage_entry, stages=STAGES):
    """Where a log entry's stage sits in the pipeline order."""
    return stages.index(stage_entry["stage"])


def _stage_log_path(workdir):
    return Path(workdir) / LOG_REL


def _append_entry(workdir, stage_entry):
    """Add one line to the stage log and return the entry."""
    path = _stage_log_path(workdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file_handle:
        file_handle.write(json.dumps(stage_entry, sort_keys=True) + "\n")
    return stage_entry


def _spec_lock_problem(workdir):
    """Why ``.pipeline/spec.lock`` does not cover ``.pipeline/to-spec.md``; None if it does.

    Fails closed: a missing or unreadable lock, spec or spec_lock module
    returns the reason instead of a pass.
    """
    try:
        from spec_lock import lock_path_for, read_lock, sha256_file
    except Exception as exc:  # fail closed when the module cannot be imported
        return (f"{LOCK_REL} cannot be checked: spec_lock module unreadable "
                f"({exc}); run `python spec_lock.py --workdir . lock`")
    try:
        lock = read_lock(lock_path_for(workdir))
    except FileNotFoundError:
        return (f"{LOCK_REL} is missing; it must hold the sha256 of {SPEC_REL} "
                "— run `python spec_lock.py --workdir . lock`")
    except OSError as exc:
        return (f"{LOCK_REL} is unreadable ({exc.strerror or type(exc).__name__}); "
                f"it must hold the sha256 of {SPEC_REL} — run "
                "`python spec_lock.py --workdir . lock`")
    except ValueError as exc:
        return (f"{LOCK_REL} is not a valid lock ({type(exc).__name__}); it must "
                f"hold the sha256 of {SPEC_REL} — run "
                "`python spec_lock.py --workdir . lock`")
    try:
        current = sha256_file(Path(workdir) / SPEC_REL)
    except OSError as exc:
        return (f"{SPEC_REL} is unreadable ({exc.strerror or type(exc).__name__}); "
                f"{LOCK_REL} cannot hash it — run `python spec_lock.py --workdir . lock`")
    if lock.get("sha256") != current:
        return (f"{LOCK_REL} does not hash {SPEC_REL} "
                f"(lock {str(lock.get('sha256'))[:12]} != current {current[:12]}); "
                "run `python spec_lock.py --workdir . lock` or "
                "`python spec_lock.py --workdir . declare --by NAME --why REASON`")
    return None


def log(workdir, stage_name, gate, result, reason="", by="", bypass_reason="", plan=None,
        mode=None, run_id=None):
    """Record one stage exit. Returns the record written.

    plan= binds the record to a plan file's digest, which is how a Teardown
    pass proves it reviewed this plan body (to-tickets check reads it).
    mode="headless" with run_id= is set by dvc_run.py only (no CLI flag).
    A Define PASS is refused unless the spec lock hashes the to-spec on disk.
    """
    if stage_name not in STAGES:
        raise SystemExit(f"unknown stage {stage_name!r}; one of {', '.join(STAGES)}")
    if result not in ("PASS", "FAIL", "BYPASS"):
        raise SystemExit(f"unknown result {result!r}; PASS, FAIL or BYPASS")
    if result == "BYPASS" and not (by.strip() and bypass_reason.strip()):
        raise SystemExit("a bypass needs --by and --why: an unlogged bypass is a "
                         "pipeline defect")
    if stage_name == "Define" and result == "PASS":
        lock_problem = _spec_lock_problem(workdir)
        if lock_problem:
            raise SystemExit(f"refusing Define PASS: {lock_problem}")
    stage_entry = {"format": FORMAT, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                   "stage": stage_name, "gate": gate, "result": result,
                   "reason": reason}
    if mode == "headless" and isinstance(run_id, str) and run_id.strip():
        stage_entry["mode"] = "headless"
        stage_entry["run_id"] = run_id.strip()
    if by or bypass_reason:
        stage_entry["by"], stage_entry["why"] = by, bypass_reason
    if plan:
        root = Path(workdir).resolve()
        plan_path = Path(plan)
        plan_path = (plan_path if plan_path.is_absolute() else root / plan_path).resolve()
        if plan_path == root or root not in plan_path.parents:
            raise SystemExit(f"plan path escapes workdir: {plan}")
        if not plan_path.is_file():
            raise SystemExit(f"plan not found: {plan_path}")
        stage_entry["plan"] = plan_path.name
        stage_entry["plan_digest"] = plan_digest(plan_path)
    return _append_entry(workdir, stage_entry)


def _read_stage_log(workdir):
    """Read the stage log.

    Returns None if there is no log, (entries, None) if it parses, or
    (False, reason) if any line is not a valid entry.
    """
    path = _stage_log_path(workdir)
    if not path.is_file():
        return None
    records = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            stage_entry = json.loads(line)
        except ValueError as exc:
            return False, (f"stage log line {line_number} is not JSON ({exc}); "
                           "the log is not advisory")
        if not isinstance(stage_entry, dict) or stage_entry.get("stage") not in STAGES:
            return False, f"stage log line {line_number} names no real stage: {line.strip()[:60]}"
        records.append(stage_entry)
    return records, None


def _split_into_loops(records):
    """Split the log into Define-to-Verify loops. Each loop is a list."""
    loops = [[]]
    for stage_entry in records:
        previous_entry = loops[-1][-1] if loops[-1] else None
        if (previous_entry is not None and stage_entry["stage"] == "Define"
                and previous_entry["stage"] == "Verify"
                and previous_entry.get("result") in ("PASS", "BYPASS")):
            loops.append([])
        loops[-1].append(stage_entry)
    return loops


def _stage_ran_early(loop, stage_limit, before, stages=STAGES):
    """A stage at or past `before` was recorded after the last FAIL."""
    if stage_limit is None:
        return None
    fails = [position for position, stage_entry in enumerate(loop)
             if stage_entry.get("result") == "FAIL"]
    tail = loop[fails[-1] + 1:] if fails else loop
    for stage_entry in tail:
        if _stage_position(stage_entry, stages) >= stage_limit:
            return (f"{stage_entry['stage']} is recorded while checking the "
                    f"stages before {before}; the gate was not asked before "
                    "the stage ran")
    return None


def _build_without_teardown(loop):
    """Build with no Teardown pass since the last Define/Economy/Plan."""
    torn_down = False
    for stage_entry in loop:
        if stage_entry["stage"] in SPEC_OR_PLAN:
            torn_down = False
        elif stage_entry["stage"] == "Teardown":
            torn_down = torn_down or stage_entry.get("result") in ("PASS", "BYPASS")
        elif stage_entry["stage"] == "Build" and not torn_down:
            return ("pre-build gate: Build was recorded with no Teardown "
                    "pass since the last Define/Economy/Plan record; "
                    "teardown reviews spec and plan before code")
    return None


def _step_back_without_fail(loop, stages=STAGES):
    """An earlier stage recorded right after anything other than a FAIL."""
    for previous_entry, stage_entry in zip(loop, loop[1:]):
        if (_stage_position(stage_entry, stages) < _stage_position(previous_entry, stages)
                and previous_entry.get("result") != "FAIL"):
            return (f"stage order defect: {stage_entry['stage']} recorded "
                    f"after {previous_entry['stage']} with no failed gate "
                    "before it; rework may step back only right after a "
                    "FAIL, and a new loop starts with Define after a "
                    "Verify pass")
    return None


def _fail_never_cleared(loop, stage_limit, stages=STAGES):
    """A FAIL with no later PASS or BYPASS of the same gate and stage."""
    for position, stage_entry in enumerate(loop):
        if stage_entry.get("result") != "FAIL":
            continue
        if stage_limit is not None and _stage_position(stage_entry, stages) >= stage_limit:
            continue
        gate = stage_entry.get("gate")
        if not any(later_entry.get("gate") == gate
                   and later_entry.get("stage") == stage_entry["stage"]
                   and later_entry.get("result") in ("PASS", "BYPASS")
                   for later_entry in loop[position + 1:]):
            return (f"gate {gate} FAILED at {stage_entry['stage']} and no later "
                    f"PASS at {stage_entry['stage']}; a failed gate blocks the "
                    "next stage")
    return None


def _stage_never_logged(loop, required, before):
    """A required stage with no PASS or logged bypass."""
    passed = {stage_entry["stage"] for stage_entry in loop
              if stage_entry.get("result") in ("PASS", "BYPASS")}
    missing = [s for s in required if s not in passed]
    if not missing:
        return None
    return ("unlogged stage(s)" + (f" before {before}" if before else "")
            + ": " + ", ".join(missing)
            + " — no PASS or logged bypass, so it reads as an "
            "unlogged bypass")


def _define_pass_without_lock(loop, workdir):
    """A loop that recorded Define PASS with no spec lock hashing the spec."""
    if not any(stage_entry["stage"] == "Define"
               and stage_entry.get("result") == "PASS" for stage_entry in loop):
        return None
    problem = _spec_lock_problem(workdir)
    if problem:
        return f"spec lock: Define PASS was recorded but {problem}"
    return None


def _is_headless_loop(loop):
    """True only when every entry in the loop is a headless runner record."""
    return bool(loop) and all(
        entry.get("mode") == "headless"
        and isinstance(entry.get("run_id"), str)
        and bool(entry.get("run_id").strip())
        for entry in loop)


def _check_loop(loop, required, stage_limit=None, before=None):
    """Return (loop_is_clean, reason). The rule order is deliberate."""
    if _is_headless_loop(loop):
        active_limit = HEADLESS_STAGES.index(before) if before else None
        active_required = HEADLESS_STAGES[:active_limit] if before else HEADLESS_STAGES
        reason = (_stage_ran_early(loop, active_limit, before, HEADLESS_STAGES)
                  or _step_back_without_fail(loop, HEADLESS_STAGES)
                  or _fail_never_cleared(loop, active_limit, HEADLESS_STAGES)
                  or _stage_never_logged(loop, active_required, before))
    else:
        reason = (_stage_ran_early(loop, stage_limit, before)
                  or _build_without_teardown(loop)
                  or _step_back_without_fail(loop)
                  or _fail_never_cleared(loop, stage_limit)
                  or _stage_never_logged(loop, required, before))
    if reason:
        return False, reason
    return True, None


def check(workdir, before=None):
    """Return (passed, one-line reason). The caller prints and maps the exit code.

    before=STAGE checks only the stages that must be done before that one,
    which is how a stage exit asks "may I advance?" (execute runs
    `check --before Build`). No `before` checks the whole pipeline, which
    is what `verify` runs.
    """
    if before is not None and before not in STAGES:
        raise SystemExit(f"unknown stage {before!r}; one of {', '.join(STAGES)}")
    stage_limit = STAGES.index(before) if before else len(STAGES)
    required = STAGES[:stage_limit]

    read = _read_stage_log(workdir)
    if read is None:
        return False, (f"no stage log ({LOG_REL}): every stage is unlogged, "
                       "which counts as an unlogged bypass")
    records, log_error = read
    if log_error:
        return False, log_error
    if not records:
        return False, "stage log is empty: every stage is unlogged"

    loops = _split_into_loops(records)
    loop_count = len(loops)
    for loop_number, loop in enumerate(loops[:-1], 1):
        log_is_clean, reason = _check_loop(loop, STAGES)
        if not log_is_clean:
            return False, f"loop {loop_number} of {loop_count}: {reason}"
        reason = _define_pass_without_lock(loop, workdir)
        if reason:
            return False, f"loop {loop_number} of {loop_count}: {reason}"
    log_is_clean, reason = _check_loop(loops[-1], required, stage_limit if before else None, before)
    if not log_is_clean:
        return False, (f"loop {loop_count} of {loop_count}: {reason}" if loop_count > 1 else reason)
    reason = _define_pass_without_lock(loops[-1], workdir)
    if reason:
        return False, (f"loop {loop_count} of {loop_count}: {reason}" if loop_count > 1 else reason)

    bypasses = sum(1 for r in records if r.get("result") == "BYPASS")
    active_stages = HEADLESS_STAGES if _is_headless_loop(loops[-1]) else STAGES
    active_required = active_stages[:active_stages.index(before)] if before else active_stages
    scope = f"before {before}" if before else "whole pipeline"
    return True, (f"{scope}: {len(active_required)} stage(s) passed or bypassed "
                  f"({bypasses} logged bypass(es)); {loop_count} loop(s)")


def teardown_for_plan(workdir, plan_path):
    """Return (passed, reason): was a Teardown pass recorded against this plan body?

    It proves the pass was logged on this exact plan (digest match), not that
    the review behind it was good. Only the newest loop counts: an earlier
    loop's teardown belongs to the previous milestone.
    """
    read = _read_stage_log(workdir)
    if read is None:
        return False, "no stage log: teardown was never recorded"
    records, log_error = read
    if log_error:
        return False, log_error

    last_teardown = None
    for stage_entry in _split_into_loops(records)[-1]:
        if stage_entry["stage"] in SPEC_OR_PLAN:
            last_teardown = None
        elif stage_entry["stage"] == "Teardown":
            last_teardown = stage_entry if stage_entry.get("result") in ("PASS", "BYPASS") else None
    if last_teardown is None:
        return False, ("no Teardown pass since the last Define/Economy/Plan "
                       "record in the current loop, or the latest Teardown "
                       "record is a FAIL")
    if not last_teardown.get("plan_digest"):
        return False, ("the Teardown pass carries no plan digest; log it with "
                       "--plan <plan file>")
    current_digest = plan_digest(plan_path)
    if last_teardown["plan_digest"] != current_digest:
        return False, ("plan changed since Teardown passed; re-run teardown "
                       "and log it with --plan")
    return True, f"teardown {last_teardown['result']} on this plan (digest {current_digest[:12]})"


def main(argv=None):
    """Command line: log, bypass or check.

    `check` returns 1 when the record has a defect.
    """
    parser = argparse.ArgumentParser(description="DVC interactive stage-gate record")
    parser.add_argument("--workdir", default=".")
    subcommands = parser.add_subparsers(dest="cmd", required=True)

    log_parser = subcommands.add_parser("log", help="record one stage exit")
    log_parser.add_argument("--stage", required=True)
    log_parser.add_argument("--gate", required=True)
    log_parser.add_argument("--result", required=True, choices=("PASS", "FAIL"))
    log_parser.add_argument("--reason", default="")
    log_parser.add_argument("--plan", default=None,
                            help="bind this record to a plan file's digest")

    bypass_parser = subcommands.add_parser("bypass", help="record a user-approved waiver")
    bypass_parser.add_argument("--stage", required=True)
    bypass_parser.add_argument("--gate", required=True)
    bypass_parser.add_argument("--by", required=True, help="who approved the waiver")
    bypass_parser.add_argument("--why", required=True, help="why it was waived")
    bypass_parser.add_argument("--reason", default="")
    bypass_parser.add_argument("--plan", default=None,
                               help="bind this record to a plan file's digest")

    check_parser = subcommands.add_parser(
        "check", help="fail on a skipped, failed or out-of-order stage")
    check_parser.add_argument("--before", default=None,
                              help="check only the stages that must pass before this one")

    args = parser.parse_args(argv)
    if args.cmd == "check":
        log_is_clean, reason = check(args.workdir, args.before)
        print(f"{'stage gates: OK' if log_is_clean else 'STAGE GATE DEFECT'}: {reason}",
              flush=True)
        return 0 if log_is_clean else 1
    stage_entry = log(args.workdir, args.stage, args.gate,
                      "BYPASS" if args.cmd == "bypass" else args.result,
                      args.reason, getattr(args, "by", ""), getattr(args, "why", ""),
                      args.plan)
    print(f"{stage_entry['result']} recorded: {stage_entry['stage']} {stage_entry['gate']}",
          flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
