# A coding agent for non-engineers and vibe coders

![Terminal demo: the spec-lock gate blocks the edit, then Verify passes](docs/terminal-demo.gif)

![Disciplined Vibe Coding](docs/social-preview.png)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Hermes Plugin](https://img.shields.io/badge/Hermes-Plugin-teal.svg)](https://hermes-agent.nousresearch.com/docs)
[![Version](https://img.shields.io/badge/version-0.4.0-orange.svg)](plugins/disciplined-vibe-coding/CHANGELOG.md)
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

What the loop refuses is covered by `tests/dvc_behavioural.py` (198/198
green; run it with `python tests/dvc_behavioural.py`): no building before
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

**Hermes:** run this, then restart Hermes. The same command updates an older
copy. For one profile only, put `-p NAME` right after `hermes`.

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
each build. That model starts fresh, with no memory of the work. It receives the
agreed spec, the plan and the build's text output.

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
