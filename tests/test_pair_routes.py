"""Round 15 — live pairing page (GET /pair) must be loopback-only.

The page embeds the gateway API key, so it may only ever be served to a
loopback caller; anything else gets a short 403 and the key is never
rendered. The page content must come from the current reachable address
(never a stopped Tailscale address).
"""

from __future__ import annotations

from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from hermes_mobile_plugin import pair_routes
from hermes_mobile_plugin.qr_generator import render_pairing_html


class _Adapter:
    def __init__(self, key: str = "test-key") -> None:
        self.key = key

    def _expected_api_key(self) -> str:
        return self.key


async def _client() -> TestClient:
    app = web.Application()
    app["api_server_adapter"] = _Adapter()
    pair_routes.register(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def _mocked_request(remote: str, headers: dict | None = None):
    transport = mock.Mock()
    transport.get_extra_info.return_value = (remote, 51000)
    protocol = mock.Mock()
    protocol.peername = (remote, 51000)
    protocol.sockname = ("127.0.0.1", 9000)
    protocol.ssl_context = None
    return make_mocked_request("GET", "/pair", headers=headers, protocol=protocol)


def test_host_is_loopback() -> None:
    assert pair_routes._host_is_loopback("localhost") is True
    assert pair_routes._host_is_loopback("127.0.0.1") is True
    assert pair_routes._host_is_loopback("127.0.0.1:8080") is True
    assert pair_routes._host_is_loopback("::1") is True
    assert pair_routes._host_is_loopback("[::1]") is True  # bracketed IPv6
    assert pair_routes._host_is_loopback("[::1]:8080") is True  # bracketed IPv6 with port
    assert pair_routes._host_is_loopback("192.168.1.3") is False
    assert pair_routes._host_is_loopback("example.com") is False
    assert pair_routes._host_is_loopback("") is False


def test_has_proxy_headers() -> None:
    assert pair_routes._has_proxy_headers({"Host": "localhost"}) is False
    assert pair_routes._has_proxy_headers({"X-Forwarded-For": "1.2.3.4"}) is True
    assert pair_routes._has_proxy_headers({"Tailscale-User-Name": "user"}) is True
    assert pair_routes._has_proxy_headers({"Via": "1.1 proxy"}) is True


@pytest.mark.asyncio
async def test_pair_route_denies_non_loopback_host(monkeypatch) -> None:
    """A non-loopback Host header gets a 403."""
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None: "<html>KEY</html>")

    # Mock request with loopback remote but non-loopback Host header
    req = _mocked_request("127.0.0.1", headers={"Host": "example.com"})

    response = await pair_routes._pair_route(req)
    assert response.status == 403
    assert "KEY" not in response.body.decode()


@pytest.mark.asyncio
async def test_pair_route_denies_proxy_headers(monkeypatch) -> None:
    """Requests with proxy headers get a 403."""
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None: "<html>KEY</html>")

    # Mock request with loopback remote and loopback Host, but with proxy headers
    req = _mocked_request("127.0.0.1", headers={"Host": "localhost", "X-Forwarded-For": "1.2.3.4"})

    response = await pair_routes._pair_route(req)
    assert response.status == 403
    assert "KEY" not in response.body.decode()



@pytest.mark.asyncio
async def test_pair_route_renders_for_loopback_client(monkeypatch) -> None:
    """Loopback callers get the live page (200, text/html)."""
    html = "<html><body>primary http://192.168.1.3:8642</body></html>"
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None: html)

    client = await _client()
    try:
        resp = await client.get("/pair")
        assert resp.status == 200
        assert resp.content_type.startswith("text/html")
        assert (await resp.text()) == html
        assert (await resp.text()).count("192.168.1.3:8642") == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_pair_route_denies_non_loopback_client(monkeypatch) -> None:
    """A LAN caller gets a short 403 and never the key-bearing page."""
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None: "<html>KEY</html>")

    response = await pair_routes._pair_route(_mocked_request("192.168.1.3"))
    assert response.status == 403
    body = response.body.decode()
    assert "host machine" in body.lower()
    assert "KEY" not in body


@pytest.mark.asyncio
async def test_pair_route_allows_loopback_mocked_client(monkeypatch) -> None:
    """The loopback allow-path itself is the IP-parse loopback test."""
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None: "<html>ok</html>")

    response = await pair_routes._pair_route(_mocked_request("127.0.0.1", headers={"Host": "localhost"}))
    assert response.status == 200
    assert response.body.decode() == "<html>ok</html>"


@pytest.mark.asyncio
async def test_pair_route_allows_bracketed_ipv6_host(monkeypatch) -> None:
    """Bracketed IPv6 loopback Host header [::1] should be accepted."""
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None: "<html>ok</html>")

    response = await pair_routes._pair_route(_mocked_request("127.0.0.1", headers={"Host": "[::1]"}))
    assert response.status == 200
    assert response.body.decode() == "<html>ok</html>"


def test_pair_page_renders_current_primary_and_no_dead_address(monkeypatch) -> None:
    """The rendered page carries the current primary URL and never a stopped
    Tailscale address."""
    from hermes_mobile_plugin import qr_generator

    monkeypatch.setattr(
        qr_generator,
        "get_ip_candidates",
        lambda: [{"ip": "192.168.1.3", "kind": "lan", "label": "Same Wi-Fi"}],
    )
    monkeypatch.setattr(qr_generator, "is_tailscale_running", lambda: False)

    html = render_pairing_html(
        {
            "platforms": {"api_server": {"extra": {"key": "test-api-key-12345", "port": 8642}}},
            "compression": {"enabled": True},
        }
    )
    assert "http://192.168.1.3:8642" in html
    assert "100." not in html
    assert "192.168.1.3" in html


# ─── M3 Device Token Route Tests ────────────────────────────────────────


@pytest.mark.asyncio
async def test_generate_pair_code_returns_code(monkeypatch) -> None:
    """Generating a pair code returns a valid code."""
    # Clear any existing pair codes
    from hermes_mobile_plugin import device_tokens
    device_tokens._pair_codes.clear()

    req = mock.Mock()
    req.query = {}

    response = await pair_routes._generate_pair_code_route(req)
    assert response.status == 200
    import json
    data = json.loads(response.body.decode())
    assert data["ok"] is True
    assert "pair_code" in data
    assert data["ttl_seconds"] == 300

    device_tokens._pair_codes.clear()


@pytest.mark.asyncio
async def test_claim_route_claims_code_and_returns_token(monkeypatch) -> None:
    """Claiming a valid code returns device token."""
    from hermes_mobile_plugin import device_tokens
    device_tokens._pair_codes.clear()

    # Generate a code first
    code = device_tokens.create_pair_code()

    # Mock request body
    req = mock.Mock()
    req.json = mock.AsyncMock(return_value={"pair_code": code, "device_name": "TestPhone"})

    response = await pair_routes._claim_route(req)
    assert response.status == 200
    import json
    data = json.loads(response.body.decode())
    assert data["ok"] is True
    assert "device_id" in data
    assert "device_token" in data
    assert len(data["device_id"]) == 16
    assert len(data["device_token"]) > 30

    device_tokens._pair_codes.clear()
    # Clean up created device file
    if device_tokens.DEVICES_PATH.exists():
        device_tokens.DEVICES_PATH.unlink()


@pytest.mark.asyncio
async def test_devices_route_requires_auth(monkeypatch) -> None:
    """Devices list endpoint requires authentication."""
    from hermes_mobile_plugin import device_tokens
    device_tokens._pair_codes.clear()

    # Request without auth header
    req = mock.Mock()
    req.headers = {}
    req.app = {}

    response = await pair_routes._devices_route(req)
    assert response.status == 401


@pytest.mark.asyncio
async def test_device_revoke_route_requires_auth(monkeypatch) -> None:
    """Device revoke endpoint requires authentication."""
    from hermes_mobile_plugin import device_tokens
    device_tokens._pair_codes.clear()

    req = mock.Mock()
    req.headers = {}
    req.app = {}
    req.match_info = {"device_id": "test1234567890ab"}

    response = await pair_routes._device_revoke_route(req)
    assert response.status == 401
