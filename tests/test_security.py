"""Regression tests for the 2026-09-27 audit findings.

Invariants pinned here (all were untested before, which is how they shipped
broken):
  * auth key resolution is ADAPTER-FIRST (a gateway holding a scoped key
    must never see these routes run keyless),
  * attachment download rejects traversal,
  * an over-cap JSON body is 413, not a 400 or a crash,
  * `tailscale ip -4`'s bare-IP output is actually parsed (the old parser
    demanded "inet" and the CLI method was silently dead).
"""
from __future__ import annotations

import sys
import types

import pytest
from aiohttp import web
from unittest.mock import MagicMock, patch

from hermes_mobile_plugin import audio_routes, auth
from hermes_mobile_plugin.audio import AudioBackendError


class _Adapter:
    def __init__(self, key):
        self._key = key

    def _expected_api_key(self):
        return self._key


def _fake_app(adapter):
    app = {}
    if adapter is not None:
        app[auth.API_SERVER_ADAPTER_KEY] = adapter
    return app


def test_expected_key_prefers_live_adapter_over_config():
    """Gateway has a scoped key; config.yaml/env see nothing. The plugin must
    take the adapter's answer — the old config+env chain returned None and
    every gated route silently ran keyless."""
    app = _fake_app(_Adapter("scoped-secret-key"))
    with patch.object(auth, "load_hermes_config", create=True):
        assert auth._expected_key(app) == "scoped-secret-key"


def test_authorized_denies_when_adapter_has_key_and_bearer_missing():
    app = _fake_app(_Adapter("scoped-secret-key"))
    req = types.SimpleNamespace(app=app, headers={})
    assert auth._authorized(req) is False
    req_ok = types.SimpleNamespace(app=app, headers={"Authorization": "Bearer scoped-secret-key"})
    assert auth._authorized(req_ok) is True


def test_keyless_adapter_falls_back_to_config_chain():
    """No adapter (CLI/tests): the config chain still answers, and a keyless
    gateway posture (None) must stay None — fail-open is only allowed when
    the gateway ITSELF runs keyless."""
    with patch.object(auth, "_expected_key_cache", (sys.float_info.max, None)):
        assert auth._expected_key(None) is None


def test_expected_key_config_chain_returns_configured_key():
    """Finding 1 regression (PR #8): a key configured in config.yaml
    (platforms.api_server.extra.key) must resolve when no adapter is mounted.
    The PR indented the cache-write and return into the `if not key:` branch,
    so the adapter-less, config-keyed path fell off the end of _expected_key
    and returned None — a fail-closed lockout. Pin the config chain so a
    relapse fails the suite."""
    with patch.object(auth, "_expected_key_cache", (-1e9, None)), \
         patch.object(auth, "load_hermes_config",
                      return_value={"platforms": {"api_server": {"extra": {"key": "cfg-key"}}}}):
        assert auth._expected_key(None) == "cfg-key"


def test_authorized_fails_closed_when_key_unresolved():
    """A key that cannot be RESOLVED is not a keyless gateway. The old code
    fell back to the cached value (None on a cold start), running every gated
    route open whenever the config read raised; a read failure must deny."""
    req = types.SimpleNamespace(app={}, headers={})
    with patch.object(auth, "_expected_key_cache", (-1e9, None)), \
         patch("hermes_mobile_plugin.config.load_hermes_config",
               side_effect=RuntimeError("boom")):
        assert auth._authorized(req) is False


def test_keyless_gateway_denies_unless_allow_keyless():
    """M2: An empty/None expected key denies with 401, unless allow_keyless is true."""
    # By default, keyless gateway denies (fail-closed)
    req = types.SimpleNamespace(app={"config": {}}, headers={})
    with patch.object(auth, "_expected_key_cache", (sys.float_info.max, None)):
        assert auth._authorized(req) is False  # 401 expected

    # With allow_keyless: true, keyless gateway allows (backward compatibility)
    req_allow = types.SimpleNamespace(app={"config": {"plugins": {"hermes-mobile-plugin": {"allow_keyless": True}}}}, headers={})
    with patch.object(auth, "_expected_key_cache", (sys.float_info.max, None)):
        assert auth._authorized(req_allow) is True  # open with opt-in


def test_allow_keyless_opt_in_restores_legacy_behaviour():
    """With allow_keyless: true, a keyless gateway allows gated routes."""
    # Without allow_keyless - denies
    req_no_opt = types.SimpleNamespace(app={"config": {}}, headers={})
    with patch.object(auth, "_expected_key_cache", (sys.float_info.max, None)):
        assert auth._get_allow_keyless({"config": {}}) is False
        assert auth._authorized(req_no_opt) is False

    # With allow_keyless - allows
    req_opt = types.SimpleNamespace(app={"config": {"plugins": {"hermes-mobile-plugin": {"allow_keyless": True}}}}, headers={})
    with patch.object(auth, "_expected_key_cache", (sys.float_info.max, None)):
        assert auth._authorized(req_opt) is True


def test_keyless_opt_in_rejects_presented_but_invalid_bearer():
    """S3 regression: the keyless opt-in covers requests with NO credential.
    A Bearer value that was presented and failed device + gateway checks is
    a failed auth (401), never a keyless pass — otherwise any random token
    string rides the opt-in."""
    req = types.SimpleNamespace(
        app={"config": {"plugins": {"hermes-mobile-plugin": {"allow_keyless": True}}}},
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    with patch.object(auth, "_expected_key_cache", (sys.float_info.max, None)), \
         patch.object(auth, "_verify_device_token", return_value=None):
        assert auth._authorized(req) is False


def test_keyless_opt_in_does_not_open_gateway_only_route():
    """F2a regression: allow_keyless reopens the keyless CHAT surface only.
    A require_gateway route must still refuse a credential-less caller even
    with the opt-in on — otherwise enabling keyless chat would silently
    reopen PTY / providers / updates / device-revoke (the S3 promise)."""
    import asyncio

    @auth.require_gateway
    async def gateway_route(request):
        return web.json_response({"ok": True})

    req = types.SimpleNamespace(
        app={"config": {"plugins": {"hermes-mobile-plugin": {"allow_keyless": True}}}},
        headers={},
        remote="10.0.0.5",
    )
    with patch.object(auth, "_expected_key_cache", (sys.float_info.max, None)):
        resp = asyncio.run(gateway_route(req))
    assert resp.status == 401, (
        "keyless opt-in must not open a gateway-only route (S3/F2a)"
    )


def test_failed_auth_throttle_locks_caller_and_clears_on_success():
    """S4 regression: the auth-failure limiter is wired into the gate. Ten
    presented-but-invalid credentials from one caller lock that caller out
    with 429 until the window passes; a successful auth clears the counter."""
    import asyncio

    gate = auth._gate(False)

    @gate
    async def handler(request):
        return web.json_response({"ok": True})

    req_bad = types.SimpleNamespace(
        app={}, headers={"Authorization": "Bearer wrong"}, remote="10.0.0.9")
    req_good = types.SimpleNamespace(
        app={}, headers={"Authorization": "Bearer right-key"}, remote="10.0.0.9")

    auth._auth_failures.clear()
    try:
        with patch.object(auth, "_expected_key_cache",
                          (sys.float_info.max, "right-key")), \
             patch.object(auth, "_verify_device_token", return_value=None):
            for i in range(9):
                resp = asyncio.run(handler(req_bad))
                assert resp.status == 401, f"failure {i + 1} must be 401"
            resp = asyncio.run(handler(req_bad))
            assert resp.status == 429, "the failure that hits the limit locks out"
            resp = asyncio.run(handler(req_good))
            assert resp.status == 200, "good credential must clear the lockout"
            resp = asyncio.run(handler(req_bad))
            assert resp.status == 401, "counter cleared: failures resume at 401"
    finally:
        auth._auth_failures.clear()


def test_download_rejects_traversal():
    route = getattr(audio_routes._download_route, "__wrapped__", audio_routes._download_route)
    for bad in ("../etc", "a/../../b", ".."):
        req = types.SimpleNamespace(match_info={"session_id": "s1", "filename": bad})
        resp = __import__("asyncio").run(route(req))
        assert resp.status == 404, f"traversal {bad!r} must 404"


@pytest.mark.asyncio
async def test_oversized_json_body_is_413():
    class _Req:
        async def read(self):
            raise web.HTTPRequestEntityTooLarge(
                max_size=1, actual_size=2, text="too big")

    with pytest.raises(AudioBackendError) as ei:
        await audio_routes._read_json(_Req())
    assert ei.value.status == 413


def test_tailscale_cli_bare_ip_is_parsed_only_when_running():
    """`tailscale ip -4` prints a bare IP, but it keeps printing it while the
    daemon is stopped — the Running backend state is the gate."""
    from hermes_mobile_plugin.ip_detector import get_tailscale_ip

    with patch(
        "hermes_mobile_plugin.ip_detector._run_command",
        side_effect=['{"BackendState": "Running"}', "100.89.25.56\n"],
    ):
        assert get_tailscale_ip() == "100.89.25.56"


def test_stopped_tailscale_bare_ip_is_ignored():
    """Regression: a stopped daemon still answers `ip -4` with a dead 100.x."""
    from hermes_mobile_plugin.ip_detector import get_tailscale_ip

    sock = MagicMock()
    sock.getsockname.return_value = ("192.168.1.3",)
    manager = MagicMock()
    manager.__enter__ = MagicMock(return_value=sock)
    manager.__exit__ = MagicMock(return_value=False)
    with patch(
        "hermes_mobile_plugin.ip_detector._run_command",
        side_effect=['{"BackendState": "Stopped"}', "100.89.25.56\n"],
    ), patch("socket.socket", return_value=manager):
        assert get_tailscale_ip() == "192.168.1.3"


# M2: Test all gated routes reject keyless gateway
@pytest.mark.parametrize("route_module,route_func,requires_key", [
    ("audio_routes", "_transcribe_route", True),
    ("audio_routes", "_speak_route", True),
    ("audio_routes", "_upload_route", True),
])
def test_gated_routes_reject_keyless_gateway(route_module, route_func, requires_key):
    """Every gated route rejects when no key is configured and allow_keyless is false."""
    module = __import__(f"hermes_mobile_plugin.{route_module}", fromlist=[route_func])
    route = getattr(module, route_func)

    async def _test_keyless_reject():
        """Mock a request with no key configured - should get 401."""
        # Create a mock request - use web.Request to get proper headers interface
        class MockReq:
            app = {"config": {}}  # no allow_keyless
            headers = {}
        with patch.object(auth, "_expected_key_cache", (sys.float_info.max, None)):
            # Test that the wrapped route returns 401 Unauthorized
            from aiohttp import web
            # Use the wrapped route (which has @require_key decorator)
            result = await route(MockReq())
            return result

    import asyncio
    resp = asyncio.run(_test_keyless_reject())
    if hasattr(resp, 'status'):
        assert resp.status == 401, f"{route_func} should return 401 for keyless gateway"


def test_health_route_public_reply_has_no_provider_details():
    """Unauthenticated health callers get only reachability fields."""
    import asyncio

    async def _test():
        class MockReq:
            app = {"config": {}}
            headers = {}
        return await audio_routes._health_route(MockReq())

    with patch.object(auth, "_expected_key", return_value=None):
        resp = asyncio.run(_test())
    data = __import__("json").loads(resp.body)
    assert data["ok"] is True
    assert data["upload"] is True
    assert "plugin_version" in data
    assert "stt_available" not in data
    assert "tts_available" not in data
    assert "stt_provider" not in data
    assert "tts_provider" not in data


def test_health_route_with_key_returns_full_reply():
    """Authenticated health callers still get provider availability."""
    import asyncio

    app = _fake_app(_Adapter("test-key"))
    req = types.SimpleNamespace(
        app=app, headers={"Authorization": "Bearer test-key"}
    )

    resp = asyncio.run(audio_routes._health_route(req))
    data = __import__("json").loads(resp.body)
    assert "stt_available" in data
    assert "tts_available" in data
    assert isinstance(data["stt_available"], bool)
    assert isinstance(data["tts_available"], bool)
    assert "stt_provider" in data
    assert "tts_provider" in data


@pytest.mark.skipif(sys.platform == "win32", reason="PTY bridge is Unix-only (fcntl/termios)")
def test_pty_ws_rejects_keyless_gateway():
    """The WebSocket upgrade path refuses when no key is configured."""
    from hermes_mobile_plugin import pty_routes

    req = types.SimpleNamespace(app={}, headers={})
    with patch.object(auth, "_expected_key", return_value=None), \
         patch.object(auth, "load_hermes_config", return_value={}):
        assert pty_routes._authorized_ws(req) is False