"""Live event channel for the Hermes Mobile app.

GET /api/mobile/events is an authenticated WebSocket that pushes small JSON
events for turns, approval prompts, new sessions, and Kanban changes. The
gateway's plugin hooks are synchronous and may run on worker threads, so
publishers never touch the socket directly: they enqueue onto the event loop
and the single connected client drains the queue.

Only one client is supported (the phone). A newer connection replaces the old
one (last-wins) so a dropped socket cannot block reconnection.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any, Optional

from aiohttp import web, WSMsgType

from .auth import _authorized

logger = logging.getLogger(__name__)

EVENTS_PATH = "/api/mobile/events"
PING_SECONDS = 30.0
MAX_QUEUE = 256
_CLOSE = object()


class EventHub:
    """Thread-safe bridge from plugin hooks to the one active WebSocket."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue: Optional[asyncio.Queue] = None
        self._ws: Optional[web.WebSocketResponse] = None

    def bind(self) -> None:
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._loop is loop and self._queue is not None:
                return
            self._loop = loop
            self._queue = asyncio.Queue(maxsize=MAX_QUEUE)

    def publish(self, event: dict[str, Any]) -> None:
        with self._lock:
            loop, queue = self._loop, self._queue
        if loop is None or queue is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._enqueue, event)
        except RuntimeError:
            pass  # loop closed while shutting down

    def _enqueue(self, event: dict[str, Any]) -> None:
        queue = self._queue
        if queue is None:
            return
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def attach(self, ws: web.WebSocketResponse, queue: asyncio.Queue):
        with self._lock:
            previous_ws, previous_queue = self._ws, self._queue
            self._ws, self._queue = ws, queue
        if previous_queue is not None:
            try:
                previous_queue.put_nowait(_CLOSE)
            except asyncio.QueueFull:
                pass
        return previous_ws

    def detach(self, ws: web.WebSocketResponse) -> None:
        with self._lock:
            if self._ws is ws:
                self._ws = None

    @property
    def has_client(self) -> bool:
        with self._lock:
            return self._ws is not None and not self._ws.closed

    async def next_event(self, queue: asyncio.Queue, timeout: float) -> Any:
        try:
            return await asyncio.wait_for(queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None


hub = EventHub()


async def _events_ws(request: web.Request) -> web.StreamResponse:
    if not _authorized(request):
        return web.json_response(
            {"ok": False, "error": "unauthorized"},
            status=401,
            headers={"WWW-Authenticate": "Bearer"},
        )
    ws = web.WebSocketResponse(heartbeat=PING_SECONDS)
    await ws.prepare(request)
    hub.bind()
    my_queue: asyncio.Queue = asyncio.Queue(maxsize=MAX_QUEUE)
    previous = hub.attach(ws, my_queue)
    if previous is not None and not previous.closed:
        logger.info("hermes-mobile-plugin: new event client replaces previous")
        asyncio.create_task(_replace(previous))
    reader = asyncio.create_task(_drain_client(ws, my_queue))
    try:
        while not ws.closed:
            event = await hub.next_event(my_queue, PING_SECONDS)
            if event is _CLOSE:
                break
            if event is None:
                if ws.closed:
                    break
                # send_json acts as an app-level heartbeat; OkHttp keeps the
                # socket alive on frame traffic and the app ignores "ping".
                await ws.send_json({"type": "ping", "ts": time.time()})
                continue
            await ws.send_json(event)
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    except Exception:  # noqa: BLE001 - one dead client must never crash the gateway
        logger.debug("hermes-mobile-plugin: event socket closed", exc_info=True)
    finally:
        reader.cancel()
        hub.detach(ws)
        if not ws.closed:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
    return ws


async def _drain_client(ws: web.WebSocketResponse, queue: asyncio.Queue) -> None:
    try:
        async for _ in ws:
            pass
    except Exception:  # noqa: BLE001 - disconnect paths vary
        pass
    finally:
        try:
            queue.put_nowait(_CLOSE)
        except asyncio.QueueFull:
            pass


async def _replace(previous: web.WebSocketResponse) -> None:
    try:
        await asyncio.wait_for(previous.close(code=4001, message=b"replaced"), timeout=1.0)
    except Exception:  # noqa: BLE001 - closing a stale socket is best-effort
        try:
            previous._close_transport()  # noqa: SLF001 - force-drop an unresponsive peer
        except Exception:  # noqa: BLE001
            pass


def register(app: web.Application) -> None:
    app.router.add_get(EVENTS_PATH, _events_ws)


# ── Gateway hook forwarding ─────────────────────────────────────────────


def _publish(payload: dict[str, Any]) -> None:
    try:
        hub.publish(payload)
    except Exception:  # noqa: BLE001 - observers never break the gateway
        logger.debug("hermes-mobile-plugin: event publish failed", exc_info=True)


def _on_session_end(**kwargs: Any) -> None:
    session_id = str(kwargs.get("session_id") or "").strip()
    if session_id:
        _publish({"type": "turn-completed", "session_id": session_id})


def _on_session_open(**kwargs: Any) -> None:
    session_id = str(kwargs.get("session_id") or "").strip()
    if session_id and kwargs.get("reason") == "create":
        _publish({"type": "session-created", "session_id": session_id})


def _on_session_prompt(**kwargs: Any) -> None:
    session_id = str(kwargs.get("session_id") or "").strip()
    prompt_id = str(kwargs.get("prompt_id") or "").strip()
    if session_id and prompt_id and kwargs.get("kind") == "approval":
        _publish({
            "type": "approval-requested",
            "session_id": session_id,
            "approval_id": prompt_id,
        })


def _on_kanban_task(event_type: str):
    def _handler(**kwargs: Any) -> None:
        task_id = str(kwargs.get("task_id") or "").strip()
        if not task_id:
            return
        _publish({
            "type": "kanban-task-changed",
            "task_id": task_id,
            "column": str(kwargs.get("column") or event_type),
        })
    return _handler


def install_hooks(ctx: Any) -> None:
    """Wire gateway lifecycle hooks into the event hub (best-effort)."""
    hooks = {
        "on_session_end": _on_session_end,
        "on_session_open": _on_session_open,
        "on_session_prompt": _on_session_prompt,
        "on_kanban_task_updated": _on_kanban_task("updated"),
        "kanban_task_claimed": _on_kanban_task("running"),
        "kanban_task_completed": _on_kanban_task("done"),
        "kanban_task_blocked": _on_kanban_task("blocked"),
    }
    for name, callback in hooks.items():
        try:
            ctx.register_hook(name, callback)
        except Exception as exc:  # noqa: BLE001 - older host / hook missing
            logger.debug("hermes-mobile-plugin: hook %s unavailable: %s", name, exc)
