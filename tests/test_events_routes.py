"""Tests for the live mobile event WebSocket (/api/mobile/events)."""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web

from hermes_mobile_plugin import events_routes
from hermes_mobile_plugin.auth import API_SERVER_ADAPTER_KEY

AUTH = {"Authorization": "Bearer test-key"}


class _Adapter:
    def __init__(self, key: str = "test-key") -> None:
        self.key = key

    def _expected_api_key(self) -> str:
        return self.key


async def _client():
    app = web.Application()
    app[API_SERVER_ADAPTER_KEY] = _Adapter()
    events_routes.register(app)
    from aiohttp.test_utils import TestClient, TestServer

    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.fixture(autouse=True)
def fresh_hub(monkeypatch):
    monkeypatch.setattr(events_routes, "hub", events_routes.EventHub())


@pytest.mark.asyncio
async def test_ws_requires_auth():
    client = await _client()
    try:
        resp = await client.get(events_routes.EVENTS_PATH)
        assert resp.status == 401
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ws_pushes_published_event():
    client = await _client()
    try:
        ws = await client.ws_connect(events_routes.EVENTS_PATH, headers=AUTH)
        events_routes.hub.publish({"type": "turn-completed", "session_id": "s1"})
        msg = await asyncio.wait_for(ws.receive(), timeout=2)
        assert json.loads(msg.data) == {"type": "turn-completed", "session_id": "s1"}
        await ws.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_second_client_replaces_first():
    client = await _client()
    try:
        first = await client.ws_connect(events_routes.EVENTS_PATH, headers=AUTH)
        second = await client.ws_connect(events_routes.EVENTS_PATH, headers=AUTH)
        # First socket receives the close frame once the second attaches.
        for _ in range(3):
            msg = await asyncio.wait_for(first.receive(), timeout=2)
            if msg.type.name in ("CLOSE", "CLOSED", "CLOSING"):
                break
        events_routes.hub.publish({"type": "session-created", "session_id": "s2"})
        msg = await asyncio.wait_for(second.receive(), timeout=2)
        assert json.loads(msg.data)["session_id"] == "s2"
        await second.close()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_hooks_publish_expected_events():
    captured = {}

    class _Ctx:
        def register_hook(self, name, callback):
            captured[name] = callback

    events_routes.install_hooks(_Ctx())
    assert {
        "on_session_end",
        "on_session_open",
        "on_session_prompt",
        "on_kanban_task_updated",
        "kanban_task_completed",
        "kanban_task_blocked",
    } <= set(captured)

    received = []
    original = events_routes.hub.publish
    events_routes.hub.publish = received.append
    try:
        captured["on_session_end"](session_id="s1")
        captured["on_session_open"](session_id="s2", reason="resume")
        captured["on_session_open"](session_id="s3", reason="create")
        captured["on_session_prompt"](session_id="s4", kind="approval", prompt_id="p1")
        captured["kanban_task_completed"](task_id="t1", column="done")
    finally:
        events_routes.hub.publish = original

    assert received == [
        {"type": "turn-completed", "session_id": "s1"},
        {"type": "session-created", "session_id": "s3"},
        {"type": "approval-requested", "session_id": "s4", "approval_id": "p1"},
        {"type": "kanban-task-changed", "task_id": "t1", "column": "done"},
    ]
