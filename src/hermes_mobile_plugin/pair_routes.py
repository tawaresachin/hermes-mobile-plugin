"""Live, loopback-only pairing page served by the gateway api_server.

``GET /pair`` renders the SAME pairing HTML the CLI writes to
``qr_code.html`` — generated fresh per request from the current reachable
address (the 0.0.43 candidate/primary logic, so no dead Tailscale address).

SECURITY: the page embeds the gateway API key, so it may ONLY ever be served to
a loopback caller. Any remote address outside loopback gets a short 403 and the
key is never rendered. The key must not be served over the LAN, where a phone
(or anyone on the subnet) could read it; the phone's own IP is never the caller
of this route.

Mounted via ``ctx.register_platform_handler("api_server", _wire)`` in
``__init__.register(ctx)``.

M3: Per-device token routes:
- POST /api/mobile/pair/claim - Claim a pair code and receive device token (unauthenticated)
- GET /api/mobile/devices - List paired devices (requires auth)
- DELETE /api/mobile/devices/{device_id} - Revoke a device (requires auth)

The pairing code is only minted by the loopback-only ``GET /pair`` page.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import threading
import time
from typing import Any, Callable

from aiohttp import web

from .constants import PAIR_PATH as _PAIR_PATH
from .device_tokens import (
    create_pair_code,
    claim_pair_code,
    list_devices,
    revoke_device,
)
from .qr_generator import QRConfigError, render_pairing_html
from .auth import require_gateway

logger = logging.getLogger(__name__)


def is_loopback(remote: Any) -> bool:
    """True when the caller came in on a loopback transport address.

    ``ipaddress.ip_address(...).is_loopback`` covers 127.0.0.0/8 and ::1, so
    it covers both ``127.0.0.1`` and the IPv6 loopback without a string list.
    """
    raw = str(remote or "").strip()
    if not raw:
        return False
    try:
        return ipaddress.ip_address(raw).is_loopback
    except ValueError:
        return False


def _host_is_loopback(host: str) -> bool:
    """True if host is localhost, 127.0.0.0/8, or [::1]."""
    if not host:
        return False
    # Strip port if present (e.g., "localhost:8080" or "[::1]:8080")
    if host.startswith("["):
        # IPv6 with brackets: [::1]:port or [::1]
        end = host.find("]")
        if end != -1:
            host = host[1:end]
    elif ":" in host:
        # Could be IPv4:port, hostname:port, or raw IPv6
        # If it has more than one colon and no brackets, it's likely raw IPv6
        if host.count(":") == 1:
            # IPv4:port or hostname:port
            host, _, _ = host.rpartition(":")
    if host.lower() == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
        return addr.is_loopback
    except ValueError:
        return False


def _has_proxy_headers(headers: dict) -> bool:
    """True if request carries proxy or tunnel headers."""
    proxy_headers = [
        "Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
        "X-Real-IP", "CF-Connecting-IP", "True-Client-IP", "Via"
    ]
    for h in proxy_headers:
        if h in headers:
            return True
    for h in headers:
        if h.startswith("Tailscale-User-"):
            return True
    return False


def _render_pairing_page() -> str:
    """Render the page with a freshly minted one-time pairing code."""
    from .config import load_hermes_config

    pair_code = create_pair_code()
    return render_pairing_html(load_hermes_config(), pair_code=pair_code)


async def _pair_route(request: web.Request) -> web.Response:
    # SECURITY: loopback-only. The page embeds the API key, so a LAN caller
    # must never get it. No auth header can be obtained from a LAN client and
    # no path/param can smuggle the key to a remote peer.
    # Additional gates: Host header must be loopback, and proxy headers must be absent.
    remote = request.remote
    if not is_loopback(remote):
        logger.info(
            "Pairing page refused: non-loopback caller from %s", remote
        )
        return web.Response(
            text=(
                "The pairing page is only available on the host machine.\n"
                "Open it from the computer running the Hermes gateway."
            ),
            content_type="text/plain",
            status=403,
        )

    host = request.headers.get("Host", "")
    if not _host_is_loopback(host):
        logger.info(
            "Pairing page refused: Host header not loopback (got %s) from %s", host, remote
        )
        return web.Response(
            text=(
                "The pairing page is only available on the host machine.\n"
                "Open it from the computer running the Hermes gateway."
            ),
            content_type="text/plain",
            status=403,
        )

    if _has_proxy_headers(request.headers):
        logger.info(
            "Pairing page refused: proxy headers present from %s", remote
        )
        return web.Response(
            text=(
                "The pairing page is only available on the host machine.\n"
                "Open it from the computer running the Hermes gateway."
            ),
            content_type="text/plain",
            status=403,
        )

    html = await asyncio.to_thread(_render_pairing_page)
    return web.Response(
        text=html,
        content_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "X-Robots-Tag": "noindex",
        },
    )


# ─── Per-device token routes (M3) ────────────────────────────────────────

PAIR_CLAIM_PATH = "/api/mobile/pair/claim"
DEVICES_PATH = "/api/mobile/devices"
DEVICE_REVOKE_PATH = "/api/mobile/devices/{device_id}"

# Small per-caller claim rate limit (in-memory, per process).
_CLAIM_RATE_LIMIT = 10
_CLAIM_RATE_WINDOW_SECONDS = 60.0
_claim_attempts: dict[str, list[float]] = {}
_claim_attempts_lock = threading.Lock()


def _claim_rate_limited(caller: str) -> bool:
    now = time.monotonic()
    cutoff = now - _CLAIM_RATE_WINDOW_SECONDS
    with _claim_attempts_lock:
        for key in [k for k, hits in _claim_attempts.items() if not any(t >= cutoff for t in hits)]:
            del _claim_attempts[key]
        hits = [t for t in _claim_attempts.get(caller, []) if t >= cutoff]
        if len(hits) >= _CLAIM_RATE_LIMIT:
            _claim_attempts[caller] = hits
            return True
        hits.append(now)
        _claim_attempts[caller] = hits
        return False


async def _claim_route(request: web.Request) -> web.Response:
    """POST /api/mobile/pair/claim - Claim a pairing code and receive device token.

    Request body: {"code": "...", "device_name": "..."}
    Response: {"ok": True, "device_id": "...", "device_token": "...", "device_name": "..."}

    The pair code is single-use, expires after 5 minutes, and is the
    credential. This endpoint is unauthenticated by design.
    """
    remote = getattr(request, "remote", None)
    caller = remote if isinstance(remote, str) and remote else "unknown"
    if _claim_rate_limited(caller):
        return web.json_response(
            {"ok": False, "error": "Too many pairing attempts; retry later"},
            status=429,
        )

    try:
        body = await request.json()
    except Exception:
        return web.json_response(
            {"ok": False, "error": "Invalid JSON body"},
            status=400,
        )

    if not isinstance(body, dict):
        return web.json_response(
            {"ok": False, "error": "Invalid JSON body"},
            status=400,
        )

    pair_code = body.get("code", "")
    if not pair_code or not isinstance(pair_code, str):
        return web.json_response(
            {"ok": False, "error": "code is required"},
            status=400,
        )

    raw_name = body.get("device_name", "Hermes Device")
    device_name = (raw_name if isinstance(raw_name, str) else "Hermes Device").strip()[:128] or "Hermes Device"
    try:
        success, device_id, device_token_or_error = claim_pair_code(pair_code, device_name)
    except Exception:
        # P4: claim_pair_code raises when the devices file cannot be saved;
        # never report a failed persistence as a successful claim.
        logger.exception("hermes-mobile-plugin: pair claim failed to persist")
        return web.json_response(
            {"ok": False, "error": "Pairing could not be saved"},
            status=500,
        )
    if not success:
        return web.json_response(
            {"ok": False, "error": device_token_or_error},
            status=401,
        )

    logger.info("Device claimed: %s", device_id)
    return web.json_response({
        "ok": True,
        "device_id": device_id,
        "device_token": device_token_or_error,
        "device_name": device_name,
    })


@require_gateway
async def _devices_route(request: web.Request) -> web.Response:
    """GET /api/mobile/devices - List all paired devices.

    Gateway key only: the device list (names, last-seen times) is host
    information, not phone scope (S1).
    Response: {"ok": True, "devices": [{"id", "name", "created_at", "last_seen"}, ...]}

    Returns device info without exposing tokens or hashes.
    """
    devices = list_devices()
    return web.json_response({"ok": True, "devices": devices})


@require_gateway
async def _device_revoke_route(request: web.Request) -> web.Response:
    """DELETE /api/mobile/devices/{device_id} - Revoke a paired device.

    Gateway key ONLY (S1): revocation is a host administrative action, so a
    paired device token must never be able to revoke devices.
    Response: {"ok": True} on success, {"ok": False, "error": "..."} on failure.
    """
    device_id = request.match_info.get("device_id", "")
    if not device_id:
        return web.json_response(
            {"ok": False, "error": "device_id is required"},
            status=400,
        )

    try:
        # The devices file lives on disk: keep the event loop responsive (P1)
        # and surface persistence failures as 500 instead of claiming success
        # on a token that is still live on disk (P4).
        success = await asyncio.to_thread(revoke_device, device_id)
    except Exception:
        logger.exception("hermes-mobile-plugin: device revoke failed to persist")
        return web.json_response(
            {"ok": False, "error": "Device could not be revoked"},
            status=500,
        )
    if not success:
        return web.json_response(
            {"ok": False, "error": "Device not found"},
            status=404,
        )

    logger.info("Device revoked: %s", device_id)
    return web.json_response({"ok": True})


def register(native_app: web.Application) -> None:
    """Attach the live pairing route to the api_server's native web.Application."""
    native_app.router.add_get(_PAIR_PATH, _pair_route)
    native_app.router.add_post(PAIR_CLAIM_PATH, _claim_route)
    native_app.router.add_get(DEVICES_PATH, _devices_route)
    native_app.router.add_delete(DEVICE_REVOKE_PATH, _device_revoke_route)


__all__ = ["register", "is_loopback", "_host_is_loopback", "_has_proxy_headers"]
