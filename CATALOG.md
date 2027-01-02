# Catalog submission — Hermes plugin catalog

Submission is a PR to `NousResearch/hermes-agent` adding one file:
`plugin-catalog/disciplined-vibe-coding.yaml` (see Entry schema in that
repo's `plugin-catalog/README.md`). There is no self-serve registry.

## Draft entry (fill in `sha` after commit + push, then PR)

```yaml
name: disciplined-vibe-coding
repo: https://github.com/bmtrnavsky/disciplined-vibe-coding
sha: PUT-PINNED-COMMIT-SHA-HERE
description: Define/Plan/Build/Verify pipeline with five folded-in practices, for non-engineer builders
maintainer: bmtrnavsky
tier: community
category: general
version: "0.5.2"
docs_url: https://github.com/bmtrnavsky/disciplined-vibe-coding#readme
readme: true
capabilities:
  provides_tools: []
  provides_hooks: []
  provides_middleware: []
  requires_env: []
```

`version` must match the pinned code — bump it in the same PR that bumps `sha`.

## Before opening the PR

1. Commit + push this repo, then put the full 40-char commit SHA in `sha:`.
2. Run `hermes plugins validate` (includes the `security scan` check) against
   the pinned commit. `dangerous` fails admission; `caution` findings go in
   the CI log for the reviewer — do not merge past them.
3. Confirm declared `capabilities:` match what the plugin registers at the
   pinned commit (undeclared capability creep is treated as a security issue).

## Disclosure lines for the PR description (rule 13)

- Skill content is Markdown: thirteen skills under `skills/`, a pipeline
  overlay under `plugins/disciplined-vibe-coding/`. No binaries, no
  runtime dependencies, no background processes, no telemetry.
- Network use from this pack's own code is only in the optional unattended
  runner (`scripts/dvc_run.py`), which also runs the `--build` command it is
  given. It asks a model to review the build, one call per review question (two
  per run). It sends nothing until the user has approved that repo once, typing
  at a terminal (`scripts/dvc_consent.py grant`) or tapping a checked approval
  card / localhost desktop prompt. The desktop prompt
  (`scripts/dvc_consent_desktop.py`) binds 127.0.0.1 only and makes no network
  call beyond loopback.
- Sent: the locked spec, `spec.lock`, the plan, `build-log.txt`, and the text
  files the build created or changed (at most 50, 100 KB each); `--since REF`
  adds tracked files differing from REF and `--include GLOB` adds untracked
  files only where a grant `--allow` pattern approves. Not sent: untouched
  files, git-ignored files, files in a nested git repository (another worker's
  worktree), files with secret-like names, and files whose text looks like a
  secret. That last check is a tripwire, not a guarantee. Withheld or left-out
  files are named in the local report.
- As a Hermes plugin, Hermes makes the call with the model set in
  `auxiliary.dvc_reviewer`, or the profile's own model if unset (that main model
  is then part of the approval) or if that one fails (or another fallback the
  user configured). If the user sets `DVC_GOLDFISH_API_KEY` or
  `DVC_GOLDFISH_BASE_URL`, the runner calls that service directly instead
  (Google's Gemini by default); the direct route is never chosen silently.
- One root `__init__.py` (stdlib only, no imports beyond the host API)
  registers the skills, a model slot (`auxiliary.dvc_reviewer`) and the
  `hermes dvc-review` command that the unattended runner uses. It also guards a
  lazy call to `dvc_consent_cards.py`, which registers one Telegram platform
  handler, one Telegram button prefix (`dvcconsent`), and a `/consents` slash
  command (using `ctx.ask_choice` when requests wait; no typed argument can
  approve) for phone and chat approval. A waiting request is written by
  `scripts/dvc_consent.py request` or by `scripts/dvc_run.py` when a run stops
  for approval (exit 4 both ways, never a grant). Only a sender the
  gateway's own allowlist admits, in the home chat, can tap a card. The adapter
  uses the gateway's own Telegram bot: no bot token is stored in this repository
  and `TELEGRAM_BOT_TOKEN` is never read. Card text carries only repo paths, the
  destination description, and the approval terms the terminal `grant` already
  shows; no code or file content is sent through Telegram. If Hermes lacks the
  host internals, the adapter logs an error, records `adapter-status.json`, and
  the terminal `grant` still works. After installing or updating DVC, restart
  the Hermes gateway or phone approval cards will not send.
- Ships an opt-in Hermes Desktop notifier (`desktop/plugin.js`,
  `@hermes/plugin-sdk`, `defaultEnabled: false`) and a small read-only backend
  route (`dashboard/manifest.json`, `dashboard/plugin_api.py`,
  `dvc_desktop_routes.py`) exposing only `GET /api/plugins/disciplined-vibe-coding/requests`
  with safe display metadata (`id`, `created`, `repo`, `reviewer`, `allow`). No
  route can approve, deny, or revoke. The desktop notifier stays off until the
  user enables **Disciplined Vibe Coding** in Hermes Desktop (**Hermes Market →
  Plugins** / **Capabilities → Plugins**); when enabled, it stays quiet while
  nothing waits, notifies once per new request (`ctx.os.notify` when
  backgrounded, `host.notify` when focused) with the text "Click to review, or
  type /consents in a Hermes chat.", and clicking opens `/consents` (Windows
  notifications have no action buttons). It also registers a
  **Settings → Plugins** page titled **Disciplined Vibe Coding** with
  **Approving DVC jobs** guidance (type `/consents` in a Hermes chat; if the
  chat started in Telegram, approve in Telegram or start a new Hermes chat) and
  a **Review waiting approvals** button that opens `/consents`; the page never
  approves, denies, or revokes.
- `spec_lock.py` and `scripts/` are standard-library Python and shell that the
  agent or user runs; nothing there runs by itself.
- Ships three optional hooks in `hooks/`, documented in `HOOKS.md`, switched off and never registered by the plugin (`provides_hooks: []`): a research-freshness shell hook (`readcheck.sh`) and two stdlib Python hooks (`dvc_start.py`, `dvc_done.py`). `dvc_start.py` nudges a coding job to load DVC; `dvc_done.py` refuses a done claim when code changed and fresh DVC stage logs are missing. Each runs only if the user adds it to a profile's `hooks:` config; `HOOKS.md` gives the steps for Windows and Linux.
- No `requires_env` and no OAuth. As a Hermes plugin it needs no key: Hermes
  makes the call with its own. The runner starts `hermes` with a reduced
  environment, so keys in the caller's environment do not reach it:
  `HERMES_HOME`, `PATH` (without folders inside the work folder), and on Windows
  `SYSTEMROOT`, `COMSPEC`, `PATHEXT`, `TEMP`, `TMP`, `USERPROFILE`, elsewhere
  `HOME`, `LANG`, `LC_*`, `TMPDIR`. It runs `hermes config get` to read the
  reviewer setting and `hermes dvc-review` to make the call.
- The direct call reads `DVC_GOLDFISH_API_KEY` from the environment and never
  stores or prints it.
- Run history is kept in `~/.dvc/history`; approvals, waiting approval
  requests, card events and a log of each send in `~/.dvc/consent`.
- Catalog installs pin by SHA. The repo also ships `scripts/update.sh`,
  which refreshes a checkout from a fresh tree (replacing shipped files,
  reapplying the `user/` overlay, never writing into `user/`); it runs
  only when the user invokes it and is not part of catalog install.
