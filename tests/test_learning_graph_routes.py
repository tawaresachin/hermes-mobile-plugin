"""Read-only learning graph proxy: real host payload, fail-closed and scoped."""
from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from hermes_mobile_plugin import learning_graph_routes
from hermes_mobile_plugin.auth import API_SERVER_ADAPTER_KEY


class _Adapter:
    def _expected_api_key(self):
        return "scoped"


async def _client():
    app = web.Application()
    app[API_SERVER_ADAPTER_KEY] = _Adapter()
    learning_graph_routes.register(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def _auth():
    return {"Authorization": "Bearer scoped"}


@pytest.mark.asyncio
async def test_learning_graph_returns_host_payload(monkeypatch):
    seen = {}

    async def _build(profile):
        seen["profile"] = profile
        return {"nodes": [{"id": "n"}], "edges": [], "stats": {"learned_skills": 1}}

    monkeypatch.setattr(learning_graph_routes, "_build_graph", _build)
    client = await _client()
    try:
        resp = await client.get("/api/mobile/learning/graph?profile=work", headers=_auth())
        assert resp.status == 200
        body = await resp.json()
        assert body["ok"] is True
        assert body["nodes"] == [{"id": "n"}]
        assert seen["profile"] == "work"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_learning_graph_rejects_invalid_profile(monkeypatch):
    def _bad_profile(profile):
        raise ValueError("invalid profile name: '../root'")

    monkeypatch.setattr(learning_graph_routes, "_profile_root", _bad_profile)
    client = await _client()
    try:
        resp = await client.get("/api/mobile/learning/graph?profile=..%2Froot", headers=_auth())
        assert resp.status == 400
        assert (await resp.json())["ok"] is False
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_learning_graph_reports_unavailable_host(monkeypatch):
    async def _unavailable(profile):
        raise RuntimeError("learning graph is unavailable on this host")

    monkeypatch.setattr(learning_graph_routes, "_build_graph", _unavailable)
    client = await _client()
    try:
        resp = await client.get("/api/mobile/learning/graph", headers=_auth())
        assert resp.status == 503
        assert (await resp.json())["ok"] is False
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_learning_graph_fails_closed_without_key(monkeypatch):
    async def _build(profile):
        raise AssertionError("unauthorized request must not build a graph")

    monkeypatch.setattr(learning_graph_routes, "_build_graph", _build)
    client = await _client()
    try:
        resp = await client.get("/api/mobile/learning/graph")
        assert resp.status == 401
        assert (await resp.json())["error"] == "unauthorized"
    finally:
        await client.close()
