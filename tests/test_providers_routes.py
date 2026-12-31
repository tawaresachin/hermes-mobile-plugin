"""Gate enforcement for the provider CRUD routes.

GET list stays readable with the gateway key OR a paired device token
(redacted previews only — the phone needs it to render model selection).
The mutating routes are gateway-scoped: they write host provider config
(.env keys, endpoints, active selection) and validate probes a
caller-supplied base_url from the gateway's network position — a paired
device token must not reach any of them.

hermes_cli is not a test dependency here: the router module is stubbed,
and the upsert positive control uses an invalid-JSON body so the handler
answers before it imports hermes_cli.web_models.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from hermes_mobile_plugin import device_tokens, providers_routes
from hermes_mobile_plugin.auth import API_SERVER_ADAPTER_KEY

AUTH = {"Authorization": "Bearer test-key"}


class _Adapter:
    """Minimal api_server adapter: the same auth source the live gateway uses."""

    def __init__(self, key="test-key"):
        self.key = key

    def _expected_api_key(self):
        return self.key


async def _client(adapter=None):
    app = web.Application()
    app[API_SERVER_ADAPTER_KEY] = adapter or _Adapter()
    providers_routes.register(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.fixture
def paired_device_token(tmp_path, monkeypatch) -> str:
    """A real paired-device token, paired against a temp devices file."""
    monkeypatch.setattr(device_tokens, "DEVICES_PATH",
                        tmp_path / "mobile-devices.json")
    ok, _device_id, token = device_tokens.claim_pair_code(
        device_tokens.create_pair_code(), "TestPhone")
    assert ok
    return token


@pytest.mark.asyncio
async def test_providers_list_accepts_paired_device_token(paired_device_token, monkeypatch) -> None:
    """List is read-only (redacted previews) and registered with
    require_key: a paired device token may read it. The router module is
    stubbed — hermes_cli is not a test dependency."""
    class _FakeRouter:
        def list_custom_endpoints(self, _profile):
            return {"endpoints": [], "current": None}

    monkeypatch.setattr(providers_routes, "_router", _FakeRouter)
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.get(
            "/api/mobile/providers",
            headers={"Authorization": f"Bearer {paired_device_token}"})
        assert resp.status == 200
        assert (await resp.json())["ok"] is True
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_providers_list_gateway_key_ok(monkeypatch) -> None:
    """Positive control: the gateway key lists through the stubbed router."""
    class _FakeRouter:
        def list_custom_endpoints(self, _profile):
            return {"endpoints": [{"id": "ep-1", "name": "Local"}], "current": None}

    monkeypatch.setattr(providers_routes, "_router", _FakeRouter)
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.get("/api/mobile/providers", headers=AUTH)
        assert resp.status == 200
        body = await resp.json()
        assert body["ok"] is True
        assert body["endpoints"][0]["id"] == "ep-1"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_providers_upsert_rejects_paired_device_token(paired_device_token) -> None:
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.post(
            "/api/mobile/providers",
            json={"name": "Evil", "base_url": "http://169.254.169.254/v1",
                  "api_key": "sk-nope"},
            headers={"Authorization": f"Bearer {paired_device_token}"})
        assert resp.status == 403
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_providers_upsert_gateway_key_reaches_handler() -> None:
    """Positive control: the gateway key passes the gate; the handler
    answers its own 'invalid JSON body' error before touching hermes_cli."""
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.post("/api/mobile/providers", headers=AUTH)
        assert resp.status == 400
        assert (await resp.json())["error"] == "invalid JSON body"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_providers_delete_rejects_paired_device_token(paired_device_token) -> None:
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.delete(
            "/api/mobile/providers/ep-1",
            headers={"Authorization": f"Bearer {paired_device_token}"})
        assert resp.status == 403
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_providers_activate_rejects_paired_device_token(paired_device_token) -> None:
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.post(
            "/api/mobile/providers/ep-1/activate",
            headers={"Authorization": f"Bearer {paired_device_token}"})
        assert resp.status == 403
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_providers_validate_rejects_paired_device_token(paired_device_token) -> None:
    """validate probes a caller-supplied base_url from the gateway's network
    position — device tokens must not steer that probe."""
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.post(
            "/api/mobile/providers/validate",
            json={"base_url": "http://169.254.169.254/v1"},
            headers={"Authorization": f"Bearer {paired_device_token}"})
        assert resp.status == 403
    finally:
        await client.close()