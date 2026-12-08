# Plan — [milestone name]

Status: DRAFT

Purpose: atomic tasks one builder can run without asking anything else.

## Steps

Purpose: each step names its file, output, and pass check.
Full-spec+ only, when `plan` offers the ticket breakdown: `### T<n> <title>` then `blocked by: <T ids>|none` above that ticket's steps. After publish, the card id goes on the heading: `### T2 <title> — card: t_ab12`.
1. Path: / Content: / Expected output: / Pass check (observable):
2. ...

## Files touched

Purpose: full list, so review can check blast radius.
-

## Feature map

Purpose: the user-visible features this plan touches, one line each in the
user's words, and the check that proves each one. Every feature needs a check;
a feature with none fails Verify. Edited only by Plan, by re-stamp.
| Feature (user's words) | Proved by |
|---|---|
| - | - |

## Test strategy

Purpose: what fails first, what proves it passes (`test-first`: RED, then GREEN).
-

## Verify criteria

Purpose: the exact re-runnable checks `verify` will run.

## Rollback

Purpose: how to undo this plan if it goes wrong. The heading always stays: write
one line saying why it is fully reversible when that is true.
-

## Commit message draft

Purpose: `type: concise subject`, ready at plan time.
