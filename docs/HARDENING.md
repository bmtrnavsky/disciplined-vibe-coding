# Hardening note (engineers)

What the DVC runner guarantees, what it does not, and the suite that proves
each claim. For the product overview, see [README.md](../README.md).

## Runner design

`scripts/dvc_run.py` runs Define → Verify with no human in the loop. The
builder does the work; a blind goldfish reviewer judges one hash-locked
packet, one shot, objects only. Gates G1–G7 are automatic checks, not
prompts — see `plugins/disciplined-vibe-coding/SKILL.md` and
`scripts/dvc_gates.py` for the gate table.

`scripts/selfcheck.sh` is LINT-ONLY — its header says so. A green
selfcheck without a green behavioural run proves nothing.

Before anything is sent, one gate in `dvc_goldfish._ask_reviewer` needs the
user's approval for the repo and destination (`scripts/dvc_consent.py`), for
both the Hermes call and the direct one. Secret detection
(`scripts/dvc_select.py`) is a tripwire, not a guarantee.

Phone and desktop approval reuse that gate. `request`, and a run that
stops for approval, write only a pending file under `~/.dvc/consent/pending/`
and never a grant. One isolated adapter
file at the plugin root (`dvc_consent_cards.py`) uses the Hermes gateway's own
Telegram bot through `register_platform_handler`, `register_sdk_button` and
`/consents`; taps are allowlist-checked by the gateway and re-checked in the
handler against the stored adapter and batch chat id. All ids, batches, used
requests, grants and events live on disk, so a restart neither loses a button
nor repeats a decided request. `scripts/dvc_consent_desktop.py` serves the same pending requests on a
loopback-only page with a random one-time path, Host and Origin checks,
POST-only decisions, and snapshot-bound **Approve all** (covering only the
requests and terms shown on that rendered page; later arrivals wait for a
refresh); it holds no bot token. `/consents` in Hermes chat uses
`ctx.ask_choice` to review waiting requests one repo at a time with full terms
(reusing the same approve/deny and sender checks; no typed argument may
approve; returning `None` changes nothing and prints the terminal command).
The optional Hermes Desktop notifier (`desktop/plugin.js`, `defaultEnabled:
false` — off until the user turns it on in **Hermes Market → Plugins** or
**Capabilities → Plugins**) polls only the read-only route
`GET /api/plugins/disciplined-vibe-coding/requests` (`dvc_desktop_routes.py`,
`dashboard/plugin_api.py`; no route can approve, deny, or revoke), notifies
once per new request (`ctx.os.notify` when backgrounded, `host.notify` when in
front; Windows notifications have no action buttons), and clicking opens
`/consents`. When Hermes lacks the host internals the adapter logs an ERROR,
writes `~/.dvc/consent/adapter-status.json` with `available: false`, and the
terminal `grant` remains the fallback. No bot token is stored in DVC.
Additional 0.5.1 regression tests live in `tests/test_consent_051.py`,
`tests/test_runner_051.py`, and `tests/test_desktop_051.py` (wired into
`tests/dvc_behavioural.py`).

## Behavior-to-test table (fixes A–G and N1–N8)

Every row is covered by `tests/dvc_behavioural.py` (331/331 green; install
`tests/requirements-test.txt` once, then run
`python tests/dvc_behavioural.py`). Fix details live in
`plugins/disciplined-vibe-coding/CHANGELOG.md` (fixes A–G, SHAs
b6668c8/75c31a0/adf1718/64841c0/2a6694c/e1146dd/74b6ca9; the N1–N8 round
is under `## 0.3.3`).

| Built behavior | Test |
|---|---|
| End-to-end pass with stubbed reviewer | `test_end_to_end_pass_with_stubbed_reviewer` |
| Vague artifact objected to; genuine artifact passes, no trigger words | `test_vague_artifact_is_objected_to`, `test_genuine_artifact_passes_without_trigger_words` |
| Word-match judge deleted; real parser disagrees with word-match | `test_word_match_disagrees_with_real_parser` |
| Failing gate stops the run and is named | `test_failing_gate_stops_and_is_named` |
| No `--build` → NOT BUILT, exit 2 | `test_no_build_reports_not_built` |
| Build stdin closed; input-hungry build fails fast (timeout tree-kill) | `test_build_needing_input_fails_fast` |
| Undeclared spec drift fails at G7 | `test_undeclared_spec_drift_fails` |
| Build-window self-declare fails G7; outside-Build declare still passes | `test_build_rewrite_plus_self_declare_fails_at_g7`, `test_declare_outside_build_still_passes` |
| Reviewer packet carries the Define spec, not the current file | `test_packet_carries_define_spec` |
| Packet assembly rejects links escaping the workdir (symlink, hardlink, resolved path) | `test_symlink_to_outside_secret_is_rejected`, `test_hardlink_to_outside_is_rejected`, `test_escaping_resolved_path_is_rejected` |
| Unattended run: the first review FAIL is final, both rounds still asked | `test_fail_is_not_asked_again`, `test_bold_fail_fails_the_whole_run` |
| Any FAIL or "cannot judge" beats a PASS in any order; text outside the verdict line is never a pass | `test_any_fail_line_wins`, `test_cannot_judge_wins_over_pass`, `test_fail_in_another_format_is_not_ignored` |
| A run ended by Ctrl-C, a garbled reply or a closed output pipe is recorded FAILED and blocks the next run | `test_ctrl_c_between_the_two_rounds`, `test_garbled_character_in_the_objection`, `test_output_pipe_closes_during_the_review` |
| With a caller that reworks files: same-round stop at 2, total cap, counts survive spec amendment | `test_same_round_stops_at_two`, `test_total_cap_stops_the_loop`, `test_failure_count_survives_spec_amendment` |
| Re-run over FAIL refused unless `--fresh`; history lives outside the workdir, hash-chained, with a workdir mirror | `test_rerun_over_fail_is_refused_and_cited`, `test_erased_workdir_history_still_refuses`, `test_history_lives_outside_the_workdir` |
| Minimal build env: reviewer key unreachable from builds | `test_build_env_hides_reviewer_key` |
| Proxy settings, SSL_CERT_FILE, SSL_CERT_DIR and SSLKEYLOGFILE cannot reroute or expose the reviewer call | `test_hostile_proxy_and_certificate_never_see_the_key`, `test_certificate_trusted_only_by_the_environment_is_rejected`, `test_session_keys_are_not_logged` |
| Reviewer call trusts the system's certificates (Python's own list only if there are none), checks the host name, needs TLS 1.2 or later, and stops if nothing can be checked | `test_trusted_certificate_for_another_name_is_refused`, `test_system_files_come_before_the_one_python_ships`, `test_context_is_strict_even_where_python_is_not`, `test_system_trusted_certificate_works_and_skips_the_proxy`, `test_windows_store_limits_are_respected`, `test_tls_older_than_1_2_is_refused`, `test_no_system_certificates_stops_before_connecting` |
| As a Hermes plugin: Hermes picks the model and holds the key; the reviewer gets only the brief and the packet, no tools; no reply, two replies or an error never pass; a `hermes` program in the work folder is never run, and Hermes gets no program folder from there; one that hangs or fails cannot pass | `test_hermes_picks_and_calls_the_model`, `test_the_reviewer_sees_only_the_brief_and_the_packet`, `test_no_reply_from_hermes_never_passes`, `test_a_hermes_left_in_the_project_is_never_run`, `test_a_hermes_from_the_work_folder_is_skipped`, `test_hermes_gets_no_program_folder_from_the_work_folder`, `test_a_pass_from_a_hermes_that_failed_is_refused`, `test_a_hermes_that_hangs_is_stopped` |
| Clean-code advice reports new or changed Python only, says "not checked" for the rest, and cannot change a gate or exit code even when it breaks | `test_old_code_is_never_reported`, `test_other_languages_are_named_as_not_checked`, `test_findings_are_in_the_report_and_change_nothing_else`, `test_a_broken_checker_cannot_change_the_run` |
| Reviewer stub needs `--test-mode`; stub env without the flag is ignored | `test_stub_env_without_flag_is_ignored`, `test_stub_with_flag_is_marked_stub_everywhere` |
| Every stubbed verdict marked STUB (screen, goldfish.json, call record, report) | `test_stub_with_flag_is_marked_stub_everywhere` |
| Report fields collapsed to one line; forged `Result: SUCCEEDED` cannot lead | `test_forged_job_cannot_lead_with_succeeded` |
| Mutation sentinels: disabling same-round or neutering the goldfish turns the suite red | `test_same_round_disabled_would_be_caught`, `test_never_object_would_be_caught` |
| Grill trace is the spec marker, not a timestamp; a grilled spec loads with no round file at all | `test_grilled_by_line_loads_without_any_round_file` |
| An open grill round stops the run at Define: exit 4, spec bytes unchanged, no Plan, report says NEEDS INPUT | `test_open_round_file_parks_the_run_before_define` |
| A round file with no `status:` line fails closed as open, and the stop names the file | `test_round_file_without_a_status_line_counts_as_open` |
| Answered rounds with no grilled spec on disk still stop the run, and the reason names `grilled-by` | `test_answered_round_with_no_grilled_spec_parks_too` |
| Answered rounds plus a grilled spec get past Define, so the stop is not sticky | `test_answered_round_with_grilled_spec_runs_past_define` |
| `--overwrite-grilled-spec` does not override an open round | `test_overwrite_flag_does_not_override_an_open_round` |
| The grill skill's claims about `dvc_run` are asserted against the runner's own text | `test_runner_half_matches_the_code` |
| Runner ceiling: full-spec stops OUT OF SCOPE before Build (no `out.txt`, no plan, G1 never runs, report says OUT OF SCOPE, a re-run is not refused) | `test_full_spec_stops_out_of_scope_before_build` |
| Project rung also stops at the ceiling | `test_project_rung_also_stops` |
| A grilled micro-spec is let through the ceiling (NOT BUILT, exit 2) | `test_grilled_micro_spec_runs` |
| A template-shaped grilled spec stops at the ceiling, not at G1 with "swapped or hollow" | `test_template_shaped_grilled_spec_stops_out_of_scope_not_g1` |
| G1 names a missing `Job:` line instead of blaming a swapped spec | `test_missing_job_line_names_itself` |
| G1 compares the `Job:` line whole: `Job: abcd` does not pass `--job ab` | `test_prefix_job_no_longer_passes` |
| A multi-line `--job` is written as one line and cannot inject a `rung:` line | `test_multiline_job_is_written_as_one_line` |
| A fix is a new PASS for the same gate at the same stage; no bypass needed | `test_fail_then_pass_clears`, `test_pass_at_wrong_stage_does_not_clear` |
| A failed Teardown, a re-plan and a second pass is a legal rework loop | `test_teardown_rework_loop` |
| A second Define after a Verify pass starts a new loop (a second milestone) | `test_two_loops` |
| A step back with no FAIL before it is an order defect | `test_rewind_without_fail_is_defect` |
| A re-plan after Build needs a fresh Teardown | `test_replan_after_build_needs_fresh_teardown` |
| A Build logged during a failed Verify is not "ahead" on the rework check | `test_before_build_during_verify_rework` |
| A defect in an earlier loop is reported, not hidden by the last loop | `test_closed_loop_defect_is_reported` |
| `dvc_stage.py check` exit codes for the loop rules | `test_cli_exit_codes` |
| Define PASS refused without a spec lock that hashes the to-spec; check() fails on missing or stale lock; Define BYPASS still records | `test_define_pass_without_a_lock_is_refused`, `test_define_pass_with_a_stale_lock_is_refused`, `test_define_pass_refused_when_lock_module_unreadable`, `test_define_pass_refused_when_lock_is_broken`, `test_check_fails_on_a_hand_written_define_pass_with_no_lock`, `test_check_fails_when_lock_no_longer_hashes_the_spec`, `test_matching_lock_lets_log_and_check_pass`, `test_define_bypass_without_a_lock_still_records` |
| Publish: approval alone does not publish; a recorded Teardown pass is required | `test_check_fails_without_teardown` |
| Publish: a Teardown pass with no plan digest refuses | `test_teardown_without_plan_digest_fails` |
| Publish: a later Teardown FAIL, or a re-plan, voids the pass | `test_failed_or_stale_teardown_fails` |
| Publish: a plan body edit after teardown refuses | `test_plan_body_edit_after_teardown_fails` |
| The plan reaches Build APPROVED with card ids written and the gate green | `test_full_lifecycle_closes` |
| Only an exact `Status: DRAFT` or `Status: APPROVED` line is bookkeeping; a longer Status line is content | `test_status_line_carrying_content_counts` |
| A body edit after approval still breaks the binding | `test_body_edit_still_breaks_binding` |
| CRLF line endings do not move the digest | `test_crlf_does_not_change_digest` |
| A pre-v2 approval record (no digest) still checks by raw plan sha256 | `test_v1_record_still_checks` |
| A grill round filed under another job's slug is noted and ignored, not a park | `test_foreign_job_round_does_not_park` |
| A round with two status lines counts as open, and the stop names the count | `test_two_status_lines_count_as_open` |
| Without an approval for the repo nothing is sent and Hermes is not run: the run parks as NEEDS CONSENT (exit 4), is not recorded FAILED, does not block the next run, and keeps the build output and packet | `test_no_approval_parks_and_review_only_finishes_it`, `test_gate_disabled_would_be_caught` |
| `--review-only` finishes parked work without rebuilding and refuses work that changed since; a second run of the job still sends what it rebuilt unchanged | `test_no_approval_parks_and_review_only_finishes_it`, `test_review_only_refuses_work_that_changed`, `test_a_rerun_of_a_parked_job_still_sends_what_it_rebuilt_unchanged` |
| An approval covers one repo and the git worktrees it lists; a link is judged by where it leads; a revoked or ended approval parks | `test_grant_for_another_repo_is_refused`, `test_a_case_variant_is_the_same_repo_only_where_it_is_the_same_folder`, `test_a_link_is_judged_by_where_it_leads`, `test_git_worktrees_share_the_repo_approval`, `test_revoked_and_ended_approvals_park` |
| A changed destination parks (profile, reviewer model, endpoint, fallback chain, fallback allowance, direct address or model), and a caller from another Hermes profile is not refused and changes nothing | `test_a_changed_destination_parks`, `test_changed_service_or_model_parks`, `test_no_reviewer_slot_needs_an_approval_that_allows_the_main_model`, `test_the_callers_profile_must_be_the_plugins_own` |
| Only a person at a terminal can approve; the command says what goes where; `--until` is at most 16 hours, shown in the computer's local time; `--hermes-profile` names that profile's reviewer for grant and revoke | `test_refuses_without_a_terminal`, `test_says_what_is_sent_and_saves_only_the_typed_word`, `test_hermes_terms_name_the_profile_models_and_fallbacks`, `test_until_is_capped_and_shown_in_local_time`, `test_named_profile_grant_and_revoke_pass_a_profile_folder` |
| Only what the build created or changed is sent by default; `--since REF` adds tracked files differing from REF (committed or not); `--include GLOB` adds untracked files only where a grant `--allow` pattern approves, and with no `--allow` patterns it adds nothing; ignored and secret files are never sent, whatever flags are used | `test_unrelated_and_ignored_files_are_never_sent`, `test_a_tracked_file_that_is_ignored_is_not_sent`, `test_strays_outside_the_allowlist_cannot_fail_the_run`, `test_a_snapshot_never_counts_an_unread_file_as_new`, `test_since_reviews_tracked_files_differing_from_ref`, `test_include_adds_untracked_when_grant_pattern_approves`, `test_include_without_any_allow_pattern_adds_nothing` |
| No code to review stops before any model call as NO CODE (exit 6), not a pass and not FAILED, does not block a rerun, and prints the exact rerun command; with no approved `--allow` pattern it leaves `--include` out and says to approve a pattern first; a rejected file stays in the review set until one passes; `--include` outside the approved patterns leaves the file out, names it in the report and marks the run PARTLY REVIEWED (exit 9) | `test_no_code_build_only_tests_stops_with_rerun_command`, `test_include_without_any_allow_pattern_adds_nothing`, `test_rejected_file_stays_in_review_set_on_fresh_rerun`, `test_include_outside_approved_pattern_is_left_out` |
| A file named or looking like a secret is withheld, named in the report, in the build output, the plan and the build log; PARTLY REVIEWED (exit 9) when code is withheld, unless that leaves no spec or nothing the build made, which parks (NEEDS CONSENT) | `test_files_named_like_secrets_never_reach_hermes`, `test_secrets_in_source_log_and_plan_are_withheld`, `test_nothing_is_sent_when_the_whole_artifact_is_withheld`, `test_a_secret_in_the_spec_parks_instead_of_judging_without_it`, `test_each_kind_is_recognised`, `test_ordinary_text_passes`, `test_names_denied_in_any_case` |
| A plain clone can name a Hermes profile's reviewer (`--hermes-profile PATH`); no route at all or a missing `hermes` stops before Build with the exact command that works, not FAILED; printed rerun commands keep quoted `--job` and `--build` text whole on Windows and Linux, and on Windows print paths with forward slashes inside double quotes so cmd and Git Bash both run them | `test_plain_clone_uses_the_named_profiles_reviewer`, `test_no_route_stops_before_build_with_the_exact_command`, `test_hermes_cannot_start_stops_before_build`, `test_rerun_command_keeps_quotes_in_the_current_shell`, `test_windows_printed_command_runs_in_cmd_and_git_bash`, `test_windows_quoting_keeps_quotes_through_cmd`, `test_posix_quoting_keeps_quotes_through_sh` |
| One approval covers every worker on that repo and destination, including git worktrees, from any program; grants are stored per repo and destination owner so one never replaces another; approvals, history and parked work resolve to the real home folder even if a program changes HOME | `test_grant_for_one_destination_never_replaces_another`, `test_approvals_history_and_parked_use_the_real_home`, `test_git_worktrees_share_the_repo_approval` |
| Workers never see each other's files: any nested folder with its own `.git` is skipped whole | `test_nested_git_folders_are_skipped_whole` |
| One run per folder, with an operating-system lock that disappears if the process dies: the second run exits at once as BUSY (exit 8), not FAILED, and says to use its own worktree; separate worktrees run in parallel with only their own files | `test_second_run_in_the_same_folder_exits_busy_and_first_finishes`, `test_killed_run_releases_the_folder_lock`, `test_two_worktrees_run_in_parallel_each_with_its_own_files` |
| Agents cannot approve: `grant` refuses when an agent program's real environment marker is set, SKILL.md forbids it, README says plainly this stops accidents not a determined agent | `test_markers_and_clean_environment`, `test_grant_refuses_when_an_agent_program_started_it` |
| A restricted sandbox stops before Build with a clear reason as SETUP NEEDED (exit 7), not FAILED, when DVC cannot write its state folder or start hermes | `test_state_folder_unwritable_stops_before_build`, `test_hermes_cannot_start_stops_before_build` |
| Approvals and parked state are written atomically; audit lines stay whole under parallel writes and record the program that started the run | `test_save_grant_is_atomic_and_leaves_no_temp`, `test_audit_lines_stay_whole_under_parallel_writes`, `test_program_is_recorded_in_audit_and_report` |
| With `auxiliary.dvc_reviewer` unset the main model is part of the approval; changing only `fallback_providers` does not ask again | `test_main_model_is_part_of_the_approval_and_fallback_changes_do_not_reask`, `test_no_reviewer_slot_needs_an_approval_that_allows_the_main_model` |
| The farm-out path (plan, Teardown pass, tickets approved, outside work, Verify) finishes with no approval prompt and no NEEDS CONSENT | `test_farm_out_plan_teardown_tickets_outside_work_verify` |
| `hermes` is started with a short list of variables, never the caller's keys; its settings are read, never guessed | `test_the_child_gets_none_of_the_callers_keys`, `test_the_setting_is_read_without_a_guess` |
| Every send is logged with the files in the request; no log line, no send | `test_audit_log_matches_the_request`, `test_no_audit_line_means_no_send` |
| No key, no send; a FAIL already heard is not erased by parking | `test_no_key_sends_nothing`, `test_a_fail_is_not_erased_by_parking` |
| README, CATALOG and this table match the code | `test_readme_states_what_is_and_is_not_sent`, `test_catalog_names_the_child_environment`, `test_the_old_claims_are_gone`, `test_every_test_the_table_names_exists` |
| The grill skill says where `grilled-by` goes and that the answered round flips its status line | `test_step_8_says_where_the_marker_and_the_answer_go` |
| The grill skill states the job-slug rule and that a run reads only its own rounds | `test_round_file_slug_is_the_runners_own` |
| G3 rejects prefix headings, empty sections and template slots; the runner's micro plan and a filled full plan pass | `test_prefix_heading_is_not_a_micro_plan`, `test_empty_micro_plan_heading_fails`, `test_stepsister_heading_is_not_steps`, `test_all_headings_empty_fails`, `test_template_slots_only_fail`, `test_purpose_only_section_fails`, `test_runner_micro_plan_passes`, `test_filled_full_plan_passes` |
| `request` writes only a pending file and never a grant (even under an agent marker), exits 4 NEEDS CONSENT with the exact terms, pending id and terminal grant command, exits 0 with no pending file when already approved, stores terms/fingerprint/owner matching `grant`, and rejects `--until` | `test_request_writes_pending_and_never_a_grant`, `test_request_returns_zero_when_already_approved`, `test_request_terms_match_grant_terms`, `test_request_rejects_until_flag` |
| Phone cards: 8 requests across 3 repos become one card with short callback data; Approve all writes one grant per repo and marks all requests used; Review each sends each repo's full terms and approving one grants only that repo; Deny writes no grant; a Revoke button removes only that grant and re-renders; unknown/used/malformed request ids refuse without disk access; a changed destination marks stale and writes no grant; non-allowlisted users and other chats are refused; a pre-restart card still works from disk; a pending batch is re-sent once on a new boot; wiring attaches the home chat and spawns one watcher; missing Hermes internals fail loudly and leave the terminal fallback; `/consents` lists, revokes by id or unique prefix, refuses ambiguous prefixes, and fails closed without chat identity; card events log sends, taps, approvals and revocations without changing the model-send log | `test_one_card_batches_close_requests`, `test_approve_all_tap_writes_one_grant_per_repo_and_marks_every_request_used`, `test_review_each_posts_full_terms_per_repo`, `test_deny_tap_uses_requests_without_any_grant`, `test_revoke_button_removes_only_that_grant`, `test_unknown_or_used_request_id_fails`, `test_changed_fingerprint_does_not_approve_when_destination_changed`, `test_user_id_not_on_allowlist_fails`, `test_tap_from_another_chat_is_refused`, `test_old_card_button_works_after_gateway_restart`, `test_restart_resends_pending_once`, `test_adapter_wires_home_chat_and_spawns_one_watcher`, `test_adapter_fails_loudly_when_host_internals_missing`, `test_consents_command_lists_and_revokes`, `test_card_events_log_records_send_tap_approve_and_revoke` |
| Adversarial and property checks: under every agent marker with no TTY, `grant`, `request`, `list`, `revoke`, the desktop prompt and an unauthorized card tap can never create a grant; truncated or corrupted grant files never validate and an atomically written grant works again; request ids accept only 16 lowercase hex and invalid ones refuse without touching disk; destination fingerprints ignore key order, change with any field, and a changed destination raises NeedsConsent | `test_no_tty_agent_subprocess_cannot_create_grant_by_any_path`, `test_half_written_grant_never_valid`, `test_hypothesis_request_id_and_fingerprint`, `test_hypothesis_fingerprint_stability` |
| Desktop prompt: an agent or no-TTY start is refused; the localhost page needs the one-time nonce path, the right Host header, no cross-site Origin, POST-only decisions, and no-store/no-frame headers; individual approve/deny and approve-all use the same checks, replays return 409, and `main` shuts down after decisions | `test_guard_refuses_agent_and_no_terminal`, `test_nonce_host_origin_get_post_and_decisions`, `test_desktop_approve_all_and_main_shutdown` |
| Consent repair: `approve_request` saves the grant before writing used or unlinking pending (and a crash leaves pending intact with no used record); `approve_group` grants the combined `--allow` list (or unrestricted `[]` when any member has none) and refuses when folder, destination or patterns differ from the snapshot; unknown platforms stay closed on `/consents`; the main card lists every `--allow` pattern, warns on broad patterns (`*`, `**/*`, `*.*`), and states the secret check can miss things; cards rebuild from real folder/destination/patterns before first send and refuse at tap if changed; one `SenderSeat` OS lock coordinates senders across installs and subprocesses with one resend on takeover/restart; tap sends and edits run on the gateway's own event loop with the real `python-telegram-bot` `Bot` against a localhost server; card builds run off the event loop with one config lookup per profile per build; a tap changes its card to "Checking..." with buttons removed at once, an ignored tap answers "Still working on your last tap. Check the card.", a failed tap puts the buttons back with "That didn’t save. Tap again.", each tap reads each profile setting once and fresh on the next tap, a double tap approves once, and the destination is re-checked fresh on every tap; plugin registration failure writes `adapter-status.json` | `test_approve_request_saves_grant_before_marking_used`, `test_approve_request_crash_leaves_pending_and_no_used`, `test_approve_crash_before_grant_leaves_no_used_request`, `test_approve_group_grants_every_requests_allow_patterns`, `test_old_cards_keep_unknown_platform_closed`, `test_main_card_lists_patterns_warns_broad_and_says_secrets_can_be_missed`, `test_broad_patterns_and_mixed_empty_allow`, `test_card_built_from_real_folder_destination_and_patterns`, `test_refresh_batch_updates_snapshot_before_first_send`, `test_tap_refuses_when_patterns_change_after_card`, `test_tap_refuses_when_folder_changes_after_card`, `test_one_gateway_sends_and_another_takes_over_once`, `test_one_gateway_sender_lock_across_subprocesses`, `test_tap_send_and_edit_run_on_gateway_loop_with_real_telegram`, `test_slow_lookup_with_8_requests_never_stalls_loop`, `test_double_tap_approves_once_and_keeps_card_approved`, `test_destination_change_after_card_sent_is_refused_without_cache`, `test_plugin_registration_failure_writes_adapter_status`, `test_tap_shows_checking_card_without_buttons_then_result`, `test_tap_failure_restores_buttons_and_says_did_not_save`, `test_tap_checking_edit_failure_restores_buttons`, `test_tap_looks_up_profile_once_and_fresh_on_each_tap` |

## Accepted risks (not fixed, with revisit dates)

- `DVC_GOLDFISH_BASE_URL` decides where the API key goes, so whoever can set it
  receives the key. No revisit date set.
- Reviews through Hermes use Hermes's own connection, so the proxy and
  certificate rows above cover only the direct call. No revisit date set.
- If the chosen model fails, for instance on a rate limit, Hermes may answer
  with the profile's main model, often the one that built, even with no fallback
  configured. The run prints and records the model that answered. No revisit
  date set.
- When a model sends only its reasoning, Hermes hands that over as the reply. It
  passes only if it is nothing but the verdict line. No revisit date set.
- Rework reroll: a retry resends a byte-identical packet, so a real-model
  FAIL could reroll into a PASS — accepted to 2026-11-16.
- Corrupt or deleted `runs.json` erases the FAIL record — accepted to
  2026-11-30.
- Verdict-grammar strip, Windows PID reuse — accepted to
  2026-12-01.
- LOW-3 (`spec_lock.py` accepts an arbitrary `--spec` path): not worth
  fixing.
- Phone approval cards depend on Hermes internals (`register_platform_handler`,
  `register_sdk_button`, `native.bot`, `adapter.config.home_channel`). When
  those change the adapter fails loudly and terminal `grant` still works;
  revisit when Hermes ships the first-class surface requested in
  `docs/HERMES-APPROVAL-CARD-API.md`. No revisit date set.
- Phone card sends call `native.bot.send_message` directly and do not use
  Hermes's flood-wait wrapper; a failed send is logged and retried on the next
  watcher tick, never marked sent until Telegram confirms. No revisit date set.
- The no-TTY, phone and desktop gates stop accidents and ordinary agent calls;
  they are not a sandbox against same-user code importing `save_grant`, as the
  README says. No revisit date set.
