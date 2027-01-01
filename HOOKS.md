# HOOKS.md — optional Hermes hooks for this pack

Skills are advisory — hooks and the small stdlib gate scripts in `scripts/`
(`dvc_stage.py`, `dvc_tickets.py`) are what keep them honest. Hermes has four
hook systems
(gateway HOOK.yaml+handler.py, plugin ctx.register_hook(), shell hooks declared
under `hooks:` in a profile's config.yaml, plus outbound webhooks which are
notify-only and cannot steer the agent). This pack ships three optional hooks,
all switched off and none registered by the plugin:
`hooks/readcheck.sh` (shell) and `hooks/dvc_start.py`, `hooks/dvc_done.py`
(stdlib Python, Windows and Linux). CATALOG declares `provides_hooks: []`;
enabling a profile's `hooks:` config is the only way they run.

## Real constraint, read this before adding more

Shell hooks communicate over a strict JSON contract, not plain text:

- The script receives a JSON payload on **stdin** (`hook_event_name`, `tool_name`,
  `tool_input`, `session_id`, `cwd`, `extra`).
- The script must print **valid JSON** on **stdout** — `{}` for a no-op, or an
  event-specific shape. Plain text on stdout is non-matching output and is
  silently ignored; nothing surfaces to the model or the operator.
- **Only `pre_llm_call` can inject context** into the conversation
  (`{"context": "..."}`). `pre_tool_call` and `post_tool_call` can only
  `block` or `approve` a tool call — there is no context-injection path on
  those events. A hook meant to nudge rather than gate has to live on
  `pre_llm_call`, even if the original intent was to tie it to a specific
  tool (e.g. `write_file`/`patch`) via a `matcher`. `matcher` only applies to
  `pre_tool_call`/`post_tool_call` in the first place, so a `pre_llm_call`
  hook never takes one — it fires once per turn, unconditionally.
- First use of any `(event, command)` pair prompts for interactive approval
  and persists the decision to an allowlist. Approve it once in an
  interactive `hermes` session and you are done. Unattended contexts
  (gateway, cron) cannot prompt, so a newly added hook silently never
  registers there unless you opt in with `hooks_auto_accept: true`,
  `--accept-hooks`, or `HERMES_ACCEPT_HOOKS=1` — note that switch applies
  to every shell hook in that profile, not just this one.
- A hook's script content is trusted by command string, not by hash — editing
  the script on disk does not require re-approval. `hermes hooks doctor`
  flags mtime drift so you notice an edit happened.
- Every hook mechanism here is non-blocking by design at the framework level
  in the sense that a broken hook can't crash the agent — malformed JSON, a
  nonzero exit, or a timeout all just log a warning and continue. That is
  separate from whether an individual hook's own logic can block a tool call
  (`pre_tool_call` genuinely can, via `{"action": "block", ...}`) — §2 uses
  exactly that, while §1 stays advisory by choice.

## 1. readcheck (pre_llm_call; nudges, never blocks)

```yaml
hooks:
  pre_llm_call:
    - command: "<path-to-pack>/hooks/readcheck.sh"
      timeout: 5
```

Approve the hook once in an interactive `hermes` session when prompted;
that approval is saved and you are done.

Checks how long it's been since `.pipeline/read.log` (relative to the current
working directory) was last written. If it's been more than 40 minutes,
injects a one-line advisory into the next turn's context: touching an
unfamiliar API or codebase without reading docs first is exactly the failure
mode `research` and `debug` exist to prevent. If the log is fresh, the hook
emits `{}` and costs nothing.

This hook cannot stop a tool call, cannot require approval, and cannot see
which specific tool is about to run — those are `pre_tool_call` capabilities
this hook deliberately doesn't use, since the goal here is a nudge visible to
the model and the operator, not a gate that can misfire and block real work
on a false positive.

## 2. spec record (declared drift is advisory; undeclared drift fails)

`dvc_run.py` hashes the spec at Define (`spec_lock.py lock`).
A declared change (`declare --by NAME --why REASON`) re-hashes with
who/when/why — visibility only, never a block. A change with no
declaration fails the run at Verify (gate G7 spec-stable). No hook,
no prompt — the run enforces it, not a person.

```sh
python spec_lock.py lock                              # Define: hash the spec
python spec_lock.py check                             # re-hash and compare
python spec_lock.py declare --by NAME --why REASON    # record a change
```

- Lock lives at `.pipeline/spec.lock`: spec path, sha256, declarations.
- Undeclared drift prints a `spec drift: ... lock <hash> != current <hash>`
  line and fails the run at Verify (gate G7) — never a silent pass.
- Missing/unreadable lock or spec fails gate G7 at Verify, never a warning.
- Declared drift re-hashes, appending who/when/why plus old/new hashes —
  the record is visible in the lock, never silent; it stays advisory.

## 3. DVC START and DONE (optional Python hooks; switched off)

These two hooks make DVC start by itself when the plugin is enabled but the
agent never loads DVC. They are a separate change from the consent fix: they
ship in `hooks/` only, the plugin never registers them, and nothing runs until a
profile's `config.yaml` names them. Both are standard-library Python, share
`hooks/dvc_hook_common.py` (while still running standalone from any folder),
and work on Windows and Linux.

```yaml
# Windows example (use python3 and POSIX paths on Linux/macOS)
hooks:
  pre_llm_call:
    - command: "python C:/path/to/pack/hooks/dvc_start.py"
      timeout: 10
  pre_tool_call:
    - command: "python C:/path/to/pack/hooks/dvc_done.py"
      matcher: "kanban_complete"
      timeout: 20
```

Approve each hook once in an interactive `hermes` session when prompted; for
unattended sessions opt in once with `hooks_auto_accept: true`,
`--accept-hooks` or `HERMES_ACCEPT_HOOKS=1` (that switch applies to every shell
hook in the profile). Editing a hook script needs no re-approval;
`hermes hooks doctor` flags mtime drift.

**START (`pre_llm_call`, `dvc_start.py`).** On a coding job — a Kanban coding card
or a direct chat that asks for code in a code folder — it injects one line
telling the agent to load the full `disciplined-vibe-coding:disciplined-vibe-coding`
main skill before writing code. It goes quiet once that skill's text is already
in the conversation history, and on questions or non-code work. It never blocks
anything.

**DONE (`pre_tool_call` on `kanban_complete`, `dvc_done.py`).** When a card calls
`kanban_complete` after changing code (a source file changed, added, deleted or
renamed since the card started; screenshots, JSON, CSV, HTML reports, logs and
notes such as `.md` and `.txt` do not count; files already uncommitted before it
do not count), it runs `scripts/dvc_stage.py check` over only the stage entries
logged since this card started (from the card's first run start time in the
Kanban database, so a retry keeps the first run's start; if the card is unknown
it uses its own first sighting). If the check fails, it
refuses the call with `{"action": "block", "message": ...}`, naming the missing
stage and telling the agent to do that stage, then log it with
`scripts/dvc_stage.py log` — never a ready-made PASS command. Work done by
Codex, Antigravity or Claude Code counts, because the lead agent logs each stage
when it happens; a log finished before this card first started does not count. Cards
that change only non-code files (notes, data, reports, logs, screenshots) or
that change no code (including one started in a folder with uncommitted
changes) complete normally.

- After three refusals it tells the agent to call `kanban_block` with the reason,
  so the card goes to normal stopped-card triage — it never waits for a person.
- Agents must log stages when they happen, never afterward to get past this hook.
- If a hook crashes it writes the error to `~/.dvc/hooks/errors.log` and prints
  `{}`, so work continues.
- Refusal counts live in `~/.dvc/hooks/done/<task-id>.json` and clear on a pass
  or when the card changes no code.
