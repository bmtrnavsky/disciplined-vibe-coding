# Code guide

DVC takes a job through Define → Plan → Build → Teardown (review) → Verify and
stops at the first check that fails.

## What each file does

| File | Job |
|---|---|
| `scripts/dvc_run.py` | The unattended run: one job in, one report out. No human input. |
| `scripts/dvc_gates.py` | The machine checks (gates G1–G7) and the list of things no machine can check. |
| `scripts/dvc_goldfish.py` | The blind review: builds the packet, asks the model, applies the stop rules. |
| `scripts/dvc_consent.py` | The user's approval per repo, needed before anything is sent: `grant`, `request`, `revoke`, `list`, the pending/used request store and card events (`~/.dvc/consent`). `request` writes only a pending file and exits NEEDS CONSENT (4). |
| `dvc_consent_cards.py` | The isolated Hermes Telegram adapter: approval cards through the gateway's own bot, allowlist-checked taps and `/consents`, batch and revoke buttons, disk-backed state; fails loudly to `adapter-status.json` when Hermes lacks the host internals. |
| `scripts/dvc_consent_desktop.py` | The localhost-only desktop prompt (127.0.0.1, random path, POST-only) using the same approval code; no bot and no token. |
| `desktop/plugin.js` | The opt-in Hermes Desktop notifier and settings page. It opens `/consents` and never approves, denies or revokes. |
| `dvc_desktop_routes.py`, `dashboard/` | The read-only backend route the notifier polls: waiting requests only. |
| `scripts/dvc_select.py` | Which files may be sent: what the build changed, `--since`/`--include` scoped by the grant, nested-repo skip, ignore rules, secret names and the secret tripwire. |
| `scripts/dvc_env.py` | The account's real home folder (even if `HOME` changed) and which agent program started the process. |
| `scripts/dvc_lock.py` | The one-run-per-folder OS lock and the lock that keeps audit lines whole. |
| `scripts/dvc_files.py` | Shared atomic JSON write and chunked SHA-256 helpers used by consent, report, and tickets. |
| `scripts/dvc_hermes.py` | Asks Hermes to make the review call when DVC is a Hermes plugin. The other end, `hermes dvc-review`, is in `__init__.py`. |
| `scripts/dvc_report.py` | Writes the run report and the run history (`~/.dvc/history`, with a copy in the workdir); holds the symlink-safe writer. |
| `scripts/dvc_stage.py` | Records stage results in interactive sessions and checks none were skipped. |
| `scripts/dvc_tickets.py` | Blocks ticket publishing unless a named person approved that exact plan. |
| `scripts/dvc_cleancode.py` | Advice on new or changed Python functions. Never a gate. The rules: `plugins/disciplined-vibe-coding/references/clean-code.md`. |
| `spec_lock.py` | Hashes the spec at Define and records declared changes to it. |
| `__init__.py` | Registers the skills with the plugin host, the reviewer model slot, the `dvc-review` command, and the guarded consent-card registration. |
| `scripts/selfcheck.sh` | Looks for required wording in files. It does not test behaviour. |
| `scripts/update.sh`, `hooks/readcheck.sh`, `hooks/dvc_hook_common.py`, `hooks/dvc_start.py`, `hooks/dvc_done.py` | Install update and optional hooks plus shared hook helpers (all switched off; see `HOOKS.md`). |
| `tests/dvc_behavioural.py` | The real test suite; it also runs `tests/test_*_051.py`. `tests/golden/` holds recorded output. |

## The order a run follows (`dvc_run.py`)

| Step | What happens | Stops with |
|---|---|---|
| Start | Refuse if the last run here FAILED (a crash or Ctrl-C counts) or history was tampered with (`--fresh` overrides); take the one-run-per-folder OS lock (`BUSY` if another run holds it). | exit 3 or 8 |
| Grill check | An unanswered grill round for this job, or answered rounds with no grilled spec, means a person is needed. | exit 4 |
| Setup check | The state folder is writable and, when Hermes is the route, `hermes` can start. | exit 7 |
| Define | Write the spec (or keep a grilled or filled-in one) and lock its hash. Without filled `Consequences` and `Alternatives considered` sections it stops here (`--allow-thin-spec` skips that check). | exit 1 or 7 |
| Rung ceiling | A spec bigger than micro-spec is out of scope. | exit 5 |
| **G1** spec locked | The spec records this job and still matches the lock. | exit 1 |
| **G2** rung declared | The spec names a rung on the ladder. | exit 1 |
| Plan, **G3** plan shaped | Write the plan; check it has the required shape. | exit 1 |
| Build, **G5** proof green | Run `--build`. No command: exit 2. Failure or timeout: exit 1. If no code file is in the review set, stop before any model call as NO CODE. | exit 1, 2 or 6 |
| Teardown, **G4** review pass | The goldfish reviews the spec, plan, build output and review set. Without the user's approval nothing is sent, and the run files a waiting request and parks (NEEDS CONSENT); withheld or left-out code ends PARTLY REVIEWED. | exit 1, 4 or 9 |
| **G6** done-claim mapped | G1–G5 are all recorded PASS. | exit 1 |
| **G7** spec stable | The spec is unchanged, or the change was declared outside Build. | exit 1 |
| End | Every exit after "Start" writes `.pipeline/run-report.md`. | exit 0 on success |

G5 runs before G4: the reviewer has to see what was built.

**Review stop rules.** Each pass asks two rounds, one model call each. The run
passes only when neither objects. A reply passes only if it is nothing but PASS
verdict lines; other text, a capital FAIL or "cannot judge" makes it a FAIL. In an unattended run nothing is reworked, so the first
FAIL ends it (`first-fail`), after both rounds were asked. An unusable packet or
provider also ends it (`review-error`). Two more rules apply only to a caller
that reworks the files between passes: one round fails twice in a row
(`same-round`, tested on the first round that failed in that pass), or failures
reach 3 (`total-cap`).

## Vocabulary

| Word | Meaning |
|---|---|
| goldfish | A model reviewer with no memory. It can object; it cannot approve or edit. |
| elephant | The builder, who has the context and answers objections. An unattended run has none: nothing is reworked. |
| round | One question for the goldfish: `consequence` or `alternatives`. |
| objection | A goldfish FAIL, with its reason. |
| packet | The fixed, hashed set of files the goldfish sees. |
| teardown | Review that tries to find what is wrong. |
| grill | An interview with a person that writes the spec. |
| spec (to-spec) | `.pipeline/to-spec.md`: what is to be built. |
| rung | Size of the job: one-liner, micro-spec, full-spec, project. G2 messages call this "Economy", as does the interactive stage log's Economy stage. |
| lock | The spec's hash taken at Define. |
| declaration | A recorded who and why for changing a locked spec. |
| drift | The spec changed after it was locked. |
| gate | A check that must pass before the run goes on. |
| advisory | Something worth noting that no machine can check; never blocks. |
| stage log | `.pipeline/stages.jsonl`: stage results in interactive sessions. |
| bypass | A logged, named override, such as overwriting a grilled spec. |
| wayfinder | `.pipeline/wayfinder.md`: one line per gate result. |

## Old and new names

Flags, saved JSON keys, printed text and project words do not change: `--why`
stays (read as `args.why`), and so does the saved key `"why"`.

**Variables**

- `rec` → `run_record` (run, report) · `stage_entry` (stage) · `approval` (tickets) · `call_record` (goldfish)
- `why` → `reason`, except `bypass_reason` in `dvc_stage.log` (it already has a `reason`)
- `ok` → `gate_passed` · `spec_is_stable` · `rung_is_supported` · `plan_is_shaped` · `log_is_clean` · `can_publish` · `teardown_passed`
- `job` → `job_description` · `ns` → `args` · `ap`, `sub`, `p` → `parser`, `subcommands`, `<name>_parser`
- `rnd`, `r` → `round_name` · `rc` → `build_result` (exit code, `"not-built"` or `"timeout"`)
- `pkt` → `packet` · `tin`, `tout` → `input_tokens`, `output_tokens` · `rid` → `response_id`
- `tokens`, `tok` → `stub_script`, `stub_verdict` (not token counts) · `ob` → `objection`
- `st` → `round_tally` or `file_stat` · `res` → `round_result` or `run_result`
- `seq` → `review_number` or `call_number`
- `decls`, `pre_decls` → `declarations`, `declarations_before_build`
- `build_window`, `build_decls` → `declared_during_build` (one thing that had two names)
- `define_spec` → `spec_at_define`
- `grilled`, `overwrite_grilled` → `spec_is_grilled`, `should_overwrite_grilled`
- `record`, `resolve` → `should_record`, `should_resolve_dns`
- `bad` → `log_error` (stage) or `builder_declarations` (gates)
- `last_td`, `limit` → `last_teardown`, `stage_limit` · `i`, `x` → `position`, `later_entry`
- `out`, `err` → `stdout_text`, `stderr_text` · `code` → `exit_code`
- `raw` → `response_bytes`, `history_text` or `ticket_list`
- `aid`, `gid`, `h` → `advisory_id`, `gate_id`, `full_hash` · `lp`, `cur` → `lock_path`, `current_path`
- `el`, `t0` → `elapsed_seconds`, `start_time`
- `v`, `vs`, `g`, `e`, `d`, `p`, `f`, `ln` → `verdict`, `round_failures`, `gate`, `entry`, `declaration`, `plan` or `path`, `file_entry`, `line`

**Functions**

- `_run` → `_run_pipeline` · `stage` → `print_stage_heading`
- `_section1`–`_section6` → `_section_built`, `_section_objections`, `_section_responses`, `_section_rounds`, `_section_gates`, `_section_spec_drift`
- `_section8_history` → `_section_history`
- `_ix`, `_loops` → `_stage_position`, `_split_into_loops`
- `_read`, `_append`, `_path` → `_read_stage_log`, `_append_entry`, `_stage_log_path`
- `_load` → `_load_approvals` · `_body_text` → `_is_plan_content` · `norm` → `collapse_spaces`
- `_decl_key`, `_lock_decl_keys` → `_declaration_key`, `_declaration_keys`
- `_stub_tokens` → `_stub_script`
- `_short` → `_short_hash` (goldfish now imports the report's)
- `_sha` (goldfish, takes bytes) → `_sha256_hex`
- `_sha` (tickets), `_sha_file` (report), both take a path → `_file_sha256`

**Kept:** `exc`, `fd`, `fh`, `test_mode`, `ctx` in `register` (the plugin
host's interface), and single letters inside one-line comprehensions.
