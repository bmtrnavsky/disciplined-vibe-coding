"""disciplined-vibe-coding plugin — bundles the Define/Plan/Teardown/Build/Verify skills.

Skills live in ``skills/*/SKILL.md`` and the pipeline orchestrator lives in
``plugins/disciplined-vibe-coding/SKILL.md``; both are registered namespaced
as ``disciplined-vibe-coding:<skill>``, loaded via ``skill_view``.

The plugin also gives Hermes a reviewer model slot and the ``hermes dvc-review``
command. Hermes makes the model call and holds the keys; no key is ever here.
"""

import json
import logging
import sys
import time
from pathlib import Path

REVIEWER_TASK = "dvc_reviewer"  # settings: auxiliary.dvc_reviewer


def _register_reviewer(ctx):
    """Add the model slot and the command that scripts/dvc_goldfish.py runs."""
    ctx.register_auxiliary_task(
        REVIEWER_TASK, display_name="DVC reviewer",
        description="Blind review of each disciplined-vibe-coding build",
        defaults={"timeout": 120})

    def review(_args):
        """One review: {"system", "user"} on stdin, one JSON line on stdout."""
        try:
            request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
            reply = ctx.llm.complete(
                [{"role": "system", "content": request["system"]},
                 {"role": "user", "content": request["user"]}],
                task=REVIEWER_TASK, temperature=0, purpose="dvc review")
            answer = {"text": reply.text, "model": f"{reply.provider}/{reply.model}",
                      "tokens_in": reply.usage.input_tokens,
                      "tokens_out": reply.usage.output_tokens}
        except Exception as exc:  # only its type: the text could quote a key
            answer = {"error": type(exc).__name__}
        # ASCII only, so that no Windows code page can garble it.
        print("DVC-REVIEW " + json.dumps(answer), flush=True)
        return 1 if "error" in answer else 0

    ctx.register_cli_command(
        "dvc-review", "Send one disciplined-vibe-coding review to its model",
        lambda parser: None, review)


def register(ctx):
    """Plugin host entry point: register every skill, then the pipeline skill."""
    skills_dir = Path(__file__).parent / "skills"
    if skills_dir.is_dir():
        for child in sorted(skills_dir.iterdir()):
            skill_md = child / "SKILL.md"
            if child.is_dir() and skill_md.is_file():
                ctx.register_skill(child.name, skill_md)
    pipeline_md = (
        Path(__file__).parent
        / "plugins"
        / "disciplined-vibe-coding"
        / "SKILL.md"
    )
    if pipeline_md.is_file():
        ctx.register_skill("disciplined-vibe-coding", pipeline_md)
    # An older Hermes has no model slots for plugins; the skills still work.
    if hasattr(ctx, "register_auxiliary_task"):
        _register_reviewer(ctx)
    _register_consent_cards(ctx)


def _register_consent_cards(ctx):
    """Attach phone approval cards when this Hermes exposes the host internals."""
    try:
        from .dvc_consent_cards import register_consent_cards
    except Exception as exc:  # an older Hermes without the SDK, or a broken install
        logging.getLogger("gateway.dvc_consent_cards").error(
            "DVC consent cards unavailable: %s; terminal grant still works", type(exc).__name__)
        _write_consent_status(exc)
        return
    try:
        register_consent_cards(ctx)
    except Exception as exc:
        logging.getLogger("gateway.dvc_consent_cards").error(
            "DVC consent cards failed to register: %s; terminal grant still works",
            type(exc).__name__)
        _write_consent_status(exc)


def _write_consent_status(exc):
    """Record unavailable consent-card status for ``exc``; ignore write errors."""
    try:
        scripts = str(Path(__file__).resolve().parent / "scripts")
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import dvc_consent
        dvc_consent._atomic_json(dvc_consent.consent_dir() / "adapter-status.json",
            {"available": False, "reason": type(exc).__name__ + ": " + str(exc),
             "boot_id": "", "chat_id": "", "updated": int(time.time())})
    except Exception:
        pass
