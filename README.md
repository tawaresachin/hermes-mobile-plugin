# Hermes Mobile Plugin

<p align="center">
<img src="https://img.shields.io/github/v/tag/tawaresachin/hermes-mobile-plugin?label=version&color=0088CC&style=for-the-badge" alt="version">
<img src="https://img.shields.io/github/actions/workflow/status/tawaresachin/hermes-mobile-plugin/ci.yml?branch=main&label=CI&style=for-the-badge" alt="CI">
<img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="MIT">
<img src="https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux%20%7C%20Android-blueviolet?style=for-the-badge" alt="platforms">
<img src="https://img.shields.io/badge/Python-3.10+-yellow?style=for-the-badge" alt="python">
</p>

<p align="center">
  <img src="docs/assets/hero.svg" width="860" alt="Hermes Mobile Plugin — QR pairing, voice, files and updates for Hermes Agent">
</p>

This plugin is the server side of [Hermes Mobile](https://github.com/tawaresachin/hermes-mobile). It turns your running [Hermes Agent](https://hermes-agent.nousresearch.com) into a phone-ready hub with QR pairing, voice, file transfer, and server controls. It runs on the gateway you already use (default port **8642**), so there is no extra daemon and no cloud relay.

Install Hermes Agent from the official site, then install this one plugin. That is the whole server setup. (Commands are under [Install](#install) below.)

## Demo

<p align="center">
  <img src="docs/gifs/demo.gif" width="700" alt="Removing the old plugin and installing the v0.0.49 release into Hermes Agent">
</p>

*Screen recording of a real install: old plugin (v0.0.43) removed, release v0.0.49 wheel installed, plugin shown enabled with a healthy gateway. The QR page isn't filmed — it contains the API key.*

## What it gives you

| Capability | What it does |
|---|---|
| **QR pairing** | `install` opens a QR page in your browser with the server URL and API key. The app scans it (camera or gallery), sets up the connection, and tests it. |
| **Device token pairing** | An alternative pairing flow: the app generates a pair code, and you submit it to claim a device token. Each device gets its own token, so you can control access per device. |
| **Voice** | Speech-to-text with Whisper and text-to-speech run as routes on the gateway. Your phone's mic and speaker work without any extra services. |
| **File transfer** | Upload attachments from the phone and download files the agent creates. The chat shows them as real file cards with in-app previews. |
| **Context meter** | Live token usage and context window size for each session, taken from the server. |
| **Slash commands** | The app's `/` menu is built from the commands your server actually has, not a hardcoded list. |
| **Updates from the phone** | The app's About screen can check for and apply `hermes update` on the server, including the restart. |
| **Keep-awake** | Toggle the Termux or system wake lock remotely so long runs are not interrupted. |
| **24/7 supervisor** | An optional watchdog restarts the gateway if it stops, and keeps running across reboots of the app. |
| **Crash reports** | The app uploads crash dumps here (`~/.hermes/mobile-logs/diag/`) so problems can be checked without cables. |
| **Swarm mode** | The app's per-session Swarm toggle needs a worker profile and the gateway dispatcher. `GET /api/mobile/kanban/swarm` reports whether they are ready, and `POST /api/mobile/kanban/swarm/install` creates whatever is missing (safe to run repeatedly). After that, the chat header can run a real Kanban Swarm graph. |

The plugin adds routes and leaves the rest to Hermes Agent. Speech providers, sessions, and models all come from the agent's own setup and API.

<p align="center"><img src="docs/assets/divider.svg" width="900" alt=""></p>

## Install

**[Download the latest release →](https://github.com/tawaresachin/hermes-mobile-plugin/releases/latest)**

Every release includes a pure-Python `py3-none-any` wheel, an sdist, and `SHA256SUMS` checksums. CI builds and checks the version before publishing.

Install into the same Python environment your Hermes Agent uses (its venv). You need Python 3.10 or newer. On macOS there is no `pip` command, so use `python3 -m pip`.

```bash
python3 -m pip install hermes-mobile-plugin
# or from git / a release wheel:
# python3 -m pip install git+https://github.com/tawaresachin/hermes-mobile-plugin
# python3 -m pip install hermes_mobile_plugin-<ver>-py3-none-any.whl
hermes-mobile-plugin install # key, loopback bind, deploy, enable, runtime env, gateway, QR
hermes-mobile-plugin install --lan # opt in to 0.0.0.0 for plain-HTTP access on your Wi-Fi
hermes plugins list # should show: hermes-mobile-plugin enabled
```

`install` enables the plugin in Hermes' registry itself (`hermes plugins enable hermes-mobile-plugin`). A directory plugin stays inert until it is enabled, and without that step every `/api/mobile/*` route returns 404.

By default the gateway stays on the safe loopback bind, `platforms.api_server.extra.host = 127.0.0.1`. Reach the phone through an HTTPS tunnel such as Tailscale Serve or Cloudflare Tunnel. If you trust your local Wi-Fi, `hermes-mobile-plugin install --lan` sets `0.0.0.0` and prints a warning about unencrypted traffic. Install never overwrites a host you already set; an existing `host: 0.0.0.0` stays as it is on upgrade.

### HTTPS with Tailscale Serve (recommended)

Keep the gateway on `127.0.0.1:8642` and put HTTPS in front of it:

```bash
tailscale serve https / http://127.0.0.1:8642
```

Then add the public HTTPS URL to Hermes `config.yaml`:

```yaml
plugins:
  hermes-mobile-plugin:
    public_url: https://<machine>.<tailnet>.ts.net
```

`hermes-mobile-plugin qr` uses `public_url` as the main QR address and keeps the LAN and Tailscale addresses as fallbacks. Public URLs are validated: HTTPS only, and no credentials, query string, or fragment. Cloudflare Tunnel works the same way with a public hostname.

The plugin is pure Python, so the same wheel runs on Windows, macOS, Linux, and Termux. Native dependencies are resolved for each OS from PyPI at install time. Every release is published both on GitHub Releases (wheel, sdist, and `SHA256SUMS`) and on PyPI.

`install` copies the plugin into the Hermes home your agent actually uses (`~/.hermes` on Linux and Termux, XDG directories on macOS, `%LOCALAPPDATA%\hermes` on Windows) and restarts the gateway. Then install the [Hermes Mobile APK](https://github.com/tawaresachin/hermes-mobile/releases), open **Settings → QR Code**, and scan. The QR code contains an address your phone can reach over LAN, Tailscale, or another tunnel.

### Where the QR code lives

`install` writes the pairing page to `~/.hermes/plugins/hermes-mobile-plugin/qr_code.html` (`%LOCALAPPDATA%\hermes\plugins\hermes-mobile-plugin\qr_code.html` on Windows) and opens it in your browser so you can scan it right away. On a headless machine (SSH or a server), it prints the path instead and does not try to launch a text browser for a QR code nobody can scan.

To open or regenerate the page later, for example after your address changes:

```bash
hermes-mobile-plugin qr # regenerate and open it
hermes-mobile-plugin qr --no-browser # regenerate only, print the path
```

The page contains your API key, so it is written owner-only (`0600`). Treat it like the key itself: do not share it or post a screenshot. If a copy leaks, rotate the key. `install` creates a fresh key when the current one is weak or missing.

## What `install` sets up

`hermes-mobile-plugin install` checks each prerequisite and fixes what it can in place. It never overwrites your data.

| Step | What it does |
|---|---|
| **Checks config** | Shows warnings for things like a bad port type or a short key, without blocking the install. |
| **Creates the API key** | If `platforms.api_server.extra.key` or `API_SERVER_KEY` in `~/.hermes/.env` is missing or shorter than 16 characters, it generates a `secrets.token_urlsafe(48)` key and writes it to both places. The config is backed up as `.bak`, the `.env` line is replaced or appended, and files are `0600`. A strong existing key is kept. If one side has a weak key and the other has a strong one, the weak side is replaced with the strong one. |
| **Deploys the plugin files** | Copies the plugin into the Hermes plugins directory, replacing old copies. It also removes the pre-0.0.34 `plugins/hermes-mobile-qr` install, since Hermes registers a directory plugin by its manifest name and leaving the old copy would register a second plugin with colliding routes. |
| **Adds the plugin to the gateway's runtime environment** | On hermes-bootstrap hosts (Termux and proot), the gateway runs third-party packages from an isolated venv under `~/.hermes/installs/…/venv`, not from the toolchain interpreter. Install finds that environment (running gateway pidfile → `/proc/<pid>/exe` → in-process `sys.path` → newest-mtime scan) and makes it import this version: `ensurepip` if needed, `pip uninstall` for any stale copy, dependencies, then a `.pth` pointing at the deployed directory. This is the same fix `hermes update` applies. An older installed version is never treated as good enough. If there is no isolated environment, install says so in one line and continues. |
| **Enables the plugin** | Runs `hermes plugins enable hermes-mobile-plugin`. A deployed directory plugin does nothing until enabled, and every `/api/mobile/*` route returns 404. If the launcher cannot be found, install prints the command to run instead of failing. |
| **Generates the QR code** | Uses the current key and the host's real URL and port settings. It opens in your browser at the end unless you pass `--no-browser`; headless hosts skip it. |
| **Supervises the gateway** | Ensures the 24/7 watchdog exists before any restart. If install changed something (a new key, bind host, a plugin version change, or no previous deploy), it restarts the running gateway so it loads the new code. If nothing changed, the gateway is left alone. Install then waits up to 60 seconds for `/health` on the resolved port and regenerates the QR code. |

Port precedence is the same everywhere (`status`, watchdog, and QR): `platforms.api_server.extra.port`, then `API_SERVER_PORT`, then `8642`.

## CLI

```text
hermes-mobile-plugin install # set up and open the QR page (loopback bind; --lan for 0.0.0.0, --ip <addr> overrides the QR address, --no-browser to skip opening it)
hermes-mobile-plugin qr # show or regenerate the QR code (--no-browser)
hermes-mobile-plugin status # supervisor and gateway health
hermes-mobile-plugin supervisor # start the 24/7 watchdog (--stop to stop it)
```

## HTTP routes

All routes are mounted on the `api_server` platform and require the Bearer key. The mobile app is the client.

| Route | Purpose |
|---|---|
| `POST /api/audio/transcribe` · `POST /api/audio/speak` | Speech-to-text and text-to-speech. |
| `POST /api/audio/upload` · `GET /api/audio/download/{sid}/{name}` · `DELETE /api/audio/files/{sid}/{name}` | Attachments in both directions. |
| `GET /api/mobile/file` | Fetch files the agent created for MEDIA cards. |
| `GET /api/mobile/commands` · `POST /api/mobile/command/resolve` | Slash-command menu. |
| `GET /api/mobile/skills` · `PUT /api/mobile/skills/toggle` | Installed-skill manifest (fallback in the Settings panel) and skill toggling. |
| `GET /api/mobile/pty/info` · `GET /api/mobile/pty/ws` | Terminal: host shell info and the WebSocket carrying the PTY. |
| `GET/POST /api/mobile/agent-profiles` · `/active` · `/{name}` · `/{name}/soul` | Agent profiles: list/create/rename/delete, switch active, read/write soul files. |
| `GET /api/mobile/providers` · `POST /validate` · `/{endpoint_id}/activate` | Model providers list, validation, and activation. |
| `GET /api/mobile/capabilities/all` (+ `/plugins`, `/mcp-servers`, `/projects`, `/skills`) | Everything installed on the agent, for the Settings capabilities panel. |
| `GET /api/mobile/learning/graph` | Host learning-graph data for the Settings panel. |
| `GET /api/mobile/context-usage` · `GET /api/mobile/context-window` | Context meter. |
| `GET /api/mobile/update/check` · `POST /api/mobile/update/apply` · `GET /api/mobile/update/version` | Server self-update. |
| `GET /api/mobile/kanban/board` · `/mode` · `/boards` · `/assignees` | Kanban board state. `PUT /mode` toggles the agent-side Kanban mode. |
| `POST /api/mobile/kanban/tasks` · `GET /tasks/{id}` · `POST /tasks/{id}/comments` · `POST /tasks/{id}/actions` · `GET /events` | Create, track, comment on, and act on board tasks. `/events` is the notification cursor. |
| `GET /api/system/status` · `POST /api/system/awake` | Host status and keep-awake. |
| `POST /api/diag/log` · `GET /api/audio/health` | Crash reports and liveness. |
| `POST /api/mobile/pair/claim` | Claim a one-time pair code (`{code, device_name}`) and receive a device token. This endpoint is unauthenticated by design and rate-limited; pair codes are only created by the loopback `/pair` page. |
| `GET /api/mobile/devices` | List paired devices. Requires auth. |
| `DELETE /api/mobile/devices/{device_id}` | Revoke a paired device. Requires auth. |
| `GET /api/mobile/events` | WebSocket event stream (plugin ≥ 0.1.0): `turn-completed`, `approval-requested`, `session-created`, `kanban-task-changed`. Requires auth; one client (a newer connection replaces the old). Payloads are plaintext JSON over your own gateway/TLS connection — there is no cloud relay. |

## Cross-platform support

The plugin runs wherever Hermes Agent runs: Windows, macOS, Linux, and Termux/Android. It handles process detachment, single-instance locks, launcher lookup (including `hermes.exe`), and keep-awake (termux-wake-lock, caffeine, PowerShell) separately on each platform. Where a mechanism does not exist, it says so rather than pretending it succeeded. The test suite covers the platform-specific code and the scripted install paths.

**Termux note:** the shell installer skips pip there because it can trigger NDK toolchain builds. Hermes Agent's Termux environment needs to provide `pyyaml`, `qrcode`, and `aiohttp`; the standard agent install does.

## Development

```bash
git clone https://github.com/tawaresachin/hermes-mobile-plugin.git
cd hermes-mobile-plugin
pip install -e ".[dev]"
PYTHONPATH=src pytest
```

CI (`.github/workflows/ci.yml`) runs the suite on Ubuntu, macOS, and Windows on every push. It also does sandboxed end-to-end dry runs of `install.sh` (Linux and macOS, including the Termux path that skips pip) and `install.bat` (Windows, with a fake venv and redirected home). On version tags, CI builds the wheel, checks that the bundled manifest matches the tag, and attaches it to the release.

Releases use tags like `v<version>`. `plugin.yaml` is the only place the version is set; `PLUGIN_VERSION` derives from it so packaging metadata cannot drift.

## Config writes and plugin manifest

- Install preserves comments and key order in `config.yaml` when `ruamel.yaml` is available, which it is by default. Without `ruamel.yaml`, it falls back to `yaml.safe_dump`, which can drop comments. A one-time `.bak` backup is always written before the first change, and the rewritten file is `0600` on POSIX.
- Both manifests require Hermes `>=0.23.6`. `hermes_min_version` has been removed; `version` is still the plugin's own release version.

## Troubleshooting

| Symptom | Fix |
|---|---|
| App connects, but `/api/mobile/*` returns 404 | `hermes plugins list` must show `hermes-mobile-plugin` **enabled** — re-run `hermes-mobile-plugin install`. After installing or upgrading, restart the gateway (`hermes gateway restart`): a running gateway keeps serving the plugin version it started with, and hot-rewiring new routes onto it fails silently |
| Kanban Mode is greyed out in the app | Your Hermes Agent build doesn't expose Kanban yet (the plugin's `/api/mobile/kanban/*` routes return 404). Update Hermes Agent, then restart the gateway |
| Lost the QR pairing page | `hermes-mobile-plugin qr` regenerates and re-opens it |

## License

MIT © 2026 Sachin Taware.
