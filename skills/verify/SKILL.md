---
name: verify
description: Use before done-claims, milestone completion, releases. Fresh evidence — terminal, user-attested, integrity, plus metric-band handling for nondeterministic work. Compact report, full table in plan, milestone retain. (Lineage: godmode/completion-gate, superpowers/verification-before-completion)
phase: Verify
---

# Verify — evidence or it didn't happen

## Prime directive
Nothing is done until fresh evidence, read in full, proves it.

## Steps (in order)
1. **Re-run, fresh — and check the stage record first.** `python scripts/dvc_stage.py check`
   must exit 0: a missing or red stage record is a pipeline defect, not a
   warning, and it makes the done-claim unverifiable. Then run the plan checks
   now; earlier output describes earlier code.
2. **Feature map check.** Every check names the user-visible feature it proves. **A feature with no check FAILS the done-claim** — report the gap, do not close it. Verify never writes, patches, or re-stamps the map: a missing or stale map STOPS the claim, and the work goes back to Plan for a re-stamp (plan step 9 reverts the body to DRAFT), then comes back here to prove. The map is authored in Plan only, which keeps the reviewer independent of what it reviews.
3. **Classify evidence honestly:**
   - *Terminal:* commands re-run this session.
   - *User-attested:* User-run checks; labeled, never simulated.
   - *Integrity:* data tasks — counts, checksums, sampled diffs, dry-run vs live. Zero-exit with wrong numbers FAILED.
   - *Metric:* model/eval tasks — compare against the plan's metric band. Nondeterministic runs: re-run with fixed seed where possible; report the observed values AND the band, honestly — "0.819 vs target 0.82" is a NEAR MISS to escalate, not a pass to fudge.
4. **Read all output.** Truncated → file → review. Skipped suites fail.
5. **Report compact, store complete.** "14 of 14 (10 terminal, 2 user, 1 integrity, 1 metric-in-band.) Features: 4 of 4 covered." Failures full. Table to plan file; one-liner rung has no plan file, so the chat summary IS the stored report.
6. **Milestone close:** mark complete; retain summary (shipped/decided/established) to Hindsight.
7. **MONEY-tier:** recommend one strong-model review pass over diffs+evidence before claiming done.
8. **Clean code (advice, never a gate):** put the output of `python scripts/dvc_cleancode.py --since <commit before the work>` in the report, and judge the names yourself against `plugins/disciplined-vibe-coding/references/clean-code.md`. "Not checked" and "0 findings" are not passes.
9. Plain language only. Releases gate here.

## Done when
- All checks green and classified; every feature in the map covered by a check — a feature with no check FAILS the done-claim; counted-format summary including the coverage count reported; failures shown in full; milestone retained iff applicable; strong-review recommendation issued on MONEY tier.

## Cognitive traps
- "Close enough is green" — a metric misses its band or it meets it; near-misses go to the user, not to fudge.
- "The command didn't error" — silent wrongness defines data work.
- "Memory accumulates by itself" — pages need retained summaries.

## Guardrails
- No done-claim without green summary mapped to the plan. A feature with no check fails the claim; a missing or stale map stops it back to Plan.
- No destructive done-claim without integrity evidence.
- Never tag/release with unverified work.
