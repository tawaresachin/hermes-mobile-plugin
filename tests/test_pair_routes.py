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
from hermes_mobile_plugin.auth import API_SERVER_ADAPTER_KEY
from hermes_mobile_plugin.qr_generator import render_pairing_html


class _Adapter:
    def __init__(self, key: str = "test-key") -> None:
        self.key = key

    def _expected_api_key(self) -> str:
        return self.key


async def _client() -> TestClient:
    app = web.Application()
    app[API_SERVER_ADAPTER_KEY] = _Adapter()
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
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None, pair_code=None: "<html>KEY</html>")

    # Mock request with loopback remote but non-loopback Host header
    req = _mocked_request("127.0.0.1", headers={"Host": "example.com"})

    response = await pair_routes._pair_route(req)
    assert response.status == 403
    assert "KEY" not in response.body.decode()


@pytest.mark.asyncio
async def test_pair_route_denies_proxy_headers(monkeypatch) -> None:
    """Requests with proxy headers get a 403."""
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None, pair_code=None: "<html>KEY</html>")

    # Mock request with loopback remote and loopback Host, but with proxy headers
    req = _mocked_request("127.0.0.1", headers={"Host": "localhost", "X-Forwarded-For": "1.2.3.4"})

    response = await pair_routes._pair_route(req)
    assert response.status == 403
    assert "KEY" not in response.body.decode()



@pytest.mark.asyncio
async def test_pair_route_renders_for_loopback_client(monkeypatch) -> None:
    """Loopback callers get the live page (200, text/html)."""
    html = "<html><body>primary http://192.168.1.3:8642</body></html>"
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None, pair_code=None: html)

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
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None, pair_code=None: "<html>KEY</html>")

    response = await pair_routes._pair_route(_mocked_request("192.168.1.3"))
    assert response.status == 403
    body = response.body.decode()
    assert "host machine" in body.lower()
    assert "KEY" not in body


@pytest.mark.asyncio
async def test_pair_route_allows_loopback_mocked_client(monkeypatch) -> None:
    """The loopback allow-path itself is the IP-parse loopback test."""
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None, pair_code=None: "<html>ok</html>")

    response = await pair_routes._pair_route(_mocked_request("127.0.0.1", headers={"Host": "localhost"}))
    assert response.status == 200
    assert response.body.decode() == "<html>ok</html>"


@pytest.mark.asyncio
async def test_pair_route_allows_bracketed_ipv6_host(monkeypatch) -> None:
    """Bracketed IPv6 loopback Host header [::1] should be accepted."""
    monkeypatch.setattr(pair_routes, "render_pairing_html", lambda config, ip_override=None, pair_code=None: "<html>ok</html>")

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


def test_pair_page_contains_fresh_pair_code_qr(monkeypatch) -> None:
    """The live /pair page mints a fresh pair code and puts it in the QR."""
    from urllib.parse import parse_qs, urlparse
    from hermes_mobile_plugin import config, device_tokens, qr_generator

    device_tokens._pair_codes.clear()
    payloads = []

    class FakeQR:
        version = None

        def __init__(self, **kwargs):
            pass

        def add_data(self, d):
            payloads.append(d)

        def make(self, fit=True):
            pass

        def make_image(self, image_factory=None):
            class Img:
                def to_string(self, encoding=None):
                    return "<svg></svg>"
            return Img()

    monkeypatch.setattr(qr_generator.qrcode, "QRCode", FakeQR)
    monkeypatch.setattr(
        qr_generator,
        "get_ip_candidates",
        lambda: [{"ip": "192.168.1.3", "kind": "lan", "label": "Same Wi-Fi"}],
    )
    monkeypatch.setattr(qr_generator, "is_tailscale_running", lambda: False)
    monkeypatch.setattr(
        config,
        "load_hermes_config",
        lambda: {
            "platforms": {"api_server": {"extra": {"key": "test-api-key-12345", "port": 8642}}},
            "compression": {"enabled": True},
        },
    )

    pair_routes._render_pairing_page()
    pair_routes._render_pairing_page()
    assert len(payloads) >= 2
    first_qs = parse_qs(urlparse(payloads[0]).query)
    second_qs = parse_qs(urlparse(payloads[1]).query)
    assert first_qs["key"] == ["test-api-key-12345"]
    assert first_qs["url"] == ["http://192.168.1.3:8642"]
    assert "pair" in first_qs
    assert first_qs["pair"][0] in device_tokens._pair_codes
    assert second_qs["pair"][0] != first_qs["pair"][0]
    device_tokens._pair_codes.clear()


@pytest.mark.asyncio
async def test_pair_page_legacy_key_qr_still_works(monkeypatch) -> None:
    """Existing key-only QR generation remains unchanged without a pair code."""
    from hermes_mobile_plugin.qr_generator import generate_qr_svg

    captured = {}

    class FakeQR:
        version = None

        def __init__(self, **kwargs):
            pass

        def add_data(self, d):
            captured["payload"] = d

        def make(self, fit=True):
            pass

        def make_image(self, image_factory=None):
            class Img:
                def to_string(self, encoding=None):
                    return "<svg></svg>"
            return Img()

    monkeypatch.setattr("hermes_mobile_plugin.qr_generator.qrcode.QRCode", FakeQR)
    generate_qr_svg({
        "url": "http://192.168.1.3:8642",
        "api_key": "legacy-key",
        "version": "0.0.48",
    })
    assert "key=legacy-key" in captured["payload"]
    assert "pair=" not in captured["payload"]


@pytest.mark.asyncio
async def test_claim_route_claims_code_and_returns_token(monkeypatch) -> None:
    """Claiming a valid code returns device token, id and name."""
    from hermes_mobile_plugin import device_tokens
    device_tokens._pair_codes.clear()
    pair_routes._claim_attempts.clear()

    code = device_tokens.create_pair_code()

    req = mock.Mock()
    req.remote = "192.168.1.10"
    req.json = mock.AsyncMock(return_value={"code": code, "device_name": "TestPhone"})

    response = await pair_routes._claim_route(req)
    assert response.status == 200
    import json
    data = json.loads(response.body.decode())
    assert data["ok"] is True
    assert data["device_name"] == "TestPhone"
    assert len(data["device_id"]) == 16
    assert len(data["device_token"]) > 30

    # Reuse is rejected with 401 and creates no second device.
    reuse = await pair_routes._claim_route(req)
    assert reuse.status == 401
    reuse_data = json.loads(reuse.body.decode())
    assert reuse_data["ok"] is False

    device_tokens._pair_codes.clear()
    pair_routes._claim_attempts.clear()
    if device_tokens.DEVICES_PATH.exists():
        device_tokens.DEVICES_PATH.unlink()


@pytest.mark.asyncio
async def test_claim_route_rejects_unknown_or_expired_code_with_401() -> None:
    from hermes_mobile_plugin import device_tokens
    device_tokens._pair_codes.clear()
    pair_routes._claim_attempts.clear()

    req = mock.Mock()
    req.remote = "192.168.1.11"
    req.json = mock.AsyncMock(return_value={"code": "not-a-real-code", "device_name": "Phone"})
    response = await pair_routes._claim_route(req)
    assert response.status == 401

    code = device_tokens.create_pair_code(ttl_seconds=0.001)
    import asyncio
    await asyncio.sleep(0.01)
    req.json = mock.AsyncMock(return_value={"code": code, "device_name": "Phone"})
    response = await pair_routes._claim_route(req)
    assert response.status == 401
    pair_routes._claim_attempts.clear()


@pytest.mark.asyncio
async def test_claim_route_is_rate_limited() -> None:
    from hermes_mobile_plugin import device_tokens
    device_tokens._pair_codes.clear()
    pair_routes._claim_attempts.clear()

    req = mock.Mock()
    req.remote = "192.168.1.12"
    req.json = mock.AsyncMock(return_value={"code": "bad", "device_name": "Phone"})
    statuses = [(await pair_routes._claim_route(req)).status for _ in range(12)]
    assert 429 in statuses
    assert statuses[0] == 401
    pair_routes._claim_attempts.clear()


@pytest.mark.asyncio
async def test_pair_code_route_is_not_exposed() -> None:
    """Pair codes are only minted by the loopback /pair page, not a public route."""
    app = web.Application()
    app[API_SERVER_ADAPTER_KEY] = _Adapter()
    pair_routes.register(app)
    paths = {(r.method, r.resource.canonical) for r in app.router.routes()}
    assert ("GET", "/api/mobile/pair/code") not in paths
    assert ("POST", "/api/mobile/pair/claim") in paths


@pytest.mark.asyncio
async def test_devices_route_requires_auth(monkeypatch) -> None:
    """Devices list endpoint requires authentication."""
    from hermes_mobile_plugin import device_tokens
    device_tokens._pair_codes.clear()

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


@pytest.mark.asyncio
async def test_claim_and_revoke_routes_require_auth_for_device_list(monkeypatch) -> None:
    """Claim is open by design, but device list/revoke demand a credential."""
    from hermes_mobile_plugin import device_tokens
    device_tokens._pair_codes.clear()
    pair_routes._claim_attempts.clear()

    code = device_tokens.create_pair_code()
    claim_req = mock.Mock()
    claim_req.remote = "192.168.1.13"
    claim_req.json = mock.AsyncMock(return_value={"code": code, "device_name": "Phone"})
    claim_resp = await pair_routes._claim_route(claim_req)
    assert claim_resp.status == 200
    import json
    device_id = json.loads(claim_resp.body.decode())["device_id"]

    app = web.Application()
    app[API_SERVER_ADAPTER_KEY] = _Adapter("gateway-key")
    pair_routes.register(app)
    from aiohttp.test_utils import TestServer
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        async with client.get("/api/mobile/devices") as resp:
            assert resp.status == 401
        async with client.delete(f"/api/mobile/devices/{device_id}") as resp:
            assert resp.status == 401
        async with client.get(
            "/api/mobile/devices", headers={"Authorization": "Bearer gateway-key"}
        ) as resp:
            assert resp.status == 200
            assert any(d["id"] == device_id for d in (await resp.json())["devices"])
    finally:
        await client.close()
        device_tokens._pair_codes.clear()
        pair_routes._claim_attempts.clear()
        if device_tokens.DEVICES_PATH.exists():
            device_tokens.DEVICES_PATH.unlink()


@pytest.mark.asyncio
async def test_device_token_gets_403_on_gateway_only_device_routes(
    tmp_path, monkeypatch
) -> None:
    """F2b regression: a paired device token is phone scope, not host scope.
    Both device routes are gateway-only, so a VALID device token must get 403
    — never 200 — on list and revoke. The token authenticates but lacks the
    gateway scope, so it is rejected as insufficient-scope, not accepted."""
    from hermes_mobile_plugin import device_tokens

    monkeypatch.setattr(device_tokens, "DEVICES_PATH", tmp_path / "mobile-devices.json")
    device_tokens._pair_codes.clear()
    device_tokens._devices_cache = None
    pair_routes._claim_attempts.clear()

    code = device_tokens.create_pair_code()
    claim_req = mock.Mock()
    claim_req.remote = "192.168.1.13"
    claim_req.json = mock.AsyncMock(return_value={"code": code, "device_name": "Phone"})
    claim_resp = await pair_routes._claim_route(claim_req)
    assert claim_resp.status == 200
    import json

    body = json.loads(claim_resp.body.decode())
    device_id = body["device_id"]
    device_token = body["device_token"]

    app = web.Application()
    app[API_SERVER_ADAPTER_KEY] = _Adapter("gateway-key")
    pair_routes.register(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        headers = {"Authorization": f"Bearer {device_token}"}
        async with client.get("/api/mobile/devices", headers=headers) as resp:
            assert resp.status == 403, "device token must not list devices"
        async with client.delete(
            f"/api/mobile/devices/{device_id}", headers=headers
        ) as resp:
            assert resp.status == 403, "device token must not revoke devices"
    finally:
        await client.close()
        device_tokens._pair_codes.clear()
        pair_routes._claim_attempts.clear()
        device_tokens._devices_cache = None
