"""Read-only HTTP routes exposing waiting DVC approval requests for Hermes Desktop.

Strictly read-only: no route in this module may approve, deny, revoke, or mutate
any consent request or grant. Humans approve through Telegram, the terminal
grant command, or the interactive `/consents` picker.
"""

import sys
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import dvc_consent  # noqa: E402


def _safe_request_item(request):
    """Project one pending consent request to read-only display metadata."""
    return {
        "id": str(request["id"]),
        "created": int(request.get("created") or 0),
        "repo": str(request.get("repo") or ""),
        "reviewer": dvc_consent.reviewer_model_text(
            request.get("destination"), show_profile_default=False),
        "allow": list(request.get("allow") or []),
    }


def list_waiting_requests():
    """Return safe read-only metadata for every currently waiting request."""
    return [_safe_request_item(item) for item in dvc_consent.open_requests()]


def build_router():
    """Build a FastAPI router exposing only read-only GET endpoints."""
    from fastapi import APIRouter

    router = APIRouter()

    @router.get("/requests")
    def get_waiting_requests():
        """List waiting DVC approval requests with no mutation capability."""
        return {"requests": list_waiting_requests()}

    return router
