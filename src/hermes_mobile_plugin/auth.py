"""Centralized authentication for hermes-mobile-plugin routes.

All `/api/mobile/*` and `/api/audio/*` routes that require the gateway's
Bearer API key should use the `require_key` decorator from this module
to ensure consistent auth behavior and prevent auth drift.

Two guards exist:
- `require_key`: gateway Bearer key OR a paired device token.
- `require_gateway`: gateway Bearer key ONLY. Privileged routes (device
  revocation, PTY shells, provider keys, updates) use it so a phone token
  can never act with gateway scope.

Usage:
from hermes_mobile_plugin.auth import require_key, require_gateway, _authorized

@require_key
async def my_route(request: web.Request) -> web.Response:
...
"""

from __future__ import annotations

import functools
import hmac
import logging
import threading
import time
from typing import Any, Optional

from aiohttp import web

from .config import load_hermes_config

logger = logging.getLogger(__name__)

# The gateway mounts its adapter on the app under this key. In-repo callers
# (tests) set it via the AppKey; the host gateway keeps the historical
# string key, so reads fall back to it. String reads on web.Application do
# not warn — only string writes do.
API_SERVER_ADAPTER_KEY = web.AppKey("api_server_adapter", Any)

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
        adapter = app.get(API_SERVER_ADAPTER_KEY)
        if adapter is None:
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


# --- failed-auth throttling (per caller) ---------------------------------
# Mirrors the pairing-claim limiter in pair_routes.py. Only PRESENTED but
# invalid credentials count; a successful auth clears the caller's counter,
# and the no-header (keyless) path never records. The limit is generous for
# a fat-fingered key on a LAN; its job is to stop a guesser from hammering
# the device-token file read and key comparison on every request.
_AUTH_FAIL_LIMIT = 10
_AUTH_FAIL_WINDOW_SECONDS = 60.0
_auth_failures: dict = {}
_auth_failures_lock = threading.Lock()


def _caller_of(request: web.Request) -> str:
    remote = getattr(request, "remote", None)
    return remote if isinstance(remote, str) and remote else "unknown"


def _auth_throttled(caller: str) -> bool:
    cutoff = time.monotonic() - _AUTH_FAIL_WINDOW_SECONDS
    with _auth_failures_lock:
        hits = _auth_failures.get(caller)
        return bool(hits) and sum(1 for t in hits if t >= cutoff) >= _AUTH_FAIL_LIMIT


def _record_auth_failure(caller: str) -> None:
    now = time.monotonic()
    cutoff = now - _AUTH_FAIL_WINDOW_SECONDS
    with _auth_failures_lock:
        for key in [k for k, hits in _auth_failures.items()
                    if not any(t >= cutoff for t in hits)]:
            del _auth_failures[key]
        _auth_failures.setdefault(caller, []).append(now)


def _clear_auth_failures(caller: str) -> None:
    with _auth_failures_lock:
        _auth_failures.pop(caller, None)


def _credential_type(request: web.Request) -> Optional[str]:
    """Which credential authorized this request: 'gateway', 'device', or
    'keyless'; None when no credential is valid.

    M3 device tokens are tried first, then the gateway Bearer key (M2).
    The keyless opt-in (allow_keyless / HERMES_ALLOW_KEYLESS) applies ONLY
    to requests with no Authorization header: a credential that was
    presented and failed verification is a failed auth, never a keyless
    pass — otherwise any Bearer value would ride the keyless opt-in.
    """
    header = request.headers.get("Authorization", "")

    # No Authorization header: keyless is the only possible acceptance.
    if not header:
        try:
            expected = _expected_key(request.app)
        except Exception as exc: # noqa: BLE001 — a missing key must fail closed; never resolve to ""
            logger.warning("hermes-mobile-plugin: API key unresolved; refusing request: %s", exc)
            return None
        if expected:
            # Gateway enforces a key; a request without one is denied.
            logger.debug("hermes-mobile-plugin: gateway key enforced; request had none")
            return None
        config = request.app.get("config") if hasattr(request.app, "get") else None
        if not config:
            try:
                config = load_hermes_config()
            except Exception: # noqa: BLE001
                config = {}
        if _get_allow_keyless(config):
            logger.warning(
                "hermes-mobile-plugin: allow_keyless enabled; accepting keyless request"
            )
            return "keyless"
        logger.debug("hermes-mobile-plugin: empty API key; refusing request")
        return None

    if not header.startswith("Bearer "):
        return None

    token = header[len("Bearer "):].strip()

    # M3: First try device token verification.
    if _verify_device_token(token):
        logger.debug("hermes-mobile-plugin: device token authorized")
        return "device"

    # M2: Fall back to gateway API key.
    try:
        expected = _expected_key(request.app)
    except Exception as exc: # noqa: BLE001 — a missing key must fail closed; never resolve to ""
        logger.warning("hermes-mobile-plugin: API key unresolved; refusing request: %s", exc)
        return None
    if expected and hmac.compare_digest(token, expected):
        logger.debug("hermes-mobile-plugin: API key authorized")
        return "gateway"

    # A presented credential that failed both checks is rejected. The
    # keyless opt-in never applies here — it covers requests with no
    # credential, not arbitrary Bearer values.
    return None


def _authorized(request: web.Request) -> bool:
    """True when the request carries an authorized credential (gateway API
    key or paired device token); keyless only via the explicit opt-in."""
    return _credential_type(request) is not None


def _gateway_authorized(request: web.Request) -> bool:
    """True only for the gateway Bearer key itself. Device tokens and the
    keyless opt-in are rejected: gateway-scoped actions (device revocation,
    PTY shells, provider keys, updates) must never run on a phone token."""
    return _credential_type(request) == "gateway"


def install_device_token_auth(adapter: Any) -> None:
    """Let the gateway's core API routes accept paired device tokens too.

    Plugin routes verify device tokens themselves, but the api_server's core
    handlers (/v1/models, /api/sessions, /v1/runs, ...) only compare against
    the single gateway key via ``adapter._check_auth``. Wrapping that method
    keeps per-device tokens (and revocation) meaningful for every phone
    request instead of forcing the app to fall back to the shared key.
    Idempotent per adapter.
    """
    if adapter is None or getattr(adapter, "_mobile_device_token_auth", False):
        return
    original = getattr(adapter, "_check_auth", None)
    if original is None or not callable(original):
        return

    def _check_auth(request: web.Request) -> Optional[web.Response]:
        result = original(request)
        if result is None:
            return None
        header = request.headers.get("Authorization", "")
        if header.startswith("Bearer "):
            token = header[len("Bearer "):].strip()
            if token and _verify_device_token(token):
                return None
        return result

    try:
        adapter._check_auth = _check_auth
        adapter._mobile_device_token_auth = True
        logger.info("hermes-mobile-plugin: enabled paired-device tokens on gateway core routes")
    except Exception as exc:  # noqa: BLE001 - patching an older adapter is best-effort
        logger.warning("hermes-mobile-plugin: could not enable device-token core auth: %s", exc)


def _unauthorized() -> web.Response:
    return web.json_response(
        {"ok": False, "error": "unauthorized"},
        status=401,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _forbidden() -> web.Response:
    """403 for an authenticated credential that lacks the route's scope
    (e.g. a device token on a gateway-only route)."""
    return web.json_response(
        {"ok": False, "error": "gateway key required"},
        status=403,
    )


def _rate_limited() -> web.Response:
    return web.json_response(
        {"ok": False, "error": "Too many failed attempts; retry later"},
        status=429,
    )


def _gate(gateway_only: bool):
    """Build a route guard around an async handler.

    Plain require_key accepts any credential _authorized() accepts.
    require_gateway (gateway_only=True) accepts ONLY the gateway Bearer
    key: device tokens get 403, everything else 401.

    Failed-auth throttling: a caller whose PRESENTED credential fails is
    counted per peer; after _AUTH_FAIL_LIMIT failures in the window the
    route answers 429 until the window passes. Successes clear the
    counter; the keyless no-header path never records.
    """

    def decorator(handler: Any) -> Any:
        @functools.wraps(handler)
        async def _wrapped(request: web.Request) -> web.Response:
            caller = _caller_of(request)
            credential = _credential_type(request)
            if credential is None:
                if request.headers.get("Authorization"):
                    _record_auth_failure(caller)
                    # Throttle only after a PRESENTED credential failed, so
                    # a caller who can present a valid key is never locked
                    # out of their own credential ("successes clear the
                    # counter" — the check must not precede resolution).
                    if _auth_throttled(caller):
                        return _rate_limited()
                return _unauthorized()
            _clear_auth_failures(caller)
            if gateway_only and credential != "gateway":
                return _forbidden() if credential == "device" else _unauthorized()
            return await handler(request)

        return _wrapped

    return decorator


def require_key(handler: Any) -> Any:
    """Guard a route with the gateway Bearer key OR a paired device token.

    This decorator should be used on all route handlers that require
    authentication. Routes that must stay open (like /api/audio/health
    for capability detection) should NOT use this decorator.

    Usage:
    @require_key
    async def my_route(request: web.Request) -> web.Response:
        return web.json_response({"ok": True})
    """
    return _gate(False)(handler)


def require_gateway(handler: Any) -> Any:
    """Guard a route with the gateway Bearer key ONLY.

    Privileged routes use this so a paired device token (or the keyless
    opt-in) can never execute gateway-scoped actions. Device tokens get
    403; unauthenticated requests get 401.
    """
    return _gate(True)(handler)


# S2: this alias used to be a silent `= require_key` in five route modules
# despite the "strict" name. It now enforces what the name promised.
require_key_strict = require_gateway


__all__ = [
    "require_key",
    "require_gateway",
    "require_key_strict",
    "API_SERVER_ADAPTER_KEY",
    "_authorized",
    "_gateway_authorized",
    "_unauthorized",
    "_expected_key",
    "_get_allow_keyless",
    "_verify_device_token",
    "install_device_token_auth",
]