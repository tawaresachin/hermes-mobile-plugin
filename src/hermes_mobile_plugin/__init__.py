"""Hermes Mobile Plugin - Clean architecture implementation.

Generates a QR code for the Hermes Mobile App to connect directly to the
Hermes Agent Desktop gateway (port 8642), and exposes voice STT/TTS routes
on the gateway so the mobile app can speak and listen without an extra
service.

Both behaviors are opt-in via ``plugins.hermes-mobile-plugin`` in
``~/.hermes/config.yaml`` (the pre-0.0.34 ``plugins.hermes-mobile-qr``
section is still honoured):

    plugins:
      hermes-mobile-plugin:
        auto_generate: true     # QR code on startup
        audio: true             # voice routes on api_server

Audio routes are mounted via the standard plugin handler mechanism
(``ctx.register_platform_handler("api_server", _wire)``), which gives
the plugin a handle on the api_server's aiohttp ``web.Application``.
"""

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any

from .constants import PLUGIN_NAME, PLUGIN_VERSION

logger = logging.getLogger(__name__)


class HermesMobileQRPlugin:
    """Plugin that generates QR codes for mobile app connection to 8642 gateway.

    Used by the legacy entry-point style loader. The standard
    ``register(ctx)`` function below is the path the modern plugin loader
    uses; both entry points are kept for backward compatibility.
    """

    def __init__(self, config: dict, plugin_dir: Path):
        self.config = config
        self.plugin_dir = plugin_dir
        self._qr_generated = False

    async def startup(self) -> None:
        """Called when Hermes Agent starts up (legacy entry-point style)."""
        try:
            from .config import get_plugin_config
            plugin_config = get_plugin_config(self.config)
        except ImportError:
            plugin_config = self.config.get("plugins", {}).get(PLUGIN_NAME, {})

        if plugin_config.get("auto_generate", True):
            logger.info("[Hermes Mobile Plugin v%s] Plugin starting...", PLUGIN_VERSION)
            await self._generate_qr_and_start_supervisor()
        else:
            logger.info("[Hermes Mobile Plugin v%s] Auto-generate disabled", PLUGIN_VERSION)

    async def shutdown(self) -> None:
        logger.info("[Hermes Mobile Plugin] Plugin shutting down...")

    async def _generate_qr_and_start_supervisor(self) -> None:
        if self._qr_generated:
            return
        try:
            from .qr_generator import generate_qr
            await generate_qr(self.config, self.plugin_dir)
            self._qr_generated = True
            logger.info("[Hermes Mobile Plugin] QR code generated successfully")

            from .supervisor import ensure_running
            ensure_running()
            logger.info("[Hermes Mobile Plugin] Gateway watchdog verified/spawned")

        except Exception as e:  # noqa: BLE001 - legacy startup is best-effort
            logger.warning("[Hermes Mobile Plugin] Failed to initialize: %s", e)

# ---------------------------------------------------------------------------
# Standard plugin entry point (register(ctx))
# ---------------------------------------------------------------------------

# Registration is keyed on the aiohttp app INSTANCE, not a global bool: a
# second api_server connect onto a DIFFERENT app must still get its routes,
# while a double-wire of the SAME app stays a no-op. (WeakSet so a dead app
# never pins memory and tests get a clean slate per instance.)
import weakref

_audio_wired_apps = weakref.WeakSet()
_audio_lock = threading.Lock()


def _wire_audio_routes(native: Any, adapter: Any) -> None:
    """Factory passed to ``ctx.register_platform_handler("api_server", ...)``.

    Receives the api_server's aiohttp ``web.Application`` as ``native``
    and registers the plugin's voice routes on it. Guarded per-app so a
    second connect of the SAME app doesn't double-register, while a fresh
    app (hot-reload, tests) still gets mounted.
    """
    with _audio_lock:
        if native is not None and native in _audio_wired_apps:
            logger.debug("[hermes-mobile-plugin] Audio routes already registered on this app; skipping")
            return
        try:
            from .agent_profiles_routes import (
                register as _register_agent_profiles_routes,
            )
            from .audio_routes import register as _register_routes
            from .capabilities_routes import register as _register_capabilities_routes
            from .kanban_routes import register as _register_kanban_routes
            from .commands_routes import register as _register_command_routes
            from .events_routes import register as _register_events_routes
            from .learning_graph_routes import register as _register_learning_graph_routes
            from .pair_routes import register as _register_pair_routes
            from .providers_routes import register as _register_providers_routes
            from .pty_routes import register as _register_pty_routes
            from .skills_routes import register as _register_skills_routes
            from .system_routes import register as _register_system_routes
            from .update_routes import register as _register_update_routes
        except Exception as exc:  # noqa: BLE001 - one bad route must not drop all routes
            logger.warning(
                "[hermes-mobile-plugin] Could not import route modules: %s", exc
            )
            return
        if native is None:
            logger.debug(
                "[hermes-mobile-plugin] api_server native is None; "
                "audio routes not mounted on this run"
            )
            return
        try:
            from .auth import install_device_token_auth
            install_device_token_auth(adapter)
        except Exception as exc:  # noqa: BLE001 - best-effort compatibility patch
            logger.warning(
                "[hermes-mobile-plugin] Could not enable device-token core auth: %s", exc
            )
        try:
            _register_routes(native)
            _register_system_routes(native)
            _register_command_routes(native)
            _register_skills_routes(native)
            _register_update_routes(native)
            _register_providers_routes(native)
            _register_pty_routes(native)
            _register_agent_profiles_routes(native)
            _register_capabilities_routes(native)
            _register_kanban_routes(native)
            _register_learning_graph_routes(native)
            _register_events_routes(native)
            _register_pair_routes(native)
        except Exception:
            logger.exception("[hermes-mobile-plugin] Failed to register audio routes")
            return
        if native is not None:
            _audio_wired_apps.add(native)


async def _maybe_generate_qr(ctx: Any) -> None:
    """Best-effort QR generation on startup, mirroring the legacy flow.

    ``PluginContext`` exposes no ``.config``/``.plugin_dir`` attributes — the
    QR payload needs the REAL platforms.api_server config, so load it from
    config.yaml directly, and write the HTML next to the plugin package
    (never the gateway's CWD).
    """
    try:
        from .config import get_plugin_config, load_hermes_config
        hermes_config = load_hermes_config()
        plugin_config = get_plugin_config(hermes_config)
    except Exception as exc:  # noqa: BLE001 — a bad/unimportable config must not 500 startup
        logger.warning("[Hermes Mobile Plugin] config unreadable, QR skipped: %s", exc)
        hermes_config, plugin_config = {}, {}

    if not plugin_config.get("auto_generate", True):
        return

    try:
        from .constants import PLUGIN_DIR
        from .qr_generator import generate_qr
        out_dir = Path(ctx.plugin_dir) if getattr(ctx, "plugin_dir", None) else PLUGIN_DIR
        await generate_qr(hermes_config, out_dir)
        logger.info("[Hermes Mobile Plugin] QR code generated via register(ctx)")
    except Exception as exc:  # noqa: BLE001 - QR generation is optional
        logger.warning("[Hermes Mobile Plugin] QR generation skipped: %s", exc)


def register(ctx: Any) -> None:
    """Standard plugin entry point. Called by Hermes plugin loader.

    Registers the plugin's voice STT/TTS routes on the api_server
    platform, and (if enabled) generates a QR code on startup.
    """
    logger.info(
        "[Hermes Mobile Plugin v%s] register(ctx) called", PLUGIN_VERSION
    )

    # Register the api_server handler — always safe (idempotent guard).
    try:
        ctx.register_platform_handler("api_server", _wire_audio_routes)
    except Exception as exc:  # noqa: BLE001 - plugin load must survive handler failure
        logger.warning(
            "[Hermes Mobile Plugin] Could not register api_server handler: %s", exc
        )

    # Forward gateway lifecycle hooks to the live event WebSocket.
    try:
        from .events_routes import install_hooks
        install_hooks(ctx)
    except Exception as exc:  # noqa: BLE001 - event channel is optional
        logger.warning("[Hermes Mobile Plugin] Could not register event hooks: %s", exc)

    # Keep-alive: spawn the detached gateway watchdog. It lives OUTSIDE the
    # gateway process, so if the gateway dies (crash, OOM, reboot script) it
    # restarts it and the app reconnects. Idempotent via PID file.
    try:
        from .supervisor import ensure_running
        ensure_running()
    except Exception as exc:  # noqa: BLE001 - watchdog is optional
        logger.warning("[Hermes Mobile Plugin] Watchdog spawn failed: %s", exc)

    # Fire-and-forget QR generation so we don't block loader. Scheduling
    # only ever happens on an ALREADY-running loop: a run_until_complete
    # fallback here could block the plugin loader (or start a stray loop
    # beside the gateway's). No loop at register-time -> QR skipped until
    # the next startup; the CLI covers the manual path.
    try:
        asyncio.get_running_loop().create_task(_maybe_generate_qr(ctx))
    except RuntimeError:
        logger.debug("[hermes-mobile-plugin] no running loop at register(); QR gen deferred")


# ---------------------------------------------------------------------------
# Legacy entry point (kept for backward compatibility)
# ---------------------------------------------------------------------------


def create_plugin(config: dict, plugin_dir: Path) -> HermesMobileQRPlugin:
    """Factory function called by the legacy Hermes plugin loader."""
    return HermesMobileQRPlugin(config, plugin_dir)