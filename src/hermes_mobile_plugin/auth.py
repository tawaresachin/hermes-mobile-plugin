"""Centralized authentication for hermes-mobile-plugin routes.

All `/api/mobile/*` and `/api/audio/*` routes that require the gateway's
Bearer API key should use the `require_key` decorator from this module
to ensure consistent auth behavior and prevent auth drift.

Usage:
    from hermes_mobile_plugin.auth import require_key, _authorized, _unauthorized

    @require_key
    async def my_route(request: web.Request) -> web.Response:
        ...
"""

from __future__ import annotations

import functools
import hmac
import logging
import time
from typing import Any, Optional

from aiohttp import web

from .config import load_hermes_config

logger = logging.getLogger(__name__)

_expected_key_cache: tuple[float, Optional[str]] = (0.0, None)
_KEY_CACHE_TTL_SECONDS = 60.0


def _expected_key(app: Optional[Any] = None) -> Optional[str]:
    """The Bearer key the gateway itself enforces.

    Live adapter FIRST: api_server resolves its key as config extra.key ->
    profile-scoped secret -> env (api_server.py `_expected_api_key`, which is
    also profile-aware under multiplex). The old config+env-only chain
    missed a scoped key and silently ran every gated route keyless — that
    fail-open drift is what adapter-first eliminates. The config chain below
    remains only for standalone use with no adapter mounted (CLI/tests).
    """
    if app is not None:
        adapter = app.get("api_server_adapter")
        if adapter is not None:
            return adapter._expected_api_key() or None
    global _expected_key_cache
    now = time.monotonic()
    stamp, value = _expected_key_cache
    if now - stamp < _KEY_CACHE_TTL_SECONDS:
        return value
    cfg = load_hermes_config()
    key: Optional[str] = (
        cfg.get("platforms", {}).get("api_server", {}).get("extra", {}).get("key")
        or None
    )
    if not key:
        # api_server resolves its own key as extra.key OR $API_SERVER_KEY
        # (gateway/platforms/api_server.py). Without this fallback a
        # env-keyed deployment would leave these routes keyless while the
        # rest of the gateway enforces Bearer auth.
        import os
        key = os.environ.get("API_SERVER_KEY") or None
    _expected_key_cache = (now, key)
    return key


def _get_allow_keyless(config: Optional[dict] = None) -> bool:
    """Check if keyless gateway is explicitly allowed via plugin config."""
    if config is None:
        config = load_hermes_config()
    return bool(config.get("plugins", {}).get("hermes-mobile-plugin", {}).get("allow_keyless", False))


def _verify_device_token(token: str) -> bool:
    """Check if a device token is valid. Used for M3 device-based auth."""
    from .device_tokens import verify_device_token

    device_id = verify_device_token(token)
    return device_id is not None


def _authorized(request: web.Request) -> bool:
    """True when the request carries an authorized token (API key or device token).

    M2/M3: Supports both gateway API key and per-device tokens.
    - Gateway API key: Traditional auth for backward compatibility
    - Device token: M3 per-device auth for mobile app routes

    Returns True if either authentication method is valid.
    """
    header = request.headers.get("Authorization", "")

    # No Authorization header: check if keyless is allowed (M2)
    if not header:
        try:
            expected = _expected_key(request.app)
        except Exception as exc:  # noqa: BLE001
            logger.warning("hermes-mobile-plugin: API key unresolved; refusing request: %s", exc)
            return False
        if not expected:
            # Empty key: deny by default, allow only when opt-in is set
            config = request.app.get("config") if hasattr(request.app, "get") else None
            if not config:
                try:
                    config = load_hermes_config()
                except Exception:  # noqa: BLE001
                    config = {}
            if _get_allow_keyless(config):
                logger.warning(
                    "hermes-mobile-plugin: allow_keyless enabled; accepting keyless request"
                )
                return True
            logger.debug("hermes-mobile-plugin: empty API key; refusing request")
            return False
        # Has expected key but no header - deny
        return False

    if not header.startswith("Bearer "):
        return False

    token = header[len("Bearer "):].strip()

    # M3: First try device token verification
    if _verify_device_token(token):
        logger.debug("hermes-mobile-plugin: device token authorized")
        return True

    # M2: Fall back to gateway API key
    try:
        expected = _expected_key(request.app)
    except Exception as exc:  # noqa: BLE001 — an unresolved key must never mean "open"
        logger.warning("hermes-mobile-plugin: API key unresolved; refusing request: %s", exc)
        return False
    if not expected:
        # Empty key: deny by default, allow only when opt-in is set
        config = request.app.get("config") if hasattr(request.app, "get") else None
        if not config:
            try:
                config = load_hermes_config()
            except Exception:  # noqa: BLE001
                config = {}
        if _get_allow_keyless(config):
            logger.warning(
                "hermes-mobile-plugin: allow_keyless enabled; accepting keyless request"
            )
            return True
        logger.debug("hermes-mobile-plugin: empty API key; refusing request")
        return False

    if hmac.compare_digest(token, expected):
        logger.debug("hermes-mobile-plugin: API key authorized")
        return True

    return False


def _unauthorized() -> web.Response:
    return web.json_response(
        {"ok": False, "error": "unauthorized"},
        status=401,
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_key(handler: Any) -> Any:
    """Guard a route with the gateway Bearer key.

    This decorator should be used on all route handlers that require
    authentication. Routes that must stay open (like /api/audio/health
    for capability detection) should NOT use this decorator.

    Usage:
        @require_key
        async def my_route(request: web.Request) -> web.Response:
            return web.json_response({"ok": True})
    """

    @functools.wraps(handler)
    async def _wrapped(request: web.Request) -> web.Response:
        if not _authorized(request):
            return _unauthorized()
        return await handler(request)

    return _wrapped


require_key_strict = require_key


__all__ = [
    "require_key",
    "require_key_strict",
    "_authorized",
    "_unauthorized",
    "_expected_key",
    "_get_allow_keyless",
    "_verify_device_token",
]