# A coding agent for non-engineers and vibe coders

![Terminal demo: the spec-lock gate blocks the edit, then Verify passes](docs/terminal-demo.gif)

![Disciplined Vibe Coding](docs/social-preview.png)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Hermes Plugin](https://img.shields.io/badge/Hermes-Plugin-teal.svg)](https://hermes-agent.nousresearch.com/docs)
[![Version](https://img.shields.io/badge/version-0.5.0-orange.svg)](plugins/disciplined-vibe-coding/CHANGELOG.md)
[![Emerging in Awesome AI Agents](https://img.shields.io/badge/Emerging_in-Awesome_AI_Agents-0969da)](https://github.com/NipunaRanasinghe/awesome-ai-agents/blob/main/EMERGING.md)

> **On version 0.3.0 to 0.3.5? Update now.** Those versions can send your
> reviewer API key to the wrong server if the review service redirects the
> call. Version 0.4.0 fixes it. If you ran unattended reviews with
> `DVC_GOLDFISH_BASE_URL` set to a custom address, replace that key too.
> The Hermes catalog may still offer an old version; the Hermes command under
> [Install](#install) gets the current one.

## What it does

Disciplined Vibe Coding is a skill pack and persona for a coding agent
(built for Hermes; portable to any agent that supports skill files). It is
for someone who wants to build real software, from small fixes through
multi-week projects, without being a software engineer. It supplies the
discipline a senior lead would insist on: say what done looks like before
building, test before shipping, verify before claiming finished. You lean
on the loop instead of having to already know it.

## How it works

Every task runs one loop, start to finish, in the same order each time:

    Define (intake -> brainstorm) -> Plan (research <-> plan) -> Teardown -> Build (test-first -> execute <-> debug) -> Verify (verify -> version)

In plain words: you and the agent agree on what done means and write it
down (Define), shape the approach and check it against prior art (Plan),
confirm the job is still worth doing before any code changes (Teardown),
build it with tests written first (Build), then prove it worked and record
the result (Verify). One loop per small task, or per milestone of a larger
project. The repetition is deliberate: you learn the shape of good practice
by watching it applied the same way each time. Full pipeline with stages
and artifacts: `plugins/disciplined-vibe-coding/SKILL.md`. Using another
agent? See `READERS.md`.

What the loop refuses is covered by `tests/dvc_behavioural.py` (331/331
green; install the test packages once with
`python -m pip install -r tests/requirements-test.txt`, then run
`python tests/dvc_behavioural.py`): no building before
done is written down, no shipping past a failed check, no claiming success
because a command did not error, no committing secrets, no rounding a
near-miss up to good enough.

## Proof you can read

Before building starts, the agent writes down the features the job will
deliver, in your words, and sizes that list to the job. Each check along the
way names the feature it proves. A feature with no check fails the claim, so
the work goes back to be proved instead of shipping on trust. The final report
ends with a count: four features, four covered.

This is how AI-built work earns trust without anyone reading every line. You
read a list of features, you read a list of checks, and you see the two line
up. A bigger job gets a longer list, not a looser one.

## Stakes-aware, not one-size-fits-all

Every task gets a tier: **TOY** (learning, nothing at risk), **WORKFLOW**
(your own systems could break), or **MONEY** (payments, live trading,
anything public-facing). The tier changes what gets asked, what gets a
rollback plan, and whether a stronger model reviews the work before it's
called finished.

## Why this instead of a strict checklist

This pack sizes the ceremony to the job: a small, low-risk fix gets one short
pass, and the heavier reviews, rollback plans, and second looks appear only as
the stakes rise. Every step is explained in plain words while it happens, so
someone who does not write code learns the shape of good practice instead of
just following orders. Strict checklists are written for engineers: they run the
full ritual on every task however small, with no exceptions, and assume you
already know why each step exists. That discipline is real, and this pack
borrows from it (see ATTRIBUTIONS.md). The difference is fit: if you want
identical rigor at every size and you already speak the language, a fixed
checklist suits you; if you want the rigor to grow with the risk and to teach
as it goes, use this.

## Install

Three ways in. All are plain files; nothing to compile.

**Hermes:** run this, then **restart Hermes and the Hermes gateway** (if you do
not restart the Hermes gateway after installing or updating DVC, phone approval
cards will not send). The same command updates an older copy. For one profile
only, put `-p NAME` right after `hermes`.

```bash
hermes plugins install bmtrnavsky/disciplined-vibe-coding --force --enable
```

Hermes notes that this source is not from its catalog. That is expected: it
comes straight from this repo.

**Path A: Ask your agent.** Copy this line into your coding assistant:

```
Install the disciplined-vibe-coding plugin from https://github.com/bmtrnavsky/disciplined-vibe-coding.
```

**Path B: Self install.** Run these two commands, then do the three steps
below.

```bash
git clone https://github.com/bmtrnavsky/disciplined-vibe-coding
cd disciplined-vibe-coding
```

1. Copy the persona (`SOUL.md`) and the skills folder into your assistant, using its own instructions for where written guidance lives.
2. Open `USER.md.template`, fill in the bracketed lines about you and what you're building, and save it where your assistant reads it.
3. Per-assistant details (exactly which folders to copy, and what changes when your assistant has no skill loader) are in `READERS.md`.

No git? Use the green Code button on the repo page, choose Download ZIP, and
unzip it. Everything after that is the same.

## Optional hooks

Two optional hooks ship switched off and are never registered by the plugin: `hooks/dvc_start.py` (`pre_llm_call`) nudges a coding job to load DVC, and `hooks/dvc_done.py` (`pre_tool_call` on `kanban_complete`) refuses a done claim when code changed and no fresh DVC stage logs exist. To turn them on for one profile, add both under that profile's `hooks:` config and approve them once; `HOOKS.md` has copyable steps for Windows and Linux.

Unattended review has a separate consent step: the first run on a repo stops at `NEEDS CONSENT` until you approve it once at a terminal (`scripts/dvc_consent.py grant`) or from a phone card / desktop prompt (`scripts/dvc_consent.py request`).

## How to use it

**Install:** your helper sets it up in your profile: the personality, the
skill library, and a short note about you and what you're building. You
don't install anything yourself and you never have to edit a settings file.

**First run:** tell it what you want built, in your own words. "Add a
contact form to my site." "Make the invoice totals round correctly." It
asks what "done" means, writes that down, and shows you the answer before
it starts building. If your description is thin, it asks questions instead
of guessing.

**What to expect:** each step announces itself and says what it is doing
and why. When something cannot be proven, it stops and tells you rather
than carrying on quietly. At the end you get a short report: what changed,
what was checked, and what is still open.

**Day to day:** small jobs take one pass. Bigger projects break into
milestones, each with its own pass, so you always know where you are. You
can stop at any moment and ask "where are we?" and get a straight answer.

**Using a different assistant?** The same pack works with any assistant that
can load written instructions. The setup note in this repo covers the one
thing that changes.

Sibling project:
[spec-driven-data-analysis](https://github.com/bmtrnavsky/spec-driven-data-analysis)
applies the same discipline to data work: lock the spec before touching
the data, verify every run.

## Who reviews unattended runs

The optional unattended runner (`scripts/dvc_run.py`) has a second model review
each build. That model starts fresh, with no memory of the work. It sends nothing
until you approve the repo: type `/consents` in a Hermes chat to review a
waiting approval or see existing approvals. If the chat started in Telegram,
approve it in Telegram, or start a new Hermes chat and type `/consents` there.
Details are in
[What leaves your machine](#what-leaves-your-machine).

**In Hermes,** Hermes makes that call, so this pack needs no API key and any
model your profile can use will work. Until you choose one, the profile's own
model reviews. To choose, ask your agent to change the DVC reviewer model, or run:

```bash
hermes config set --force auxiliary.dvc_reviewer.provider PROVIDER
hermes config set --force auxiliary.dvc_reviewer.model MODEL
```

Pick a different model from the one that builds, because a model tends to miss
its own mistakes. Each run prints the model that answered. If your choice fails,
Hermes may use another one.

This needs Hermes's default `plugins.isolation: in_process`. With `host`, the
review cannot run, so the run stops and does not pass.

**Outside Hermes,** set `DVC_GOLDFISH_API_KEY`. The default service is Google's
Gemini; `DVC_GOLDFISH_BASE_URL` and `DVC_GOLDFISH_MODEL` change it.

## What leaves your machine

Only the unattended runner sends code or files, and **nothing is sent until you
approve a repo once.** (The approval card itself sends only repo paths, the
destination description and the approval terms.) The first run on a new repo
builds, then stops as `NEEDS CONSENT` (exit 4). That is not a failure: the work
is kept, and the run prints the two commands to use. You run the first one
yourself, in a terminal:

```bash
python scripts/dvc_consent.py grant --workdir PATH
python scripts/dvc_run.py --review-only --workdir PATH
```

`grant` shows exactly what would be sent and where, and saves nothing unless you
type `approve`. One approval covers that repo and all its git worktrees, for one
destination, and stays until you revoke it. Each destination keeps its own
approval, so one program or profile never replaces another's. `--allow 'src/*'`
narrows what is sent; `--until 06:00` (your computer's local time, at most 16
hours) ends the approval by itself. `grant` refuses to run when an agent program
started it: that stops accidents, not a determined agent.

**Approving on your phone, in chat, or on desktop.** If Hermes's Telegram
gateway is running (restart the gateway after installing or updating DVC, or
phone approval cards will not send), with `/sethome` set to your chat once and
your Telegram user id in the gateway's allowed-user list, an agent can ask for
approval instead of only parking the run:

```bash
python scripts/dvc_consent.py request --workdir PATH
```

`request` writes a waiting request and exits `NEEDS CONSENT` (4); it never
approves anything, and both `request` and a parked `dvc_run.py` reuse an
already-waiting request for the same repo and destination instead of writing a
duplicate. When `dvc_run.py` stops for `NEEDS CONSENT`, it files the waiting
request itself (only a waiting request, never a grant), so Telegram cards,
the desktop route, and `/consents` all see it right away. Both `request` and a
parked `dvc_run.py` print one short waiting block naming the repo, reviewer
model, and exact terminal `grant` command, adding "Tap Approve in Telegram, or"
only when a `card_sent` event is actually recorded for that request. Hermes's own bot sends one card covering
the waiting repos, with **Approve all**, **Review each** and **Deny**. Only a
sender the gateway's allowed-user list admits can tap a button, and the handler
re-checks the same allowlist and the home chat before changing any file.
**Review each** sends one card per repo with the full terms and its own
Approve/Deny buttons. A card that is approved shows a **Revoke `<repo>`**
button.

Type `/consents` in a Hermes chat to list active approvals, revoke by id
(`/consents revoke <id>`), or — when requests are waiting — see the full terms
one repo at a time and choose **Approve / Deny / Not now** through Hermes's
interactive choice picker (`ctx.ask_choice`). If the chat started in Telegram,
approve it in Telegram, or start a new Hermes chat and type `/consents` there.
No typed argument such as `/consents approve` can ever approve, and if the
picker is unavailable it changes nothing and prints the terminal command.

The standalone local desktop page (`python scripts/dvc_consent_desktop.py`)
opens a 127.0.0.1-only page with no bot and no token, using the same checks;
**Approve all** covers only the requests and terms shown on that rendered page,
and later arrivals wait for a refresh.

**Optional Hermes Desktop notifier.** The package also ships an opt-in Hermes
Desktop notifier (`desktop/plugin.js`) backed by a strictly read-only route
(`GET /api/plugins/disciplined-vibe-coding/requests` — no route can approve,
deny, or revoke). **It is off by default (`defaultEnabled: false`) until you
turn it on.** To enable it in Hermes Desktop, switch **Disciplined Vibe
Coding** on under **Hermes Market → Plugins** (redesign) or **Capabilities →
Plugins** (classic) — click **Rescan** or restart Hermes Desktop if it does not
appear right away after installing or updating. When enabled, it stays quiet
while nothing is waiting and notifies once per new request (`ctx.os.notify`
when Hermes is in the background, `host.notify` when Hermes is in front).
Notifications read "Click to review, or type /consents in a Hermes chat."
**Windows OS notifications have no action buttons**; click the notification
body (or **Open `/consents`** on the in-app toast) to open the `/consents`
prompt in your focused chat. If `/consents` cannot open in a chat that started
in Telegram, approve it in Telegram or start a new Hermes chat and type
`/consents` there. The plugin also registers a **Settings → Plugins** page
titled **Disciplined Vibe Coding** showing **Approving DVC jobs** guidance and
a **Review waiting approvals** button that opens `/consents`; the page never
approves, denies, or revokes anything.

No bot token is stored in this pack: phone cards use Hermes's own gateway bot.
If Hermes lacks the internals the adapter needs, it logs an error, `request`
reports that phone approval is not available, and the terminal `grant` command
still works. Like `grant`, these paths stop accidents, not a determined agent.

**What is sent,** with every review:

- the locked spec, `spec.lock`, the plan and `build-log.txt` (the build command
  and what it printed);
- the text files the build created or changed, at most 50 files of 100 KB each,
  and a list of their names. Binary files are listed by name and size only.
- with `--since REF`, tracked files that differ from REF, committed or not;
- with `--include GLOB`, new files git does not track, only when a pattern you
  approved with `--allow` matches the file.

If there is no code to review, the run stops before any model call as `NO CODE`
(exit 6). That is not a pass and not a failure: it does not block a rerun, and it
prints the exact command, with `--since REF` or an approved `--include GLOB` when
one applies, that an agent can rerun without a person. With no approved `--allow`
pattern, new files stay out and the run says to approve a pattern first instead
of suggesting `--include`. A file a review rejected stays in the review set
until a later review passes. Files you asked for but did not approve, and files
withheld as secret-like, are named in the local report; if any code was withheld
or left out, the run ends `PARTLY REVIEWED` (exit 9).

**Where it goes.** In Hermes, to the model set in `auxiliary.dvc_reviewer`, or
your profile's own model if that is unset. With the slot unset, that main model
is part of the approval. If the reviewer model fails, Hermes may send the same
files to your profile's own model or another fallback you have set up; DVC
cannot turn that off, and each run prints the model that answered. Changing only
`fallback_providers` does not ask you again. Outside Hermes, to the service at
`DVC_GOLDFISH_BASE_URL` (Google's Gemini by default); the direct route is never
chosen silently, it needs `DVC_GOLDFISH_API_KEY` or `DVC_GOLDFISH_BASE_URL`. A
plain clone can use a named profile's reviewer with `--hermes-profile PATH`. If
no route is set, the run stops before Build and prints the exact command that
works.

**What is never sent:**

- files the build did not create or change, unless named by `--since` or
  `--include` and covered by an approved `--allow` pattern, and always except
  these next two rules;
- files your git ignore rules cover (when git is installed and the folder is a
  repository), and anything in `.git`, `node_modules`, `venv` or `.venv`;
- files in a nested folder with its own `.git` file or folder, such as another
  worker's worktree under `.claude/worktrees/*`;
- files named `.env*`, `*.pem`, `*.key`, `id_rsa*`, `*.pfx`, `.npmrc`,
  `.netrc`, `credentials*` or `*.kdbx`;
- any file whose text looks like a secret, such as a private key, an access key
  or a token.

A symlink or hardlink among the build's changes stops the run; it is never
followed. **Spotting secrets is a tripwire, not a guarantee.** It knows a few
common shapes and will miss others, so do not approve a repo whose build writes
secrets you could not stand to send.

**One run per folder.** A second run started in the same folder exits at once as
`BUSY` (exit 8), not failed, and says to use its own worktree. Separate git
worktrees run in parallel, each seeing only its own files. Approvals, history and
parked work resolve to your real home folder even if a program changes `HOME`.

**You are asked again** only if the destination changes: the Hermes profile, the
reviewer model or its fallback chain, the main model when the reviewer slot is
unset, or outside Hermes the address or model. To see or take back approvals:

```bash
python scripts/dvc_consent.py list
python scripts/dvc_consent.py revoke --workdir PATH
```

Each send is logged in `~/.dvc/consent/log` with the file names and hashes.

In Hermes, the reviewer is started without your shell's environment variables,
so its provider key must be in the profile's `.env` or saved by `hermes auth`.

## What it won't do

It won't call something finished just because nothing crashed. It won't
skip the planning step on work that matters. It won't touch live money or
public-facing systems without a rollback plan and a second pair of eyes.
On small, low-risk jobs it stays light; the heavier checks appear when the
stakes do.

## More in this suite

Four public MIT projects, each usable on its own:

| Project | What it gives you |
|---|---|
| [storm-fusion-research-pipeline](https://github.com/bmtrnavsky/storm-fusion-research-pipeline) | Multi-model research panel: seats retrieve and cite, a verifier checks every quote, a human holds the gates. |
| [spec-driven-data-analysis](https://github.com/bmtrnavsky/spec-driven-data-analysis) | Data analysis that shows its work: the question is locked before the data opens, evidence is append-only, a fresh reviewer checks it. |
| [scire-sensus](https://github.com/bmtrnavsky/scire-sensus) | Personal knowledge RAG on Postgres/pgvector: hybrid search where every hit carries its file path and page. |
| [deepseek-whale](https://github.com/bmtrnavsky/deepseek-whale) | DeepSeek peak/off-peak pricing in the Hermes desktop titlebar, so you never pay full price by accident. |

## Built by

Disciplined Vibe Coding was built by [Brad Trnavsky](https://bradtrnavsky.com), an operations leader and solutions architect who designs AI systems that hold up in real operations. The [project page on bradtrnavsky.com](https://bradtrnavsky.com/projects/disciplined-vibe-coding/) tells the story behind it, including how it evolved and why each design choice was made, and the rest of my open-source work is on the [Projects page](https://bradtrnavsky.com/projects/).

## License

MIT for everything original to this pack. The thirteen skills draw on
several MIT-licensed sources, and the elephant/goldfish framing is adapted
from Google's Elephant-Goldfish Model (Apache-2.0). See `ATTRIBUTIONS.md`
for lineage and `SOURCE-LICENSES.md` for the full license text and
copyright line of every upstream project. Those notices travel with this
pack per their license terms; keep them if you fork or redistribute.
