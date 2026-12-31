"""Hermes dashboard/desktop backend entry exporting DVC's read-only router."""

import sys
from pathlib import Path

_PLUGIN_ROOT = str(Path(__file__).resolve().parent.parent)
if _PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, _PLUGIN_ROOT)

from dvc_desktop_routes import build_router  # noqa: E402

router = build_router()
