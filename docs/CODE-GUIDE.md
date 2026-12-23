# Code guide

DVC takes a job through Define → Plan → Build → Teardown (review) → Verify and
stops at the first check that fails.

## What each file does

| File | Job |
|---|---|
| `scripts/dvc_run.py` | The unattended run: one job in, one report out. No human input. |
| `scripts/dvc_gates.py` | The machine checks (gates G1–G7) and the list of things no machine can check. |
| `scripts/dvc_goldfish.py` | The blind review: builds the packet, asks the model, applies the stop rules. |
| `scripts/dvc_report.py` | Writes the run report and the run history; holds the symlink-safe writer. |
| `scripts/dvc_stage.py` | Records stage results in interactive sessions and checks none were skipped. |
| `scripts/dvc_tickets.py` | Blocks ticket publishing unless a named person approved that exact plan. |
| `spec_lock.py` | Hashes the spec at Define and records declared changes to it. |
| `__init__.py` | Registers the skills with the plugin host. |
| `scripts/selfcheck.sh` | Looks for required wording in files. It does not test behaviour. |
| `scripts/update.sh`, `hooks/readcheck.sh` | Install update and read-check helpers. |
| `tests/dvc_behavioural.py` | The real test suite. `tests/golden/` holds recorded output. |

## The order a run follows (`dvc_run.py`)

| Step | What happens | Stops with |
|---|---|---|
| Start | Refuse if the last run here FAILED or history was tampered with (`--fresh` overrides). | exit 3 |
| Grill check | An unanswered grill round for this job means a person is needed. | exit 4 |
| Define | Write the spec (or keep a grilled one) and lock its hash. | exit 1 |
| Rung ceiling | A spec bigger than micro-spec is out of scope. | exit 5 |
| **G1** spec locked | The spec records this job and still matches the lock. | exit 1 |
| **G2** rung declared | The spec names a rung on the ladder. | exit 1 |
| Plan, **G3** plan shaped | Write the plan; check it has the required shape. | exit 1 |
| Build, **G5** proof green | Run `--build`. No command: exit 2. Failure or timeout: exit 1. | exit 1 or 2 |
| Teardown, **G4** review pass | The goldfish reviews the spec, plan and build output. | exit 1 |
| **G6** done-claim mapped | G1–G5 are all recorded PASS. | exit 1 |
| **G7** spec stable | The spec is unchanged, or the change was declared outside Build. | exit 1 |
| End | Every exit after "Start" writes `.pipeline/run-report.md`. | exit 0 on success |

G5 runs before G4: the reviewer has to see what was built.

**Review stop rules.** Each pass asks two rounds, one model call each. The loop
passes when neither objects. It fails when one round objects twice in a row
(`same-round`), when failures reach 3 (`total-cap`), or when the packet or
provider is unusable (`review-error`). It never passes by default.

## Vocabulary

| Word | Meaning |
|---|---|
| goldfish | A model reviewer with no memory. It can object; it cannot approve or edit. |
| elephant | The builder, who has the context and answers objections by reworking. |
| round | One question for the goldfish: `consequence` or `alternatives`. |
| objection | A goldfish FAIL, with its reason. |
| packet | The fixed, hashed set of files the goldfish sees. |
| teardown | Review that tries to find what is wrong. |
| grill | An interview with a person that writes the spec. |
| spec (to-spec) | `.pipeline/to-spec.md`: what is to be built. |
| rung | Size of the job: one-liner, micro-spec, full-spec, project. |
| lock | The spec's hash taken at Define. |
| declaration | A recorded who and why for changing a locked spec. |
| drift | The spec changed after it was locked. |
| gate | A check that must pass before the run goes on. |
| advisory | Something worth noting that no machine can check; never blocks. |
| stage log | `.pipeline/stages.jsonl`: stage results in interactive sessions. |
| bypass | A logged, named decision to skip a gate. |
| wayfinder | `.pipeline/wayfinder.md`: one line per gate result. |

## Old and new names (proposed)

Command flags, saved JSON keys, printed text and the names `goldfish`,
`elephant`, `grill` and `teardown` do not change. So `--why` stays, and code
reads it as `args.why`; the saved key `"why"` stays.

**Variables and parameters**

| Old | New | Where |
|---|---|---|
| `rec` | `run_record` | run, report |
| `rec` | `stage_entry` | stage log |
| `rec` | `approval` | tickets |
| `rec` | `call_record` | goldfish |
| `why` | `reason` | everywhere, except the next row |
| `why` | `bypass_reason` | `dvc_stage.log`, which already has a `reason` |
| `ok` | `gate_passed`, `spec_is_stable`, `rung_is_supported`, `plan_is_shaped`, `log_is_clean`, `can_publish`, `teardown_passed` | by what it answers |
| `job` | `job_description` | run, gates, report |
| `ns` | `args` | every `main` |
| `ap`, `sub`, `p` | `parser`, `subcommands`, `<name>_parser` | every `main` |
| `rnd`, `r` | `round_name` | run, goldfish, report |
| `rc` | `build_result` | run (it holds an exit code, `"not-built"` or `"timeout"`) |
| `pkt` | `packet` | goldfish |
| `tin`, `tout` | `input_tokens`, `output_tokens` | goldfish |
| `rid` | `response_id` | goldfish |
| `tokens`, `tok` | `stub_script`, `stub_verdict` | goldfish (they are not token counts) |
| `st` | `round_tally`; `file_stat` | goldfish loop; file checks |
| `res` | `round_result`; `run_result` | goldfish loop; report |
| `ob` | `objection` | goldfish, report |
| `seq` | `review_number`; `call_number` | goldfish loop; call records |
| `decls`, `pre_decls` | `declarations`, `declarations_before_build` | run, gates |
| `build_window`, `build_decls` | `declared_during_build` | run, gates (one thing, two names today) |
| `define_spec` | `spec_at_define` | run, goldfish |
| `grilled`, `overwrite_grilled` | `spec_is_grilled`, `should_overwrite_grilled` | run |
| `record`, `resolve` | `should_record`, `should_resolve_dns` | run; goldfish |
| `bad` | `log_error`; `builder_declarations` | stage log; gates |
| `last_td`, `limit` | `last_teardown`, `stage_limit` | stage log |
| `out`, `err` | `stdout_text`, `stderr_text` | build step |
| `v`, `vs`, `g`, `e`, `d`, `p`, `f`, `ln` | `verdict`, `round_failures`, `gate`, `entry`, `declaration`, `plan` or `path`, `file_entry`, `line` | loops |
| `i`, `j`, `x` | `position`, `last_spec_position`, `later_entry` | `_check_loop` |
| `aid`, `gid`, `h`, `lp`, `cur` | `advisory_id`, `gate_id`, `full_hash`, `lock_path`, `current_path` | various |
| `el`, `t0` (variable), `code` | `elapsed_seconds`, `start_time`, `exit_code` | run, report |
| `raw` | `response_bytes`, `history_text`, `ticket_list` | by what it holds |

**Functions**

| Old | New |
|---|---|
| `_run` | `_run_pipeline` |
| `_section1` … `_section6` | `_section_built`, `_section_objections`, `_section_responses`, `_section_rounds`, `_section_gates`, `_section_spec_drift` |
| `_section8_history` | `_section_history` |
| `_ix` | `_stage_position` |
| `_loops` | `_split_into_loops` |
| `_read`, `_append`, `_path` (stage log) | `_read_stage_log`, `_append_entry`, `_stage_log_path` |
| `_load` (tickets) | `_load_approvals` |
| `stage` (run) | `print_stage_heading` |
| `_decl_key`, `_lock_decl_keys` | `_declaration_key`, `_declaration_keys` |
| `_body_text` | `_is_plan_content` |
| `norm` | `collapse_spaces` |
| `_short` (three files) | `_short_hash` |
| `_sha` (goldfish, takes bytes) | `_sha256_hex` |
| `_sha` (tickets), `_sha_file` (report), both take a path | `_file_sha256` |

**Kept on purpose:** `exc`, `fd`, `fh`, `ctx` in `register` (the plugin host's
interface), single letters inside one-line comprehensions, and `test_mode`.
