"""End-of-run report for the autonomous DVC run.

Brad is not watching while the run goes, so this file is the only thing
he sees afterwards. It answers eight questions in plain words:

1. What was built -- the job, the spec that governed it, what came out.
2. What the goldfish objected to -- every objection, quoted verbatim.
3. What the elephant changed in response to each objection.
4. How many rounds it took, and which stop rule fired (if any).
5. Which gates ran and the outcome of each (pass, fail, advisory).
6. Whether the spec moved mid-run -- when and by how much.
7. Why the run stopped, in one plain sentence.
8. Which runs came before -- every run in this workdir, oldest first.

The report never overstates: a run stopped by a stop rule says FAILED,
never "completed with notes". It is written to
`.pipeline/run-report.md` inside the workdir, and the run prints
`report: <path>` as its last line so it can be found later.
"""

import hashlib
import json
import os
import stat
import tempfile
import time
from pathlib import Path

import dvc_env

REPORT_REL = ".pipeline/run-report.md"
SPEC_REL = ".pipeline/to-spec.md"
LOCK_REL = ".pipeline/spec.lock"
PLANS_REL = ".pipeline/plans"
GOLDFISH_REL = ".pipeline/goldfish.json"
PACKETS_REL = ".pipeline/packets"
REVIEWS_REL = ".pipeline/reviews/goldfish"
WAYFINDER_REL = ".pipeline/wayfinder.md"
RUNS_REL = ".pipeline/runs.json"  # copy of the run history inside the workdir
HISTORY_ENV = "DVC_HISTORY_DIR"  # tests point the outside store at a tmp dir


def history_path_for(workdir):
    """Authoritative history file: outside the build-writable workdir.

    The build owns the workdir before and during the run, so a record
    that lives inside it can be emptied to erase a FAIL. This path is outside
    the workdir but not out of reach: the build keeps HOME, so it could write here.
    One file per workdir, named by the resolved workdir's hash, under
    ~/.dvc/history (or $DVC_HISTORY_DIR, which tests use to isolate).
    """
    override = os.environ.get(HISTORY_ENV, "")
    base = Path(override) if override else dvc_env.dvc_home() / "history"
    digest = hashlib.sha256(
        str(Path(workdir).resolve()).encode("utf-8")).hexdigest()[:16]
    return base / f"{digest}.json"


def review_path_for(workdir):
    """The pending review set: files not yet passed by a reviewer."""
    return history_path_for(workdir).with_suffix(".review.json")


def _atomic_write_json(path, payload):
    """Write JSON outside the workdir atomically (tmp + replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(payload, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def load_pending(workdir):
    """Paths kept in the review set until a review passes."""
    try:
        data = json.loads(review_path_for(workdir).read_text(encoding="utf-8"))
        return [str(entry) for entry in data.get("pending", [])
                if isinstance(entry, str)]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def load_pending_reasons(workdir):
    """Map of pending path to saved reason for why each file is pending."""
    try:
        data = json.loads(review_path_for(workdir).read_text(encoding="utf-8"))
        pending_set = {entry for entry in data.get("pending", [])
                       if isinstance(entry, str)}
        raw_reasons = data.get("reasons", {})
        if not isinstance(raw_reasons, dict):
            return {}
        return {str(path): str(reason) for path, reason in raw_reasons.items()
                if path in pending_set and isinstance(reason, str) and reason}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save_pending(workdir, paths, reasons=None):
    """Keep these paths (and optional per-path reasons) until a review passes."""
    sorted_paths = sorted(set(paths))
    path_set = set(sorted_paths)
    kept_reasons = {}
    if isinstance(reasons, dict):
        kept_reasons = {str(path): str(reason)
                        for path, reason in reasons.items()
                        if path in path_set and isinstance(reason, str) and reason}
    try:
        _atomic_write_json(review_path_for(workdir),
                           {"pending": sorted_paths, "reasons": kept_reasons})
    except OSError:
        pass


def clear_pending(workdir):
    """Forget the review set after a full review passed."""
    try:
        review_path_for(workdir).unlink()
    except OSError:
        pass


def _entry_hash(entry):
    """Hash of one history entry, chaining to the previous entry's hash."""
    body = {k: v for k, v in entry.items() if k not in ("hash",)}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def history_integrity(workdir):
    """Check the outside history chain: ok / tampered / legacy / empty.

    A rewrite (emptied file, dropped or edited entry) breaks the hash
    chain and reads as tampered — never as a clean record. Tampered
    still refuses (fail closed); the report names it.
    """
    path = history_path_for(workdir)
    try:
        history_text = path.read_text(encoding="utf-8")
    except OSError:
        return "legacy" if (Path(workdir) / RUNS_REL).is_file() else "empty"
    try:
        rows = json.loads(history_text)
    except ValueError:
        return "tampered"
    if not isinstance(rows, list):
        return "tampered"
    if not rows:
        return "empty"
    prev = "genesis"
    for entry in rows:
        if not isinstance(entry, dict) or entry.get("prev") != prev:
            return "tampered"
        if _entry_hash(entry) != entry.get("hash"):
            return "tampered"
        prev = entry["hash"]
    return "ok"


def _read_rows(path):
    """The JSON list in a history file; None if missing or not a list."""
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rows if isinstance(rows, list) else None
GATE_ORDER = ("G1", "G2", "G3", "G4", "G5", "G6", "G7")


def _one_line(text):
    """Collapse free text to one line.

    --job and --build are free text (often model-derived). Interpolated
    raw, a newline + 'Result: SUCCEEDED' forges a leading verdict above
    the true one in the one artifact Brad reads. One line, always.
    """
    return " ".join(str(text).split())


def new_record(job_description):
    """Blank run record; dvc_run fills it in as stages complete."""
    return {
        "job": job_description,
        "run_id": None,
        "program": None,         # which agent program started the run, when known
        "t0": time.time(),
        "elapsed_s": None,
        "locked_hash": None,
        "gates": [],             # dicts: id, name, outcome PASS/FAIL, reason
        "advisories": (),        # (aid, name, why); dvc_run fills from dvc_gates
        "goldfish_state": None,  # dvc_goldfish state dict, once Teardown runs
        "clean_code": [],        # advice lines on what the build changed
        "first_review_call": None,  # number of this run's first call record
        "not_sent": None,        # {"withheld": [...], "left_out": [...]}
        "partial": False,        # review passed but some code was not reviewed
        "build_cmd": "",
        "build_rc": None,        # None = Build never ran
        "stop": {"result": "FAILED", "sentence": "The run never started."},
    }


def _short_hash(full_hash):
    return (full_hash or "?")[:12]


def _file_sha256(path):
    """The file's sha256, read in pieces so its size does not matter."""
    digest = hashlib.sha256()
    with open(path, "rb") as file_handle:
        for chunk in iter(lambda: file_handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _rung_line(spec_text):
    """The spec's rung line, or an empty string if it has none."""
    for line in spec_text.splitlines():
        if line.strip().lower().startswith("rung:"):
            return line.strip()
    return ""


def _section_built(workdir, run_record):
    """Report section 1: the job, spec, plan, build result and files written."""
    lines = ["## 1. What was built", ""]
    lines.append(f"- Job: {_one_line(run_record['job'])}")
    spec = workdir / SPEC_REL
    try:
        spec_text = spec.read_text(encoding="utf-8")
    except OSError as exc:
        spec_text = ""
        lines.append(f"- Spec: {SPEC_REL} unreadable ({exc})")
    if spec_text:
        rung = _rung_line(spec_text)
        lines.append("- Spec: " + SPEC_REL +
                     f" (locked sha256:{_short_hash(run_record['locked_hash'])})")
        lines.append(f"  Rung: {rung}" if rung else
                     "  Rung: no rung sentence in the spec")
    plans = sorted((workdir / PLANS_REL).glob("*.md"))
    if plans:
        lines.append("- Plan: " + ", ".join(p.name for p in plans) +
                     f" in {PLANS_REL}/")
    else:
        lines.append("- Plan: none written (the run stopped before Plan)")
    if run_record["build_rc"] is None:
        lines.append("- Build: never ran")
    elif run_record["build_rc"] == "not-built":
        lines.append("- Build: NOT BUILT -- no --build command given; "
                     "nothing executed, the goldfish never ran")
    elif run_record["build_rc"] == "timeout":
        lines.append(f"- Build: `{_one_line(run_record['build_cmd'])}` TIMED OUT and was "
                     f"killed (DVC_BUILD_TIMEOUT)")
    elif not run_record["build_cmd"]:
        lines.append("- Build: no --build command (skeleton); "
                     "nothing executed")
    else:
        lines.append(f"- Build: `{_one_line(run_record['build_cmd'])}` "
                     f"exited {run_record['build_rc']}")
    made = [p for p in (SPEC_REL, LOCK_REL, GOLDFISH_REL,
                        WAYFINDER_REL)
            if (workdir / p).is_file()]
    made += [f"{PLANS_REL}/{p.name}" for p in plans]
    packets = sorted((workdir / PACKETS_REL).iterdir()) if (workdir / PACKETS_REL).is_dir() else []
    made += [f"{PACKETS_REL}/{p.name}/" for p in packets if p.is_dir()]
    calls = sorted((workdir / REVIEWS_REL).glob("call-*.json")) if (workdir / REVIEWS_REL).is_dir() else []
    made += [f"{REVIEWS_REL}/{c.name}" for c in calls]
    # The report itself: it exists by the time anyone reads this.
    made.append(REPORT_REL)
    lines.append(f"- Outputs on disk: {', '.join(made) if made else 'none'}")
    not_sent = run_record.get("not_sent") or {}
    for entry in not_sent.get("withheld", []):
        lines.append(f"- Withheld (never sent): {entry['path']} — {entry['why']}")
    for entry in not_sent.get("left_out", []):
        lines.append(f"- Left out (never sent): {entry['path']} — {entry['why']}")
    return lines


def _fail_verdicts(state):
    """The review verdicts that failed."""
    return [v for v in state.get("verdicts", [])
            if v.get("verdict") == "FAIL"]


def _unfinished_review(workdir, run_record):
    """What came back from a review that started but never finished.

    Returns report lines, or None when Teardown finished or never started.
    """
    first_call = run_record.get("first_review_call")
    if run_record.get("goldfish_state") is not None or first_call is None:
        return None
    lines = ["Teardown started but did not finish. Answers received:"]
    for path in sorted((Path(workdir) / REVIEWS_REL).glob("call-*.json")):
        try:
            if int(path.stem.split("-")[-1]) < first_call:
                continue  # an earlier run's answer
            results = json.loads(path.read_text(encoding="utf-8"))["results"]
            lines += [f"- '{_one_line(round_name)}': {answer['verdict'].upper()} "
                      f"{_one_line(answer['note'])}"
                      for round_name, answer in results.items()]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue  # an unreadable record must not stop the report
    if len(lines) == 1:
        lines = ["Teardown started but did not finish. No answer was recorded."]
    return lines


def _section_objections(state, unfinished=None):
    """Report section 2: every objection, quoted, grouped by round."""
    lines = ["## 2. What the goldfish objected to", ""]
    if unfinished:
        return lines + unfinished
    if state is None:
        lines.append("Teardown never ran, so the goldfish reviewed nothing.")
        return lines
    if state.get("stub"):
        lines.append("STUB — this review used canned verdicts; "
                     "no model was consulted.")
        lines.append("")
    fails = _fail_verdicts(state)
    if not fails:
        lines.append("Nothing. The goldfish reviewed "
                     f"{len(state.get('rounds', []))} round(s) "
                     "and raised no objection.")
        return lines
    for round_name in state.get("rounds", []):
        round_failures = [verdict for verdict in fails if verdict.get("round") == round_name]
        if not round_failures:
            continue
        objection_count = sum(len(verdict.get("objections", [])) for verdict in round_failures)
        lines.append(f"### Round '{round_name}' -- {objection_count} objection(s)")
        lines.append("")
        for verdict in round_failures:
            for objection in verdict.get("objections", []):
                lines.append(f"- Review #{verdict.get('seq')}, quoted verbatim:")
                lines.append(f"  > {objection}")
        lines.append("")
    return lines


def _section_responses(state, unfinished=None):
    """Report section 3: what the elephant did after each failure."""
    lines = ["## 3. What changed in response", ""]
    if unfinished:
        return lines + ["Teardown did not finish, so nothing changed."]
    if state is None:
        lines.append("Teardown never ran, so nothing changed.")
        return lines
    fails = _fail_verdicts(state)
    if not fails:
        lines.append("Nothing needed changing -- there were no objections.")
        return lines
    seen = {}
    for verdict in fails:
        seen.setdefault(verdict.get("round"), []).append(verdict)
    for round_name, round_failures in seen.items():
        for i, verdict in enumerate(round_failures, 1):
            lines.append(f"- After '{round_name}' failure {i} of {len(round_failures)} "
                         f"(review #{verdict.get('seq')}): "
                         f"{verdict.get('elephant_response')
                              or 'no response recorded'}")
    lines.append("- The spec itself was never touched to force a pass "
                 "(the loop forbids it).")
    return lines


def _section_rounds(state, unfinished=None):
    """Report section 4: how many reviews ran and how the loop ended."""
    lines = ["## 4. How many rounds it took", ""]
    if unfinished:
        return lines + ["Teardown did not finish; section 2 lists what came back."]
    if state is None:
        lines.append("No rounds ran -- the run stopped before Teardown.")
        return lines
    rounds = state.get("rounds", [])
    verdicts = state.get("verdicts", [])
    passes = sum(1 for v in verdicts if v.get("verdict") == "PASS")
    fails = sum(1 for v in verdicts if v.get("verdict") == "FAIL")
    reviews_per_round = ", ".join(
        f"'{r}': {state.get('per_round', {}).get(r, {}).get('attempts', '?')}"
        " review(s)" for r in rounds)
    lines.append(f"- Rounds: {', '.join(rounds)} ({len(rounds)} rounds).")
    lines.append(f"- Reviews: {len(verdicts)} total "
                 f"({passes} pass(es), {fails} failure(s); {reviews_per_round}).")
    outcome = state.get("outcome") or {}
    if outcome.get("result") == "PASS":
        lines.append(f"- Ending: success -- all rounds passed after "
                     f"{outcome.get('failures_total', fails)} "
                     "objection(s) answered."
                     + (" STUB — no model was consulted."
                        if state.get("stub") else ""))
    elif outcome.get("rule") == "first-fail":
        lines.append("- Ending: stopped at the first FAIL -- nothing is "
                     "reworked in this run, so the reviewer was not asked "
                     "again.")
    elif outcome.get("rule") == "same-round":
        lines.append(f"- Ending: stopped by the same-round rule -- "
                     f"'{outcome.get('round')}' failed "
                     f"{state.get('same_round_limit', 2)} times in a row, "
                     "no third attempt.")
    elif outcome.get("rule") == "review-error":
        lines.append("- Ending: stopped by a review error -- the packet or "
                     "provider was unusable, so the round could not pass "
                     "(fail closed, never a silent pass).")
    else:
        lines.append("- Ending: stopped by the total cap -- "
                     f"{outcome.get('failures_total', fails)} failures "
                     f"(cap {state.get('total_failure_cap', '?')}).")
    return lines


def _section_gates(run_record):
    """Report section 5: each gate's result, then the advisory items."""
    lines = ["## 5. Gates", ""]
    ran = {gate["id"] for gate in run_record["gates"]}
    for gate in run_record["gates"]:
        lines.append(f"- {gate['id']} {gate['name']}: "
                     f"{gate['outcome']} -- {gate['reason']}")
    for gate_id in GATE_ORDER:
        if gate_id not in ran:
            lines.append(f"- {gate_id}: never ran -- the run stopped before it")
    lines.append("")
    lines.append("Advisory (no machine check can evaluate these; "
                 "they never block):")
    lines.append("")
    for advisory_id, name, reason in run_record["advisories"]:
        lines.append(f"- {advisory_id} {name}: ADVISORY -- {reason}")
    return lines


def _section_spec_drift(workdir, run_record):
    """Report section 6: whether the spec moved and who declared it."""
    lines = ["## 6. Did the spec move", ""]
    try:
        current = _file_sha256(workdir / SPEC_REL)
    except OSError as exc:
        lines.append(f"- The spec is unreadable now ({exc}); "
                     f"lock was sha256:{_short_hash(run_record['locked_hash'])}.")
        return lines
    lines.append(f"- Lock at Define: sha256:{_short_hash(run_record['locked_hash'])}; "
                 f"now: sha256:{_short_hash(current)}.")
    try:
        lock_text = (workdir / LOCK_REL).read_text(encoding="utf-8")
        declarations = json.loads(lock_text).get("declarations", [])
    except (OSError, ValueError):
        declarations = None
    if declarations is None:
        lines.append("- The lock is missing or unreadable; "
                     "no declarations could be read.")
        return lines
    if current != run_record["locked_hash"]:
        lines.append("- The spec moved mid-run.")
    else:
        lines.append("- The spec did not move during the run.")
    if not declarations:
        lines.append("- Declarations: none recorded in the lock.")
        if current != run_record["locked_hash"]:
            lines.append("- It moved without a declaration -- "
                         "no by/why was recorded.")
    else:
        lines.append(f"- Declarations: {len(declarations)} recorded:")
        for declaration in declarations:
            when = time.strftime("%Y-%m-%d %H:%M",
                                 time.localtime(declaration.get("at", 0)))
            lines.append(f"  - {when} by {declaration.get('by')}: {declaration.get('why')} "
                         f"(sha256:{_short_hash(declaration.get('old'))} -> "
                         f"sha256:{_short_hash(declaration.get('new'))})")
    return lines


def render(workdir, run_record):
    """Full report text for a finished or stopped run."""
    workdir = Path(workdir)
    run_result = run_record["stop"]["result"]
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(run_record["t0"]))
    elapsed_seconds = run_record.get("elapsed_s") or 0.0
    head = [f"# Run report -- {_one_line(run_record['job'])}", "",
            f"Result: {run_result}",
            run_record["stop"]["sentence"]]
    if isinstance(run_record.get("goldfish_state"), dict) and \
            run_record["goldfish_state"].get("stub"):
        head.append("STUB — Teardown review used canned verdicts; "
                    "no model was consulted.")
    head += ["",
             f"Run: {run_record['run_id'] or 'never started'} - {when} - "
             f"took {elapsed_seconds:.1f}s - workdir {workdir}"]
    if run_record.get("program"):
        head.append(f"Program: {run_record['program']}")
    head += [""]
    unfinished = _unfinished_review(workdir, run_record)
    parts = [head,
             _section_built(workdir, run_record), [""],
             _section_objections(run_record["goldfish_state"], unfinished), [""],
             _section_responses(run_record["goldfish_state"], unfinished), [""],
             _section_rounds(run_record["goldfish_state"], unfinished), [""],
             _section_gates(run_record), [""],
             _section_spec_drift(workdir, run_record), [""],
             ["## 7. Why it stopped", "", run_record["stop"]["sentence"], ""],
             [""],
             _section_history(run_record.get("history") or [], workdir), [""],
             _section_clean_code(run_record.get("clean_code"))]
    report_lines = []
    for part in parts:
        report_lines.extend(part)
    return "\n".join(report_lines).rstrip() + "\n"


def load_history(workdir):
    """Every recorded run for this workdir, oldest first. Never raises.

    Authoritative store is the outside file: emptying the
    workdir mirror cannot erase a FAIL. The workdir file is read
    when the outside file is missing or unreadable.
    """
    rows = _read_rows(history_path_for(workdir))
    if rows is not None:
        return rows
    rows = _read_rows(Path(workdir) / RUNS_REL)
    return rows if rows is not None else []


def _safe_target(workdir, target):
    """Verify target stays inside workdir and has no symlink components.

    Checks every existing component from workdir down to target with lstat,
    refuses hardlinks on the target file, and checks resolved containment
    within Path(workdir).resolve(). Raises OSError on any violation.
    """
    workdir_path = Path(workdir)
    root = workdir_path.resolve()
    target_path = Path(target)
    try:
        rel = target_path.relative_to(workdir_path)
    except ValueError:
        try:
            rel = target_path.relative_to(root)
        except ValueError:
            raise OSError(
                f"refusing write outside workdir: {target_path}") from None
    if any(part == ".." for part in rel.parts):
        raise OSError(f"refusing write with '..' component: {target_path}")
    current_path = root
    for part in rel.parts:
        current_path = current_path / part
        try:
            file_stat = os.lstat(current_path)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(file_stat.st_mode):
            raise OSError(f"refusing write through symlink: {current_path}")
        if (current_path == root / rel and not stat.S_ISDIR(file_stat.st_mode)
                and file_stat.st_nlink > 1):
            raise OSError(
                f"refusing write through hardlink ({file_stat.st_nlink} links): "
                f"{current_path}")
        resolved_current_path = current_path.resolve()
        if resolved_current_path != root and root not in resolved_current_path.parents:
            raise OSError(
                f"refusing write resolving outside workdir: {current_path}")
    resolved = current_path.resolve()
    if resolved == root or root not in resolved.parents:
        raise OSError(f"refusing write resolving outside workdir: {target_path}")
    return current_path


def safe_write_bytes(workdir, target, data: bytes) -> Path:
    """Write bytes inside workdir without following symlinks or escaping."""
    current_path = _safe_target(workdir, target)
    current_path.parent.mkdir(parents=True, exist_ok=True)
    current_path = _safe_target(workdir, current_path)
    flags = (os.O_WRONLY | os.O_CREAT | os.O_TRUNC
             | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_BINARY", 0))
    file_descriptor = os.open(os.fspath(current_path), flags, 0o644)
    with os.fdopen(file_descriptor, "wb") as file_handle:
        file_handle.write(data)
    return current_path


def safe_write_text(workdir, target, text: str, encoding="utf-8") -> Path:
    """Write UTF-8 text inside workdir without following symlinks/escapes.

    A broken character is written as its escape code: it must never stop a
    FAILED report from being saved.
    """
    return safe_write_bytes(workdir, target,
                            text.encode(encoding, "backslashreplace"))


def last_failed_run(workdir):
    """The latest run if it failed, else None.

    Only the newest entry blocks: a SUCCEEDED run after an old FAIL
    clears the coast. Anything else lets a stale FAIL block fresh
    work forever, which is a different bug. A tampered outside history
    chain fails closed so rewriting history cannot dodge the refusal.
    """
    if history_integrity(workdir) == "tampered":
        return {"run_id": "tampered", "job": "?", "outcome": "FAILED",
                "rule": "history-tampered", "rounds": "?",
                "tampered": True}
    rows = [r for r in load_history(workdir) if isinstance(r, dict)]
    if not rows:
        return None
    latest = rows[-1]
    return latest if latest.get("outcome") == "FAILED" else None


def refusal_text(prior):
    """What a re-run over a FAILED run must print and then stop on."""
    if prior.get("tampered"):
        return ("REFUSED: run history integrity check failed (tampered). "
                "It stays on the record. Re-run with --fresh to start a "
                "new run that cites this one.")
    return (f"REFUSED: workdir holds a FAILED run ({prior.get('run_id')}; "
            f"job {prior.get('job')!r}, rule {prior.get('rule')}, "
            f"{prior.get('rounds', '?')} rounds). It stays on the record. "
            "Re-run with --fresh to start a new run that cites this one.")


def _section_history(entries, workdir=None):
    """Report section 8: earlier runs here and whether history is intact."""
    lines = ["## 8. Run history in this workdir", ""]
    if workdir is not None:
        lines.append(f"- History file: {history_path_for(workdir)} "
                     f"(outside the workdir, so the build cannot rewrite it; "
                     f"integrity: {history_integrity(workdir)}).")
        lines.append("")
    if not entries:
        lines.append("This is the first recorded run here.")
        return lines
    lines.append(f"- Runs recorded: {len(entries)} (oldest first).")
    for entry in entries:
        lines.append(f"- {entry.get('run_id')}: {entry.get('outcome')} -- "
                     f"{_one_line(entry.get('job'))} "
                     f"({entry.get('rounds', '?')} rounds, rule {entry.get('rule')}, "
                     f"{entry.get('when', '?')})")
    return lines


def _section_clean_code(advice_lines):
    """Report section 9, or nothing when the build changed no code."""
    if not advice_lines:
        return []
    return ["## 9. Clean-code advice (not a gate)", "",
            *(_one_line(line) for line in advice_lines)]


def append_history(workdir, entry):
    """Append one run to the history; the list only ever grows.

    The outside file is authoritative and hash-chained so
    a rewrite is detectable; the write is atomic (tmp + replace). The
    workdir file stays as a convenience mirror for readers.
    """
    path = history_path_for(workdir)
    rows = _read_rows(path)
    if rows is None:
        rows = _read_rows(Path(workdir) / RUNS_REL) or []
    # Re-chain legacy (pre-fix) rows missing chain keys so the upgrade
    # keeps their FAILs blocking; rows carrying hash keys that no longer
    # verify are left untouched — history_integrity reports them tampered.
    chained = []
    prev = "genesis"
    for row in rows:
        row = dict(row)
        if "hash" not in row and "prev" not in row:
            row["prev"] = prev
            row["hash"] = _entry_hash(row)
        chained.append(row)
        prev = row.get("hash") or prev
    rows = chained
    entry = dict(entry)
    entry["prev"] = prev
    entry["hash"] = _entry_hash(entry)
    rows = rows + [entry]
    temp_path = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
        os.replace(temp_path, path)
    except OSError:
        # A restricted sandbox has no writable state folder; the run still
        # records its report and workdir mirror, and the preflight stops it.
        try:
            temp_path.unlink()
        except OSError:
            pass
    mirror = Path(workdir) / RUNS_REL
    safe_write_text(workdir, mirror, json.dumps(rows, indent=2) + "\n")
    return rows


def history_entry(run_record):
    """One readable line of history from a finished run record."""
    state = run_record.get("goldfish_state") or {}
    outcome = (state.get("outcome") or {}) if isinstance(state, dict) else {}
    if isinstance(state, dict) and state.get("rounds"):
        rounds = len(state["rounds"])
    else:
        rounds = 0
    entry = {
        "run_id": run_record.get("run_id") or "never started",
        "job": run_record.get("job"),
        "outcome": run_record["stop"]["result"],
        "rule": outcome.get("rule", "-"),
        "rounds": rounds,
        "when": time.strftime("%Y-%m-%d %H:%M", time.localtime(run_record["t0"])),
    }
    if run_record.get("program"):
        entry["program"] = run_record["program"]
    return entry


def write_report(workdir, run_record):
    """Render the report, write it under the workdir, return its path."""
    workdir = Path(workdir)
    run_record["elapsed_s"] = time.time() - run_record["t0"]
    # The report carries the history including this run, so a re-run can
    # never overwrite the past — it cites it. Refusals never reach here.
    entries = load_history(workdir) + [history_entry(run_record)]
    run_record["history"] = entries
    path = workdir / REPORT_REL
    safe_write_text(workdir, path, render(workdir, run_record))
    append_history(workdir, history_entry(run_record))
    return path
