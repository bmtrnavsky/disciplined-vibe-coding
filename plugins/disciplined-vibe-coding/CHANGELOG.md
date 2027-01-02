# Changelog

## 0.5.2 - 2027-01-01

**A hand-run build can no longer record Define PASS without locking its spec.**

Fixed:

- `scripts/dvc_stage.py log` refuses a `Define PASS` unless `.pipeline/spec.lock`
  exists in the workdir and hashes `.pipeline/to-spec.md`; the refusal names
  both files and `python spec_lock.py --workdir . lock`. A logged `BYPASS`
  still records, and the check fails closed on an unreadable lock or module.
- `scripts/dvc_stage.py check` fails a loop that recorded `Define PASS` with no
  lock, or with a lock that no longer hashes the to-spec on disk at check time;
  a `Define BYPASS` needs no lock.
- `SKILL.md` now tells builders running the stages outside `dvc_run.py` to run
  `spec_lock.py --workdir <workdir> lock` before recording Define PASS, and
  `declare --by NAME --why REASON` after any later change to the to-spec.

## 0.5.1 - 2026-12-31

**You can always tell when DVC is waiting for you, and unattended jobs stop
losing work to small hiccups.**

What may need a change from you:

- **Restart the Hermes gateway after installing or updating.** Otherwise the old
  code keeps running and phone approval cards do not send.
- **Specs need two filled sections, `Consequences` and `Alternatives
  considered`.** Without them the unattended runner stops before Build as
  `SETUP NEEDED` (exit 7, not FAILED) and prints a short template to fill in.
  `--allow-thin-spec` keeps the old behavior.

Approvals:

- A run that stops for approval now files the waiting request itself (never a
  grant), so the phone card, the desktop notice and `/consents` all see it. A
  matching request is reused, so there are no duplicates.
- `/consents` shows each waiting repo's full terms and asks **Approve / Deny /
  Not now**. No typed argument can approve. Hermes refuses slash commands from
  its desktop and phone apps in a chat that started in Telegram: approve in
  Telegram, or start a new Hermes chat.
- The waiting message names the repo and the reviewer model, always gives the
  terminal command, and mentions Telegram only when a card was really sent.
- Added an opt-in Hermes Desktop notifier (`desktop/plugin.js`, off until you
  turn it on) with a settings page that explains how to approve. Its backend
  route only reads waiting requests; no route can approve, deny or revoke.
  Windows notifications have no buttons; click one to open `/consents`. This
  part is covered by automated tests with a stand-in for Hermes Desktop; the
  Windows notification has not been confirmed by hand yet.

Fixed:

- `dvc_consent.py request` crashed when DVC ran from a Hermes profile without
  `--hermes-profile`.
- **Approve all** on the local desktop page approved requests that arrived after
  the page was opened. It now covers only what the page showed.
- The local desktop page looks up the request ID it receives among the waiting
  requests, so text from a browser never becomes part of a file path. This
  clears every open GitHub code scanning alert.
- A new file held back for lack of an approved `--allow` pattern could be sent by
  the next job. It now stays held back until a pattern covers it or a later
  build changes it.
- A reviewer outage, or a resume after `--since`, could drop files that still
  needed review, so a later job passed without them. They now stay in line.
- The reviewer setting is read again before each review round. If it no longer
  matches the approval, nothing more is sent.
- A brief failure to read Hermes settings no longer discards a waiting request,
  and failing to file one no longer fails the run.
- A phone card no longer says an approval did not save when it did.
- Building or tapping a phone card no longer freezes the gateway while Hermes
  settings are read.
- The unattended runner writes its own stage log as each gate gives its result,
  so the optional done hook no longer refuses a job that passed.

Also: shared helpers for the two Python hooks (`hooks/dvc_hook_common.py`) and
for file writes (`scripts/dvc_files.py`), descriptions on every longer function,
and a test check that the suite leaves the real `~/.dvc` unchanged.

Known limits: an approval gate stops accidents and ordinary agent calls, not a
program running as you on your own computer. See `SECURITY.md` and
`docs/HARDENING.md`.

## 0.5.0 - 2026-12-30

**You can approve a waiting repo from your phone or a local desktop page.** The
terminal `grant` command and every existing guard stay as they were.

- Added `scripts/dvc_consent.py request`: it writes only a waiting request in
  `~/.dvc/consent/pending/`, never a grant, and exits `NEEDS CONSENT` (4); exit
  0 means a valid approval already covers that repo and destination. It takes
  no `--until`.
- Added phone cards through Hermes's own Telegram bot (`dvc_consent_cards.py`,
  registered by a guarded lazy call in `__init__.py`): one card covers the
  waiting repos with **Approve all**, **Review each** and **Deny**; batching
  waits for a quiet window; only a sender the gateway's allowlist admits, in
  the home chat, can tap; restart-safe button state lives on disk and still
  pending batches are re-posted once after a gateway restart. Approved cards
  carry **Revoke `<repo>`** buttons, and `/consents` lists or revokes by id. No
  bot token is stored in this pack or read from `TELEGRAM_BOT_TOKEN`.
- Added `scripts/dvc_consent_desktop.py`: a 127.0.0.1-only localhost prompt
  with one random one-time path, Host/Origin checks, POST-only decisions, and
  the same approval code and checks; no bot, no token.
- Added `docs/HERMES-APPROVAL-CARD-API.md`: an upstream request for a
  first-class approval-card API, marked **not filed**. The adapter is an
  isolated temporary bridge; when Hermes lacks the internals it logs an ERROR,
  writes `~/.dvc/consent/adapter-status.json`, and `request` says phone approval
  is not available while terminal `grant` still works.
- Added card events in `~/.dvc/consent/events.log`; the model-send `log` keeps
  its existing shape. Tests now include adversarial agent/no-TTY paths and
  Hypothesis property tests (Hypothesis is test-only, in
  `tests/requirements-test.txt`).

**The unattended review now asks first, and works across installs, profiles and
parallel agents.** It sends nothing until you approve the repo once, at a
terminal, and it sends less than before.

What may need a change from you:

- **First run on each repo** ends `NEEDS CONSENT` (exit 4). Run the `grant`
  command it prints, then `--review-only`. The run is not recorded as FAILED.
- **Only what `--build` creates or changes is reviewed by default.** Before,
  every file in the work folder was. Add `--since REF` to review tracked files
  that differ from REF (committed or not), and `--include GLOB` for new files git
  does not track — only where a pattern you approved with `--allow` matches.
- **No code to review** ends `NO CODE` (exit 6), not a pass and not FAILED; it
  prints the exact rerun command. Withheld or unapproved files are named in the
  local report, and the run ends `PARTLY REVIEWED` (exit 9) when any code was
  withheld or left out.
- **Hermes keys** must be in the profile's `.env` or saved by `hermes auth`.
  Your shell's environment variables, proxy settings included, no longer reach
  the reviewer.
- **Main model.** With `auxiliary.dvc_reviewer` unset, the profile's main model
  is part of the approval. Changing only `fallback_providers` does not ask
  again.

- Added: `scripts/dvc_consent.py` (`grant`, `revoke`, `list`). One approval per
  repo and destination owner, covering all its git worktrees; another program's
  approval is never replaced. Approvals, history and parked work use the real
  home folder even if a program changes `HOME`.
- Added: `dvc_run.py --review-only`, which reviews a parked run without
  rebuilding it, plus `--since`, `--include`, `--hermes-profile PATH`, and
  `--fresh` over a rejected file.
- Added: a log of every send, with file hashes and the program that started the
  run, in `~/.dvc/consent/log`; approvals and parked state are written
  atomically.
- Agents cannot approve: `grant` refuses when an agent program's environment
  marker is detected. This stops accidents, not a determined agent.
- Concurrency: one run per folder, using an OS lock that disappears if the
  process dies; the second run exits `BUSY` (exit 8) and says to use its own
  worktree. Separate worktrees run in parallel, and nested git repositories such
  as `.claude/worktrees/*` are skipped whole so workers never see each other's
  files.
- Setup: a restricted sandbox that cannot write DVC's state folder or start
  `hermes` stops before Build as `SETUP NEEDED` (exit 7), not FAILED. A plain
  clone uses a named profile's reviewer with `--hermes-profile PATH`; the direct
  route is never chosen silently, and no route stops before Build with the exact
  command that works.
- Times are shown in the computer's local time, not US Central.
- Security: ignored files, nested-repo files, files with secret-like names and
  files whose text looks like a secret are no longer sent, whatever flags are
  used. The secret check has fewer false alarms on ordinary code and is still a
  tripwire, not a guarantee.
- Security: `hermes` is started with a short list of environment variables
  instead of all of them.

**Separate change (hooks, not registered by the plugin).** Two optional stdlib
hooks in `hooks/`, switched off until a profile's `hooks:` config names them
(see `HOOKS.md`): `dvc_start.py` (`pre_llm_call`) nudges a coding job to load
DVC's main skill; `dvc_done.py` (`pre_tool_call` on `kanban_complete`) refuses a
done-claim when code changed and fresh stage logs are missing, and after three
refusals tells the agent to block the card. The plugin registers neither.

## 0.4.0 - 2026-12-23

**If you use 0.3.0 to 0.3.5, update.** Those versions can leak the reviewer API
key: when the review service answered with a 301, 302 or 303 redirect, the key
was sent on to whatever address the redirect named. If you ran unattended reviews with
`DVC_GOLDFISH_BASE_URL` set to a custom address, replace that key as well.
Interactive use without the unattended runner never sends a key. 0.2.0 has no
reviewer call.

Why 0.4.0 and not 0.3.6: some setups that worked before will now fail, on
purpose. Before 1.0, that calls for a new middle number. It is not 1.0, which
has its own bar (three named builds with no bypass).

What may need a change from you:

- **Hermes users:** unattended reviews now go through Hermes, which picks the
  model and makes the call. DVC needs no key any more. Until you choose a
  reviewer, that is the profile's own model. `DVC_GOLDFISH_MODEL` on its own is
  refused there. A key or address you set in `DVC_GOLDFISH_*` still wins.
- **A local or private reviewer address:** `DVC_GOLDFISH_BASE_URL` must be
  `https://` and must not be this computer or a private network. A local model
  server or an internal gateway no longer works for unattended reviews.
- **A network that requires a proxy:** unattended reviews no longer work there.
- **A company certificate:** it must be in the system's own list.
  `SSL_CERT_FILE` is ignored.
- **Unattended runs fail sooner:** the first review FAIL is final, and a reply
  with any text outside its verdict lines is a FAIL.
- **Edited or damaged run history:** the next run is refused until you use
  `--fresh`.
- **Links in the work folder:** a run fails when its report, build log, review
  packet or history copy is a symlink or hardlink, or lands outside the folder.
- **After Ctrl-C:** start the next run with `--fresh`.
- **Scripts that call `spec_lock.py lock` or `dvc_goldfish.py packet`:** a
  missing spec now exits 2, not 1.

Covered by `tests/dvc_behavioural.py` (198/198); `scripts/selfcheck.sh` passes
56/56 but is lint only and proves nothing on its own.

- Added: a reviewer model slot in Hermes, `auxiliary.dvc_reviewer`. Any model
  the profile can use can review, and the key stays in Hermes. The call record
  names the model that answered.
- Added: clean-code rules in `references/clean-code.md`, used when building
  and when reviewing.
- Added: `scripts/dvc_cleancode.py`, advice on new or changed Python functions
  (length, very short names, missing descriptions, private tags). The run
  report shows it when a build changed code. It never changes a gate result or
  an exit code, and names other languages as "not checked".
- Security: the reviewer call ignores proxy settings and SSL_CERT_FILE /
  SSL_CERT_DIR. Someone who controlled both could route the call through
  their own proxy and read the API key. DVC now connects directly, trusts
  only the operating system's certificates and requires TLS 1.2 or later. It
  also ignores SSLKEYLOGFILE.
  **This breaks reviews on a network that requires a proxy:** the run fails,
  and the error says DVC connects directly. If a company inspects HTTPS
  traffic, its certificate must be in the system's own list. On Linux, add it
  with the system's tool (such as `update-ca-certificates`). On macOS DVC reads
  `/etc/ssl/cert.pem`, not the Keychain. A Python that ships its own list is
  used only when the system has none.
  Not covered: `DVC_GOLDFISH_BASE_URL` names where the key is sent, so whoever
  can set it receives the key. Set it only where you trust the environment.
- Fixed: a review FAIL is final in an unattended run. Nothing was reworked
  between passes, so the runner asked the same question about the same files
  and a later PASS won. It now ends as FAILED (`first-fail`, exit 1) after
  both rounds were asked. The retry loop and its two stop rules stay for
  callers that rework the files.
- Fixed: any FAIL or "cannot judge" line now beats a PASS. The last verdict
  line used to win, and a FAIL in bold or any other format was ignored. A
  reply passes only if it is nothing but PASS verdict lines, which is what
  the packet template already asks for. A PASS with extra text, or with a
  capital FAIL in its reason, now fails too.
- Fixed: a run stopped by Ctrl-C, a garbled character in a reply or a closed
  output pipe is now recorded as FAILED. It left no record before, so the
  next run was not refused and could ask the reviewer again. After Ctrl-C,
  start the next run with `--fresh`.
- Fixed: the report no longer says the review never ran when it started but
  did not finish. It lists the answers that came back.
- Fixed: the reviewer packet is checked before it is sent. A packet changed on
  disk used to be sent first and refused after.
- Fixed: an empty reviewer reply fails its round and says so, instead of
  crashing the run.
- Changed: `spec_lock.py lock` and `dvc_goldfish.py packet` print `BLOCKED:`
  and exit 2 when the spec is missing. They used to print a Python error and
  exit 1.
- Changed: spec drift messages no longer repeat themselves or call a declared
  change undeclared.
- Security: `DVC_GOLDFISH_BASE_URL` is checked before the key is used. Anything
  but `https://`, and any host that is or resolves to a loopback or private
  address, is refused. `--test-mode` allows local addresses for testing.
- Security: a run history that was edited or cannot be read refuses the next
  run, instead of being treated as empty.
- Security: the run report, build log, packets and history copy are not written
  through links or outside the work folder. Spec and plan paths given to
  `spec_lock.py`, `dvc_stage.py` and `dvc_tickets.py` must stay inside it.
- Security: the goldfish reviewer call no longer follows redirects. On a 301,
  302 or 303, the `Authorization: Bearer` API key was sent on to whatever
  address the redirect named. Every redirect now fails the review. If you
  point `DVC_GOLDFISH_BASE_URL` at an endpoint that redirects, set it to the
  final address. If it may have redirected before, rotate the key.
- Changed: a failed provider call now reports the HTTP status or error type
  only, so the message cannot quote the key or a server-supplied address.

## 0.3.5 - 2026-12-07

Every job now lists its features before building starts, and every check names
the feature it proves. A feature with no check fails the done-claim instead of
shipping on trust. Covered by `tests/dvc_behavioural.py` (97/97);
`scripts/selfcheck.sh` passes 56/56 but is lint only and proves nothing on its
own.

- Added: feature map in Plan. The plan seeds a user-words feature list sized to
  the rung: a feature phrase inside the one-liner chat line, one bookkeeping
  bullet at micro-spec (it does not count toward the 3-bullet cap), and a
  `Feature map` section from full-spec up, each feature paired with the check
  that proves it. `templates/writing-plan.md` carries the section.
- Added: feature map check in Verify. Every check names the user-visible
  feature it proves, and a feature with no check FAILS the done-claim: the gap
  is reported, never closed. The report gains a coverage count.
- Fixed: a missing or stale map stops the claim instead of passing quietly. The
  work goes back to Plan for a re-stamp (plan step 9 reverts the body to
  DRAFT), then returns to Verify to prove. Verify never writes or patches the
  map, so the reviewer stays independent of what it reviews.
- Changed: the map is edited only in Plan, by re-stamp. Adding, dropping, or
  rewording a feature is a scope decision, so it follows the same road the
  execute ruling ledger sends structural changes down.
- Changed: ladder carve-out at micro-spec, where the feature bullet is
  bookkeeping and sits outside the 3-bullet plan cap.
- Changed: `README.md` sells the change. A new "Proof you can read" section
  explains it in plain words, and the install section gives both paths as
  copy-paste commands.

## 0.3.4 - 2026-11-19

The reviewer is independent per round. It used to ask every teardown round in
one model call, so a single completion carried all the verdicts — one round
could pass because the reply was already in the pass column. Each round now
gets its own zero-context call, and every round must pass on its own. Covered
by `tests/dvc_behavioural.py` (96/96); `scripts/selfcheck.sh` passes 56/56 but
is lint only and proves nothing on its own.

- Fixed: goldfish independence. `do_review_run` builds one brief per round,
  calls the provider once per round, and writes one call record per round
  (a `round` field and a one-entry `rounds` list; every round of an iteration
  shares one `packet_hash`). A round's system prompt names that round only, so
  no reviewer is ever asked to run a peer's round. The stub now takes one
  token per round, in round order, so a script like `F,P` means consequence
  fails and alternatives passes (a semicolon starts the next iteration's
  script: `F,F;P,P` fails once, then passes).
- Fixed: the same-session fallback is gone. Goldfish must be a separate,
  zero-context worker; reading the spec again in the same session is stated as
  what it is — the bias the round exists to remove. A prose-contract test holds
  the overlay to both rules.
- Changed: the overlay's Teardown section and `READERS.md` state one reviewer
  call per round, all-must-pass, and that rounds never see each other's
  verdicts.
- Unchanged: two rounds at micro-spec (`ROUNDS`), the stop rules, the packet
  and its hash lock, and gate G4. Five rounds stay doctrine for full-spec and
  above; the runner still stops above micro-spec. False-failure handling is
  unchanged: a provider or parse failure still fails closed.

## 0.3.3 - 2026-11-11

The gates now tell the truth about what they prove, and every request gets a
verdict before it is interviewed. Shipped in a09b940 (gates, runner, skill
text) and eb2858d (triage). Covered by `tests/dvc_behavioural.py` (88/88);
`scripts/selfcheck.sh` passes 56/56 but is lint only and proves nothing on its
own.

Two changes bite on a workdir that already exists. An old grilled spec with no
`grilled-by: grill-with-docs` line is no longer recognised, so Define
overwrites it — the old detector (a round file newer than the runner's stamp)
missed every interactive grill, so that spec was never protected. And an old
grill round file with no `status:` line now reads as open, so the run stops at
Define with NEEDS INPUT (exit 4) until the round is answered or removed.

- Added: `triage` — one verdict per ask, written down, before any interview.
  `proceed` writes the brief; `already built` names where the behavior lives
  and is never filed as a rejection; `out of scope` appends the request to
  `.out-of-scope/<concept>.md`; `needs info` writes the question file. A
  deferral is not a verdict and leaves no file behind. It fires at micro-spec
  and above on a request for work with no verdict yet, and refuses on the
  one-liner rung, on asks that are questions or reviews, on work already
  approved and in flight, and on asks it already triaged this session.
- Changed: `intake` step 1 hands to `triage` at micro-spec and above, before
  the interview; the verdict comes back, then the interview runs.

- Fixed: grill trace (N3) — the mtime guess is deleted. The spec carries
  `grilled-by: grill-with-docs`; each round carries `status: open` or
  `status: answered`, and a round with no status line fails closed as open. An
  open round, or answered rounds with no grilled spec on disk, stops at Define
  with NEEDS INPUT (exit 4): no spec written, no plan, nothing built, and
  `--overwrite-grilled-spec` does not override it. Exit codes 0–5 are now
  documented in `dvc_run.py`.
- Fixed: grill skill honesty (N4) — `grill-with-docs` no longer claims
  `dvc_run` runs the interview. Headless stays a do-not-fire condition (a
  Kanban worker parks and blocks); the runner's honest half is honouring a
  parked grill, which N3 implements. A contract test holds the skill text to
  the code.
- Fixed: runner ceiling (N8) — the runner declares one-liner and micro-spec as
  its scope. A spec above it stops with OUT OF SCOPE (exit 5) before any gate,
  plan or build, and the spec is kept as written. This is a run result, not a
  gate; the gate list stays G1–G7.
- Fixed: G1 job line (N1) — G1 parses the first `Job:` line and compares it
  whitespace-normalised instead of matching a substring, and a missing line
  says so instead of "swapped or hollow". `--job` is written to the template as
  one line, so a multi-line job cannot inject `rung:` or `Result:` lines.
- Fixed: stage log loops (N2) — `dvc_stage.py check` reads the log as
  Define-to-Verify loops. A FAIL clears on a later PASS for the same gate (a
  fix) or a BYPASS (a waiver); a step back is legal only directly after a FAIL;
  every Build needs a Teardown PASS or BYPASS since the latest
  Define/Economy/Plan record, so a re-plan voids the old pass.
- Fixed: publish gate (N5) — `dvc_tickets.py check` reads the stage log as well
  as the approval: the latest Teardown PASS or BYPASS must carry the digest of
  the plan being published, and Teardown takes `--plan` to record it. An
  approval alone, a Teardown FAIL, a re-plan, or a plan body edit since
  teardown all refuse. This proves teardown was recorded on this plan, not that
  the review was good.
- Fixed: plan lifecycle (N6) — approval and teardown bind a plan digest that
  leaves out exactly two bookkeeping items: the `Status:` line (`DRAFT` or
  `APPROVED`), and `— card: <id>` on a ticket heading. Stamping APPROVED and
  writing card ids after approval no longer break the binding, so a ticketed
  plan reaches Build APPROVED with the gate green; any other body edit still
  fails. New records are `dvc-tickets-v2`; v1 records carry no digest and keep
  checking against the raw plan sha256.
- Fixed: grill rounds are per job (N14) — the runner parks only on rounds named
  for its own `--job` slug (`lowercase`, non-alphanumerics to `-`, 30 chars).
  A round filed under another job is noted and ignored, so a leftover file can
  no longer park every run in the workdir. The grill skill states the slug rule
  so an interactive session files its round where the runner looks.
- Fixed: round status lines (N16) — a round counts as answered only when it
  carries exactly one `status:` line and that line says `answered`. A second
  status line fails closed as open and the stop names how many it saw, instead
  of trusting the first one.
- Fixed: stage-loop FAIL clearing (N15) — a FAIL clears only on a later PASS or
  BYPASS for the same gate at the same stage. A PASS logged under another stage
  (Define clearing a Plan FAIL) no longer counts, and the check names the stage
  it wants. A fix logged under a different stage is now refused; that is the
  intent.
- Fixed: G3 plan shape (N7) — G3 matches section headings whole and reads their
  bodies, so "Planning microservices", "Stepsister", empty sections and
  template slots all fail, and the reason names the missing or empty section. A
  well-shaped sibling still masks a junk plan file: G3 returns on the first
  good file in `.pipeline/plans/` and that aggregation is unchanged, because
  older workdirs hold ticket files the stricter reading would fail.
- Fixed: grill skill handoff (N4) — step 8 now says where
  `grilled-by: grill-with-docs` goes (its own line under the title) and that the
  answered round's single status line must become `status: answered`, the flip
  that lets the next run past Define.

## 0.3.2 - 2026-11-10

Define gets an interview with teeth. Covered by `tests/dvc_behavioural.py`
(45/45); `scripts/selfcheck.sh` passes 56/56 but is lint only and proves
nothing on its own.

- Added (cfcbc13): `grill-with-docs` — a bounded interview that settles the
  vocabulary before a spec is written. It fires on three conditions (full-spec
  or above, an interactive session, unsettled vocabulary) without asking, and
  refuses on four (below full-spec, headless or Kanban, vocabulary settled,
  plan already approved). Each round lands under `.pipeline/grill/`; the cap
  is 3 questions a round, 3 rounds a session, 9 total.
- Changed (cfcbc13): at full-spec and above `intake` hands its questions to
  `grill-with-docs` — it is the interview's teeth at that rung — and the
  pipeline SKILL lists it as a Define skill and defers the Define budget to it.
- Fixed (cfcbc13): D6 — Define no longer overwrites a grilled spec. It loads
  and locks the grill's output instead, and `--overwrite-grilled-spec` is the
  only override, recording a BYPASS in `.pipeline/stages.jsonl`.

## 0.3.1 - 2026-11-10

Ticket-splitting lands as an opt-in skill, plus two Opus review rounds that
make the gates tell the truth. Covered by `tests/dvc_behavioural.py` (35/35);
`scripts/selfcheck.sh` passes 56/56 but is lint only and proves nothing on
its own.

- Added (b4455ba): `to-tickets` — an optional step after `plan` that cuts a
  full-spec plan into one build card per ticket with explicit `blocked by:`
  edges. Opt-in, full-spec and above only; plans that skip it are unchanged.
- Changed (e77ee1b, 88b773d): `plan` auto-fires `to-tickets` when it produces
  a full-spec plan, and publishing the ticket set is gated — the quiz is
  mandatory because publish dispatches workers, and
  `scripts/dvc_tickets.py check --tickets <ids>` is the gate that confirms
  approval was recorded. Headless runs draft under `.pipeline/tickets/` and
  stop.
- Fixed (e77ee1b): G3 grades real plan shape, so a junk ticket file FAILS and
  a real ticketed plan PASSES, instead of a word match. (Corrected in the
  Unreleased round: G3 now also matches headings whole and reads section
  bodies, so a heading prefix like "Planning microservices" no longer passes.
  It still accepts a plan when any file in `.pipeline/plans/` is well shaped,
  so a junk sibling beside a good plan stays masked.) Self-check gates stop
  claiming more than they check; the shipped `to-tickets` contradictions are
  resolved.
- Fixed (88b773d): pre-build gate — `scripts/dvc_stage.py` records a Teardown
  PASS and refuses Build ahead of it; `bypass` requires `--by` and `--why`, so
  the tool cannot write an unlogged bypass; publish requires a recorded
  approval. Six minors from the same round.

## 0.3.0 - 2026-11-02

Fixes A–G (runner hardening series, all covered by
`tests/dvc_behavioural.py`, 26/26):

- Fix A (b6668c8): SDDA-shaped real reviewer — hash-locked packet plus
  one-shot model call; the regex word-match judge is deleted.
- Fix B (75c31a0): no build is NOT BUILT (exit 2); builds run with stdin
  closed and a timeout tree-kill; undeclared spec drift fails at G7.
- Fix C (adf1718): run history — `.pipeline/runs.json` records every
  run; re-running over a FAILED latest run refuses (exit 3) unless
  `--fresh`; reports cite all runs; crashes write FAILED.
- Fix D (64841c0): real behavioural tests replacing the grep selfcheck
  (see the existing suite entry below); disabling the same-round rule
  and neutering the goldfish both make the suite FAIL.
- Fix E (2a6694c): a build cannot declare its own spec drift —
  Build-window self-declaration fails at G7 (lock-key delta
  before/after Build; only that delta fails, outside-Build declares
  still pass); the reviewer packet carries the Define spec.
- Fix F (e1146dd): workdir contents are not trusted — packet assembly
  rejects links escaping the workdir (symlink/hardlink/resolved path,
  O_NOFOLLOW open); run history lives outside the workdir, hash-chained,
  with a workdir mirror.
- Fix G (74b6ca9): runner hygiene — builds run with a minimal allowlist
  env (reviewer key unreachable); the reviewer stub needs the explicit
  `--test-mode` flag and every stubbed verdict is marked STUB on screen,
  in goldfish.json, the call record and the report; job/build text is
  collapsed to one line so a forged `Result: SUCCEEDED` cannot lead the
  report.

Added: behavioural test suite (DVC fix D) — `tests/dvc_behavioural.py`
runs the real runner (`python tests/dvc_behavioural.py`, stdlib unittest,
no new dependency) and asserts on real output: same-round stop at 2 with no
third attempt, total cap, count surviving spec amendment, re-run refusal
over a FAIL, NOT BUILT, prompt-build failing fast, undeclared drift FAIL,
named failing gate, vague artifact objected to and genuine artifact passing
(replayed recorded fix-A model calls through the real `parse_verdicts`).
Mutation-proved: disabling the same-round rule and neutering the goldfish
both make the suite FAIL. `scripts/selfcheck.sh` is now marked lint-only;
a green selfcheck without a green behavioural run proves nothing.

Added: goldfish loop in the autonomous run (card series DVC 2/4) —
`scripts/dvc_goldfish.py` runs the two micro-spec teardown rounds with a
blind reviewer (spec+plan bytes only; no approve verdict; silence = pass).
Objections return as new work; a pass resets the round. Same-round stop:
two straight failures, no third attempt. Total cap: 3 (rounds + 1) --
a converging run fails each round at most once on first sight, so the
3rd failure means cleared ground broke again. Failure counts live in
`.pipeline/goldfish.json` keyed (run_id -> round); the spec hash is
recorded per verdict, never a key, so mid-run amendments cannot reset the
count. Stub `DVC_GOLDFISH_STUB` honored only under `DVC_TEST_MODE=1`.
Covered by `selfcheck.sh`.

Changed: spec record made advisory (card series DVC 1/4) — the 8ba8aaa
`pre_tool_call` blocking hook is removed; `dvc_run.py` hashes the spec
at Define and prints a drift line at Verify. Kept: sha256/record logic
(`sha256_file`, `lock`/`check`/`declare`). Dropped: `on_pre_tool_call`,
`GATED_TOOLS`, `_workdir_from_args`, fail-closed blocking, hook
registration in `__init__.py`. Documented in `HOOKS.md` §2 and the
pipeline `SKILL.md` (§5c); covered by `selfcheck.sh`.

Fixed: gates enforced (a red gate blocks the next stage; user bypasses
logged in Wayfinder with who/what/why); teardown second failure stops
the pipeline (tried/learned/unexplained/options, wait for his call);
rung step-up rule (declare, confirm, backfill; never step down);
goldfish review hardened (spec plus linked sources only, sources stated
per round); 1.0 bar measurable (counted builds named in the changelog);
secret scan before every commit.

## 0.2.0 — 2026-10-27

Minor: teardown runs pre-build between Plan and Build (never post-build);
commit ceremony is rung-scaled (changelog at full-spec+, tags for
project-rung releases only); Wayfinder records a pass/fail gate result per
stage exit and Verify artifacts have named homes; pipeline skill registered
in `__init__.py`; every stage skill reads the economy-ladder rung;
`readcheck.sh` dependency-free (no jq) with valid JSON on all paths;
`update.sh` compares baseline-shipped vs new-shipped for conflicts and records
a shipped baseline so repeat updates compare shipped-then vs shipped-now (plus
optionally prunes files removed upstream); update contract: shipped files
read-only, user edits live in the `user/` overlay the updater never touches
(`UPDATE.md`, `scripts/update.sh`, `user/` with a template overlay example);
hook/attribution text corrected (four Hermes hook systems; MIT plus one
Apache-2.0 upstream).

## 0.1.0 — 2026-10-25

First versioned plugin. Folds five practices into the pipeline: brainstorming
intake, grill-with-docs plus to-spec Define artifact, writing-plans Plan
format, Wayfinder session tracking, economy ladder scoping gate.

Adopted resolutions: rung thresholds from reversibility plus file count plus
blast radius; to-spec lives in the workdir during builds; Wayfinder is a tiny
workdir file; 1.0 needs three real builds with zero bypasses.
