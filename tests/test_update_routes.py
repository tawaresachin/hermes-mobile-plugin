"""Gate enforcement for the update routes.

check/version stay readable with the gateway key OR a paired device
token (report-only). apply is gateway-key only: it spawns
`hermes update` and restarts the gateway, so a per-device credential
must never reach it.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from hermes_mobile_plugin import device_tokens, update_routes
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
    update_routes.register(app)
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
async def test_update_apply_rejects_paired_device_token(paired_device_token) -> None:
    """A paired device token must not trigger a gateway update + restart."""
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.post(
            "/api/mobile/update/apply",
            headers={"Authorization": f"Bearer {paired_device_token}"})
        assert resp.status == 403
        body = await resp.json()
        assert body["ok"] is False
        assert body["error"] == "gateway key required"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_update_apply_rejects_missing_auth() -> None:
    """No credential at all: 401, not 403 (nothing was presented)."""
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.post("/api/mobile/update/apply")
        assert resp.status == 401
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_update_apply_gateway_key_reaches_handler(monkeypatch) -> None:
    """Positive control: with the gateway key the handler runs. hermes_bin
    is stubbed to None so the handler answers its own 'CLI not found'
    error — proof the gate passed without spawning anything."""
    monkeypatch.setattr(update_routes, "_hermes_bin", lambda: None)
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.post("/api/mobile/update/apply", headers=AUTH)
        assert resp.status == 500
        assert "hermes CLI not found" in (await resp.json())["error"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_update_check_accepts_paired_device_token(
        paired_device_token, monkeypatch) -> None:
    """Read-only check stays open to paired devices: no shell, no restart,
    nothing to scope out — only the gateway key guards apply."""
    monkeypatch.setattr(update_routes, "_check_cache", None)
    monkeypatch.setattr(
        update_routes, "_run_check",
        lambda: {"ok": True, "up_to_date": True, "behind": 0})
    client = await _client(_Adapter(key="test-key"))
    try:
        resp = await client.get(
            "/api/mobile/update/check",
            headers={"Authorization": f"Bearer {paired_device_token}"})
        assert resp.status == 200
        assert (await resp.json())["ok"] is True
    finally:
        await client.close()