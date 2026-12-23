"""Publish gate for to-tickets: approval is recorded, not claimed.

    python scripts/dvc_tickets.py --interactive --by Brad --tickets T1,T2 approve
    python scripts/dvc_tickets.py --tickets T1,T2 check

`approve` refuses without the explicit `--interactive` flag. That flag is
the only interactivity signal this pack uses: nothing infers headless from
context, a prompt, or a session shape. A headless run therefore cannot
record approval, so `check` fails and it cannot publish — it drafts and
stops, which is what the skill says it does.

The approval binds the plan's digest and the exact ticket set. The digest
is the file's sha256 with two bookkeeping lines left out: its `Status:` line
and the `— card: <id>` ids written on ticket headings at publish. So the
plan can be stamped APPROVED and have its cards recorded without breaking
the approval; every other edit does break it. `check` also requires a
Teardown pass recorded against that same digest, which proves teardown ran
on this plan, not that the review was good. Approvals append: the file is
an audit trail, and `check` reads the newest matching record. Records older
than v2 carry no digest; they are compared by raw sha256.
"""

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dvc_stage  # noqa: E402

APPROVALS_REL = ".pipeline/ticket-approval.json"
PLANS_REL = ".pipeline/plans"
FORMAT = "dvc-tickets-v2"


def _file_sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _plan_path(workdir, plan):
    """The plan to approve or check.

    Refuses a path outside the workdir, or no --plan when there is not
    exactly one plan file.
    """
    if plan:
        root = Path(workdir).resolve()
        path = Path(plan)
        path = (path if path.is_absolute() else root / path).resolve()
        if path == root or root not in path.parents:
            raise SystemExit(f"plan path escapes workdir: {plan}")
        return path
    plans = sorted((Path(workdir) / PLANS_REL).glob("*.md"))
    if len(plans) != 1:
        raise SystemExit(f"cannot pick the plan ({len(plans)} under {PLANS_REL}/); "
                         "pass --plan")
    return plans[0]


def _ticket_ids(ticket_list):
    """The comma-separated ids, stripped, unique and sorted."""
    return sorted({t.strip() for t in (ticket_list or "").split(",") if t.strip()})


def _load_approvals(workdir):
    """Every recorded approval. Refuses to go on if the file is unreadable."""
    path = Path(workdir) / APPROVALS_REL
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"{APPROVALS_REL} unreadable ({exc}); refusing") from None
    return data.get("approvals") or []


def approve(workdir, plan_ref, tickets, by):
    """Record that `by` approved these tickets for this plan body.

    Refuses with no ticket ids or no plan file.
    """
    ticket_ids = _ticket_ids(tickets)
    if not ticket_ids:
        raise SystemExit("no ticket ids given; nothing to approve")
    plan = _plan_path(workdir, plan_ref)
    if not plan.is_file():
        raise SystemExit(f"plan not found: {plan}")
    approval = {"format": FORMAT, "approved_by": by,
                "approved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "tickets": ticket_ids, "plan": plan.name, "plan_sha256": _file_sha256(plan),
                "plan_digest": dvc_stage.plan_digest(plan)}
    path = Path(workdir) / APPROVALS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"format": FORMAT, "approvals": _load_approvals(workdir) + [approval]}
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return approval


def check(workdir, plan_ref, tickets):
    """Return (passed, one-line reason). Fails closed: no record, no publish."""
    ticket_ids = _ticket_ids(tickets)
    if not ticket_ids:
        return False, "no ticket ids given; nothing to publish"
    plan = _plan_path(workdir, plan_ref)
    if not plan.is_file():
        return False, f"plan not found: {plan}"
    raw_sha256 = _file_sha256(plan)
    digest = dvc_stage.plan_digest(plan)
    reasons = []
    for approval in reversed(_load_approvals(workdir)):
        if approval.get("plan") != plan.name:
            continue
        # v1 records carry no digest; they keep the raw-sha comparison.
        if approval.get("plan_digest"):
            changed = approval["plan_digest"] != digest
        else:
            changed = approval.get("plan_sha256") != raw_sha256
        if changed:
            reasons.append(f"plan body changed since {approval.get('approved_by')} "
                           f"approved it ({approval.get('approved_at')}); the Status "
                           "line and card ids do not count; re-approve")
            continue
        approved = approval.get("tickets") or []
        missing = [t for t in ticket_ids if t not in approved]
        if missing:
            reasons.append("tickets not approved: " + ", ".join(missing))
            continue
        extra = [t for t in approved if t not in ticket_ids]
        if extra:
            reasons.append("approval covers tickets not in this cut: "
                           + ", ".join(extra))
            continue
        teardown_passed, reason = dvc_stage.teardown_for_plan(workdir, plan)
        if not teardown_passed:
            return False, f"teardown gate: {reason}"
        return True, (f"publish approved by {approval.get('approved_by')} at "
                      f"{approval.get('approved_at')} (plan digest {digest[:12]}); "
                      f"{reason}")
    if reasons:
        return False, reasons[0]
    return False, ("no approval recorded for this plan and ticket set; a headless "
                   "run cannot record one — draft and stop")


def main(argv=None):
    """Command line: approve or check.

    Returns 1 when the check fails, 2 when approval is refused.
    """
    parser = argparse.ArgumentParser(description="DVC to-tickets publish gate")
    parser.add_argument("--workdir", default=".")
    parser.add_argument("--plan", default=None,
                        help="plan file (default: the one in .pipeline/plans/)")
    parser.add_argument("--tickets", required=True, help="comma-separated ticket ids")
    parser.add_argument("--interactive", action="store_true",
                        help="approve only: the explicit interactive-session signal")
    parser.add_argument("--by", default="", help="approve only: who approved")
    subcommands = parser.add_subparsers(dest="cmd", required=True)
    subcommands.add_parser("approve", help="record the quiz approval")
    subcommands.add_parser("check", help="fail unless this cut is approved")

    args = parser.parse_args(argv)
    if args.cmd == "check":
        can_publish, reason = check(args.workdir, args.plan, args.tickets)
        print(f"{'publish gate: OK' if can_publish else 'PUBLISH GATE FAILED'}: {reason}",
              flush=True)
        return 0 if can_publish else 1
    if not args.interactive:
        print("headless: no --interactive flag, so no approval is recorded. "
              "Draft under .pipeline/tickets/ and stop.", file=sys.stderr,
              flush=True)
        return 2
    if not args.by.strip():
        print("approve needs --by NAME: an approval without a name is unlogged.",
              file=sys.stderr, flush=True)
        return 2
    approval = approve(args.workdir, args.plan, args.tickets, args.by.strip())
    print(f"approval recorded: {len(approval['tickets'])} ticket(s) by "
          f"{approval['approved_by']} (plan digest {approval['plan_digest'][:12]})",
          flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
