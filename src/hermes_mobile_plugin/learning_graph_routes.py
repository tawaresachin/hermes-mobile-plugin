"""Read-only mobile access to the host's learning / memory graph.

The graph itself belongs to hermes-agent (``agent.learning_graph`` and the
desktop ``/api/learning/graph`` route). This proxy exists only because the
mobile API server does not mount the desktop web router. It never rebuilds
graph logic locally and exposes no mutation routes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from .audio_routes import _json_response
from .auth import require_key
from .capabilities_routes import _profile_root, _request_profile

# Alias for consistency with other routes
require_key_strict = require_key

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 30


async def _build_graph(profile: str | None) -> dict[str, Any]:
    """Call the host builder inside the requested profile's config scope."""
    try:
        from agent.learning_graph import build_learning_graph
        from hermes_cli.web_routers._common import config_scoped_to_thread
    except Exception as exc:  # noqa: BLE001 - unsupported host is reported, not faked
        raise RuntimeError("learning graph is unavailable on this host") from exc
    return await asyncio.wait_for(
        config_scoped_to_thread(profile, build_learning_graph),
        timeout=_TIMEOUT_SECONDS,
    )


@require_key_strict
async def _learning_graph_route(request: web.Request) -> web.Response:
    profile = _request_profile(request)
    try:
        if profile:
            _profile_root(profile)  # validate before touching graph state
        graph = await _build_graph(profile)
    except ValueError as exc:
        return _json_response({"ok": False, "error": str(exc)}, status=400)
    except Exception as exc:  # noqa: BLE001 - never invent an empty graph
        logger.warning("[hermes-mobile-plugin] learning graph unavailable: %s", exc)
        return _json_response(
            {"ok": False, "error": "Learning graph is unavailable on this host"},
            status=503,
        )
    return _json_response({"ok": True, **graph})


def register(native_app: web.Application) -> None:
    native_app.router.add_get("/api/mobile/learning/graph", _learning_graph_route)
    logger.info("[hermes-mobile-plugin] learning graph route registered")
