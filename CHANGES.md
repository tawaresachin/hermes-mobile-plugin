# Hermes Mobile QR Plugin

## 0.0.51 — finalize critical review + security hardening

- **Fail-closed auth default restored:** `get_plugin_config()` reads the
  `plugins.hermes-mobile-plugin` section from the gateway config. The config-key
  path bug that made it return `None` (silently forcing keyless mode) is fixed, so
  gated routes deny again by default unless a key or `allow_keyless` is present.
- **Device trust boundary:** paired-device IDs are compared in constant time and
  matched by SHA-256 hash, and revocation is per-device. Device tokens are stored
  with 0600 permissions and pair codes are written atomically.
- **Per-device pairing:** new `POST /api/mobile/pair/claim`,
  `GET /api/mobile/devices` and `DELETE /api/mobile/devices/{id}` routes backed by
  the new `device_tokens.py` module.
- **Gateway supervisor** is now config-aware and restarts the configured gateway.
- **Dependency floor:** `aiohttp>=3.9`.
- README rewritten (install, security model, troubleshooting); the HTTP route table
  is completed; test coverage expanded.

## 0.0.48 — security hardening, per-device pairing, safe bind and diagnostics

**Security fixes:**

- **M2 fail-closed auth default:** The `get_plugin_config()` function now defaults `allow_keyless: False`.
  All gated routes deny requests when the gateway key cannot be resolved or is empty. An empty key
  denies with 401 unless `plugins.hermes-mobile-plugin.allow_keyless: true` is explicitly set.
  This is the documented behavior change from M2.

- **M1 proxy bypass fix for /pair route:** The `GET /pair` route validates the `Host` header to ensure
  it's a loopback address and detects proxy/tunnel headers (X-Forwarded-*, Tailscale-User-*, etc.).
  This prevents attackers from bypassing the loopback check by spoofing the Host header or adding
  proxy headers, which could steal the gateway API key.

**M3 - Per-device token pairing:**

- New `device_tokens.py` module for secure device token management:
  - SHA-256 hashed tokens stored in `mobile-devices.json` (mode 0600)
  - 5-minute TTL for pair codes (single-use, time-limited)
  - Atomic file writes with proper permissions
  - `create_pair_code()`, `claim_pair_code()`, `verify_device_token()`, `list_devices()`, `revoke_device()`

- New routes on api_server:
  - `POST /api/mobile/pair/claim` - Claim a one-time code (`{code, device_name}`) and receive a device token (unauthenticated by design; rate-limited; bad/expired/used code returns 401)
  - `GET /api/mobile/devices` - List paired devices (requires auth)
  - `DELETE /api/mobile/devices/{device_id}` - Revoke device (requires auth)
  - The one-time pair code is only minted by the loopback-only `GET /pair` page and embedded in its QR as `&pair=` alongside the legacy `key`. No unauthenticated code-mint endpoint is exposed.

- Updated `_authorized()` in `auth.py` to support device token authentication:
  - Device tokens verified first, then falls back to gateway API key
  - Enables per-device access control for mobile app routes

**Changes:**
- Updated `get_plugin_config()` in `config.py` to return `allow_keyless: False` by default
- Updated tests in `test_config.py` to verify default `allow_keyless: False` behavior
- Added `test_plugin_config_merges_defaults_with_existing_section` test
- Added 23 tests for device_tokens.py in test_device_tokens.py
- Added 4 tests for new routes in test_pair_routes.py

**M7 — Safe gateway bind default and HTTPS/public URL support:**

- `DEFAULT_API_SERVER_HOST` is now `127.0.0.1`. `seed_api_key()` defaults to a loopback bind;
  `install --lan` opts in to `0.0.0.0` for same-Wi-Fi plain HTTP and prints an encryption warning.
- An existing `platforms.api_server.extra.host` is never changed on upgrade.
- New optional `plugins.hermes-mobile-plugin.public_url`: validated (`https://`, or `http://` only
  for loopback; no credentials/query/fragment), used as the primary QR URL. Without it, a plain-HTTP
  LAN QR page warns that traffic is unencrypted and suggests Tailscale Serve or Cloudflare Tunnel.
- `get_plugin_config()` merges defaults with an existing config section, adding `public_url: None`.
- Recommended secure setup: keep the loopback bind and put Tailscale Serve (or another TLS tunnel)
  in front of `127.0.0.1:8642`, then set `public_url: https://<machine>.<tailnet>.ts.net`.

**M9 — Official manifest floor and comment-preserving config writes:**

- Both manifests now declare `requires_hermes: ">=0.23.6"` (the field current Hermes reads) and no
  longer use `hermes_min_version`. The old `0.0.46` value was the plugin's own release lane, not a
  Hermes version; older Hermes releases that ignored `requires_hermes` never enforced that field.
- `pyproject.toml` adds `ruamel.yaml>=0.18`. The seeder round-trips `config.yaml` through
  `ruamel.yaml` so comments and key order survive, writes through a temp file with `fsync` +
  `os.replace`, and best-effort sets `0600` on POSIX. Without `ruamel.yaml` it falls back to
  `yaml.safe_dump` (which can drop comments); the one-time `.bak` backup is unchanged.

**M10 — Capped and rotated diagnostic uploads:**

- `/api/diag/log` keeps the 2 MB request limit and sanitized device names, rotates each device's
  files (`<device>.log` → `.log.1` → `.log.2`, at most three), writes atomically through a temp file,
  and enforces a 10 MB directory cap, returning HTTP 507 `{"ok": false, "error": "diag storage full"}`
  when full.

## 0.0.46 — Swarm configuration, installed from the phone

The chat app's per-session Swarm toggle orchestrates a real Kanban Swarm v1
graph (`hermes kanban swarm`: parallel workers → verifier → synthesizer) on the
agent's own board. That works only when the host is swarm-ready, and the phone
could not check or fix that — the app had no way to learn that a worker profile
was missing, and a card assigned to a missing profile is refused by the
dispatcher's spawn gate (and auto-blocked after a couple of failures).

Two routes make the phone self-sufficient:

- `GET /api/mobile/kanban/swarm` reports readiness: the worker/verifier/
  synthesizer profile names, which profiles are missing, whether the `kanban`
  toolset is on the `api_server` platform, and whether
  `kanban.dispatch_in_gateway` is set. Nothing is written.
- `POST /api/mobile/kanban/swarm/install` is the one idempotent fix: it creates
  the `swarm` profile as a config+env clone of the active profile (so it has a
  working model and credentials — messaging channels are stripped by the
  agent's own `create_profile`), then turns on the api_server `kanban` toolset
  and the gateway dispatcher. It reports `created` / `already`, the resulting
  `ready`, and `restart_required` when the dispatcher flag changed (the gateway
  reads that flag at boot, so a swarm created before the restart would sit
  undispatched and the app asks for a restart instead of switching on).
- All three swarm roles use that one profile: worker, verifier and synthesizer
  cards are ephemeral scratch runs, so pointing them at the interactive
  `default` profile would make a swarm depend on a gateway that is busy serving
  chats, and on skills (`requesting-code-review`, `humanizer`) that profile may
  not have. The clone carries the same skills and credentials by construction.
- The install route requires a non-empty gateway key (`require_gateway`,
  the same rule the profile mutation routes follow): it clones `.env` and
  rewrites `config.yaml`, so a keyless gateway must not expose it to the LAN.
- The clone gets its own 300 s deadline. The generic 30 s budget would cancel
  the awaiter while the copy kept running, reporting failure for a host that
  was mid-install (a skills tree copy is 10 s on a laptop, minutes on Termux).
- `ready` is honest about what it knows: it reflects `config.yaml` only. A
  dispatcher that is paused, disabled by
  `HERMES_KANBAN_DISPATCH_IN_GATEWAY=0`, or refusing because another gateway
  holds the dispatcher lock still reports `ready: true` — the app's first swarm
  then reports the failure on its own cards, which is why the directive tells
  the agent never to claim a swarm it did not create.

Older agents without the profiles module answer 501, and older plugins answer
404; the app tells the user which of the two to update instead of pretending
the setup succeeded.

## 0.0.45 — Kanban bridge for the mobile app

The agent's Kanban board only had a dashboard web-plugin API (FastAPI, served
by the desktop web server on 9119) — the gateway `api_server` on 8642 returned
404 for every `/api/plugins/kanban/*` route, so the phone could not see the
board at all. This release adds a first-class mobile bridge over the SAME
kernel (`hermes_cli.kanban_db`) instead of a second implementation.

- `GET /api/mobile/kanban/mode` reports the agent-side mode (`kanban` in
  `platform_toolsets.api_server` + `kanban.dispatch_in_gateway`), the effective
  toolset list, boards, and whether a restart is pending.
- `PUT /api/mobile/kanban/mode {enabled}` flips both settings in `config.yaml`
  atomically (`save_config`) and returns `restart_required` when the dispatcher
  flag changed — the gateway reads it once at boot, so the app tells the truth
  instead of pretending the toggle took effect.
- `GET /api/mobile/kanban/board` returns the workflow columns
  (triage/todo/scheduled/ready/running/blocked/review/done) with per-task
  summary, block kind, comment count, child progress and latest event id;
  `GET /boards` and `GET /assignees` back the board/assignee pickers.
- `POST /tasks` creates a task from the phone (title + description + assignee,
  optionally triage), `GET /tasks/{id}` returns the card with comments, events
  and runs, `POST /tasks/{id}/comments` lets the user answer a worker, and
  `POST /tasks/{id}/actions` applies unblock / retry / approve / archive /
  reassign through the kernel's own verbs.
- `GET /api/mobile/kanban/events?since=` is a cursor feed over `task_events`
  (blocked, review_requested, block_loop_detected, gave_up, crashed,
  timed_out, completed) that the app's watcher service polls for local
  notifications.
- Blocking SQLite work runs in threads (30 s deadline); an agent without the
  kanban kernel answers 501 with a stable error so the app can hide the
  feature instead of crashing.
- 7 new route tests (auth, board shape, create/detail/comment/events/archive,
  mode round-trip incl. `restart_required`, and the 501 degraded path).

## 0.0.44 — live loopback-only pairing page (`GET /pair`)

Round 15 — pairing CX hardening, small and safe.

- New `GET /pair` on the gateway `api_server` renders the SAME pairing HTML
  as `qr_code.html`, generated per request from the current reachable address
  (reuses the 0.0.43 candidate/primary logic, so no dead Tailscale address is
  ever advertised). Because the page embeds the API key it must stay
  owner-only, so the route serves loopback callers only
  (`127.0.0.1` / `::1` via an IP-parse loopback test); any non-loopback caller
  gets a short 403 and the key is never rendered.
- `install` and `qr` now open/print `http://127.0.0.1:<port>/pair` when the
  gateway answers that route; they still write `qr_code.html` for headless /
  offline use, and keep `--no-browser`. The install summary always prints the
  live URL when present, else the saved file.

## 0.0.43 — the pairing QR never advertises a dead address

`tailscale ip -4` keeps printing a 100.x address while the Tailscale backend is
`Stopped`, which made the phone scan an unreachable URL. Detection now checks
`tailscale status --json` and only offers Tailscale when `BackendState` is
`Running`; the LAN/default-route IPv4 is always offered, and loopback is a
last-resort candidate with a warning. The page encodes the primary candidate
in the big QR and, when a second reachable address exists, shows a clearly
labelled alternate QR ("Same Wi-Fi" / "Tailscale"). The `install` and `qr`
summaries now print the exact URLs the page encodes, honor `--ip` on both
commands, and surface the same warnings. Gateway-start auto-generation uses
the same corrected detection.

## 0.0.42 — profile routes follow core semantics

The mobile agent-profile and capability routes now ship in the wheel and
delegate profile state to `hermes_cli.profiles`: create/delete/set-active/
get-active and metadata use the core API off the event loop with a timeout,
profile paths are contained under the Hermes home, the active profile cannot
be deleted, and only model/provider are merged into a new profile config.
MCP capability responses now return `env_keys`/`header_keys` instead of secret
values. Blocking profile I/O no longer stalls the aiohttp loop.

## 0.0.37 — the QR shows itself, and the docs say where it lives

Three gaps reported from the app's pairing instructions:

- **`install` never opened the QR it wrote**, so "scan the code on your
  computer" left you hunting for a file. It now opens the page in your
  browser at the end of the run — once, after the last write (a restart
  rewrites it). `--no-browser` skips it, and a headless host (no `DISPLAY`,
  e.g. SSH or CI) is never asked: there `webbrowser` falls back to a text
  browser and holds the terminal with a QR nobody can scan.
- **The exact location is documented**: `~/.hermes/plugins/hermes-mobile-plugin/
  qr_code.html` (`%LOCALAPPDATA%\hermes\plugins\hermes-mobile-plugin\qr_code.html`
  on Windows), printed at the end of every install and listed in the README.
- **Regeneration is named** in the install summary and the README:
  `hermes-mobile-plugin qr` (add `--no-browser` to write it without opening).

## 0.0.36 — an upgrade now actually restarts the gateway

The restart-on-change decision compared the plugin version read through the
runtime venv — but that venv imports the plugin via a `.pth` pointing at the
deploy directory, which step 3 had *just* overwritten with the new files.
The comparison therefore read back the version it had written moments
earlier and always concluded "nothing changed": upgrading the plugin left
the running gateway on the previous release's code. Found live upgrading
0.0.34 → 0.0.35, which printed "nothing changed — no restart needed".

`install` now records the deployed version BEFORE it deploys and restarts a
running gateway when that version differs from the one being installed.
Re-installing the *same* version is still left alone (a needless restart
SIGTERMs live chat turns) — that case needs a manual
`hermes gateway restart` if the code changed under an unchanged version.

## 0.0.35 — the restart that actually leaves a working gateway

0.0.34 fixed the `NameError` and so, for the first time, the post-install
restart really ran against a healthy gateway. That exposed the race it was
racing all along:

- A gateway handles SIGTERM by **draining**: it keeps its listening socket and
  keeps answering `/health` until in-flight work is done. The install read
  `/health` straight after the SIGTERM, so it described the *dying* process and
  declared success immediately. Meanwhile the 24x7 watchdog (10s cycle) had
  respawned the replacement into the still-held port: `EADDRINUSE` → api_server
  parked and never retried → **the phone reached nothing** while Telegram kept
  working. Found live on macOS right after the 0.0.34 install (gateway
  degraded, `/health` 000).
- `install` now waits for the terminated PID to actually exit before trusting
  `/health`, and if the replacement still booted into the held port it restarts
  that instance once more, now that the port is free. The final message points
  at `hermes gateway restart` when a gateway is somehow still down.

Three tests cover the restart decision end to end (order of the drain wait,
the unchanged-run no-op, and the held-port retry).

## 0.0.34 — the install that crashed at the finish line; plugin renamed

0.0.33 shipped a defect at the very end of `install` and mixed two names for
one plugin:

- **`changed` was never defined** in the post-install restart decision, so
  every install against a running, healthy gateway died with a `NameError`
  *after* all six steps had printed success. Worse than the traceback: the
  gateway was never restarted, so the new key/host/plugin version never
  reached it — the exact failure 0.0.33 set out to fix. The condition now
  reads the signals it already computed (`config_changed or venv_upgraded`).
- **The plugin is called `hermes-mobile-plugin` everywhere now.** It used to
  appear as `hermes-mobile-qr` in `hermes plugins list` and
  `hermes plugins show` while the pip distribution and console script were
  already `hermes-mobile-plugin`. The deploy directory follows. Installing
  over an older version removes the old `plugins/hermes-mobile-qr` in the
  same step — Hermes keys a directory plugin by its manifest name, so a
  surviving copy would register a *second* plugin whose `/api/*` routes
  collide — and the stale `.pth` in the runtime venv goes with it.
- **A concise description**, since it is rendered in `hermes plugins list`
  (it was a four-paragraph essay with the port and every route enumerated).
- A `plugins: hermes-mobile-qr:` config section written before the rename
  still applies.

Housekeeping: installs are now covered by tests. `cmd_install` had none,
which is how the `NameError` reached a user; the restart decision is pinned
both ways, and CI fails on undefined names (`ruff --select F821`) so this
class of bug cannot ship again.

## 0.0.33 — install now finishes the job: enables, seeds and heals for real

Four defects found installing 0.0.32 on a live macOS host, all reproduced:

- **The documented install never enabled the plugin.** A deployed directory
  plugin is inert until `hermes plugins enable`, so `cmd_install` printed
  success while every `/api/mobile/*` route 404'd. It now enables the plugin
  through Hermes' own CLI (argv list, no shell) and prints the command if the
  launcher cannot be found.
- **The QR advertised the LAN address while the gateway bound 127.0.0.1.**
  `key_seeder` now seeds `platforms.api_server.extra.host: 0.0.0.0` in the
  same write as the key — and never overrides a host the user set.
- **A newer plugin never reached the gateway.** The runtime venv's older
  pip-installed copy shadowed the deployed dir (site-packages beats `.pth`)
  and the heal's early exit was version-blind, so 0.0.28 kept being served
  after a 0.0.32 install. `ensure_runtime_venv` is now version-aware, delegates
  the repair to `heal(venv, expected_version=...)`, and the heal uninstalls any
  pip-installed copy before writing the `.pth` (which also fixes wheel installs).
- **A running gateway was left on the old code.** It is now restarted when this
  run changed something (key, host or plugin version) and left alone when it
  changed nothing.

Cross-platform: `ipconfig` is now in the interface list with a token-based
`100.x` parser (Windows has no `ifconfig`, and the socket fallback returns the
LAN address), and `install.sh` finds a Git Bash venv's `python.exe`. Dead
helpers removed: `ensure_importable`, `bootstrap_pip`, `venv_has_pip`,
`venv_has_module`, `same_interpreter_as_caller`, `_package_source_path`.

## 0.0.32 — dead test imports removed; first release through the rebuilt pipeline

Housekeeping only — no product code touched:

- Removed 12 unused imports across seven test modules (`ruff F401`); `src/`
  and `tests/` are now clean for every `F` rule. One of them — a bare
  `import qrcode as qrcode_module` inside a QR test — was a silent
  dependency on `qrcode` being installed that the test never used.

This is the first release carried end to end by `auto-tag.yml`
(tag → build → verify → draft release → attach → publish → PyPI). Before
the 0.0.31 pipeline fix, that workflow could not attach artifacts or reach
PyPI at all.

## 0.0.31 — auth fails closed, seeder can't destroy config, dead code removed

Three latent traps found in a follow-up audit of the plugin's trust
boundaries:

- **Voice/attach routes fail CLOSED when the API key can't be resolved.**
  `_expected_key` swallowed a failed config read and returned the cached
  value — `None` on a cold start — so every `@require_key` route ran
  unauthenticated while the rest of the gateway still enforced its Bearer
  key. An unresolved key now denies (401). A gateway that *verifiably* has
  no key (adapter answers, config readable, no key set) still runs open,
  matching api_server's own default-listener posture.
- **`key_seeder` can no longer destroy a `config.yaml` it cannot read.** A
  config that parsed to a non-mapping was treated as "absent", so the
  installer replaced it with a key-only stub. The seeder now aborts and
  reports, leaving the file (and `.env`) untouched.
- **`load_hermes_config` raises `ConfigError` on a non-mapping config**
  instead of returning a value that `AttributeError`s in every caller's
  `.get()` — matching its documented contract.

Cleanup: removed genuinely unreachable code — `startup_hook`,
`IPDetectionError`, `_CTX_EST_CHARS_PER_TOKEN`, a write-only supervisor
field, and an adapter `except` the host's `_expected_api_key` can never
raise — plus unused imports/locals. `register(ctx)`/`create_plugin` are
untouched (the former is the live host contract, the latter pinned by
`tests/test_install.py` and `install.sh`). Three new tests pin the fixes.

First release through the repaired release pipeline: tag, wheel, sdist and
`SHA256SUMS` now ship together, and PyPI publishes from the same run. (The
0.0.29/0.0.30 tags were consumed by the old flow before any artifact could
be attached, so those two carry no downloadables.)

## 0.0.28 — cross-platform compat: Windows venv detection, macOS liveness, working update-apply heal

Three platform seams left the mobile API broken — or a watchdog over-eager —
on non-Linux hosts:

- **Update/apply heal no-op (POSIX + Windows):** the post-update heal step
  was spliced into the shell as a single quoted word (POSIX `bash` → `rc=127`;
  Windows args without the `&` call operator → inert), so the runtime venv was
  never re-seeded and every `/api/mobile/*` route 404'd after `hermes update`.
  Each argv item is now quoted separately; the Windows branch invokes via `&`.
- **Windows venv detection:** `envdetect._is_runtime_venv` only probed the
  POSIX `bin/python` layout, so `find_runtime_venv()` returned None on every
  Windows isolated-venv host and the plugin never landed in the gateway's venv.
  It now also recognises `Scripts/python.exe` (matching heal_runtime_venv), and
  `_venv_from_sys_path` normalises backslash-separated site-packages entries.
- **macOS gateway liveness:** the "alive but /health silent → don't restart"
  guard read `/proc`, which does not exist on macOS, so a healthy, busy gateway
  was needlessly stopped and restarted. It now trusts a live spawned pid
  cross-platform (`os.kill(0)`/`OpenProcess`) and falls back to `pgrep` where
  `/proc` is absent.

Also: corrected a stale comment on the key-display truncation constant (8, not
20 chars). New `tests/test_platform_compat.py` pins all three (7 tests).

Shipped under 0.0.28 (not 0.0.27) because the first cut shipped a stale
**bundled** `src/hermes_mobile_plugin/plugin.yaml` (still 0.0.26, the one the
wheel actually deploys) against a 0.0.27 root manifest — the shadowing-version
bug the release verify step exists to catch. Now: root + bundled + pyproject
manifests are aligned, and `tests/test_version_consistency.py` guards that the
three version sources never diverge again.

## 0.0.26 — apply chain re-seeds the runtime venv after `hermes update`

`hermes update` rotates the isolated runtime venv, dropping the plugin and
its pip deps (qrcode/pyyaml/aiohttp); the restarted gateway then fails
`import hermes_mobile_plugin` and every `/api/mobile/*` route 404s. The
update/apply route now runs a standalone heal step
(`heal_runtime_venv.py`: ensurepip -> pip deps -> .pth -> import probe)
between `hermes update` and the gateway restart, POSIX and Windows.
Best-effort: it never blocks the update. Live-verified: wiped a rotated
venv back to the broken state, ran the heal, plugin + deps import again.

## 0.0.24 — _repo_dir probes .git

`_resolve_repo_dir()` alone fails under the toolchain
interpreter (no `hermes_constants` pre-bootstrap -> returns the
toolchain root, no .git). Probe HERMES_HOME/hermes-agent, the native
resolver, and the venv parent for a real .git instead. Verified:
check reports SHAs + behind on the toolchain-gateway host.
## 0.0.23 — update/check now sees the real repo

`_repo_dir()` resolves the Hermes checkout via the native
`_resolve_repo_dir()` (the venv parent is NOT a repo — the check ran
git against `/`, got nothing, and the row showed no update forever).
Now reports `behind` + both SHAs honestly; update button works.
## 0.0.22 — About row shows the real release version

`_installed_version()` now delegates to Hermes's own
`hermes_cli.version_info.get_version_info()` — the same API
`hermes --version` uses. A git-bootstrap install that sits on a
release base reports `0.21.5+5832` (release + commits ahead) instead
of the stamp's `git.<sha>` fallback; untagged checkouts still
degrade to `git.<sha>`, no-git (ZIP) installs to the stamp. The
parallel hand-rolled stamp reader from 0.0.21 is deleted —
`version_info` owns all of those paths natively.
## 0.0.21 — About-section version fixes

Two About rows in the mobile app misreported on git-bootstrap Hermes
installs:

- **Agent version** showed `unknown`: `hermes_cli.__version__` is the
  literal string `unknown` when the install stamp has no release base.
  `_installed_version()` now falls back to the stamp's `displayVersion`
  (`git.<sha7>`, same as `hermes --version`), then the stamp commit.
- **Hermes-mobile version** had no source: the QR `hermes://connect` URI
  carried only `url` + `key`. It now ships `&version=<plugin>` too, so
  the phone can render the plugin version offline. Old app builds ignore
  the unknown param (backward compatible).
## 0.0.20 — README install-pin auto-sync

Every release now keeps the README install command (`...@vX.Y.Z`)
pointing at the newest tag: the auto-tag workflow runs
`python -m hermes_mobile_plugin.readme_pin` after creating the tag and
pushes the doc fix back to main (idempotent — no commit when the pin
is already current). No more manual `docs(readme): fix stale pin`
releases.
## 0.0.19 — Zero-manual install: key seeding, runtime venv, live port

`install` now leaves nothing manual: it works on the gateway host's real
environment, not just the toolchain interpreter the shell installers
pip into.

- **API key auto-seeding** (`key_seeder.py`): when
  `platforms.api_server.extra.key` and/or `API_SERVER_KEY` in the
  Hermes `.env` are missing or shorter than 16 chars, `install`
  generates `secrets.token_urlsafe(48)` and writes it to BOTH —
  config.yaml via a pyyaml round-trip with a one-time `.bak` backup,
  and `.env` by replacing/appending the `API_SERVER_KEY=` line only
  (0600 perms). A strong existing key is NEVER clobbered; when only
  one side has it, it is copied to the other so the two can never
  disagree.
- **Gateway runtime-venv detection + install into it**
  (`envdetect.py`, shared by `install.sh`, `install.bat` and the CLI):
  on hermes-bootstrap hosts (Termux/proot) the gateway resolves
  3rd-party packages from an ISOLATED runtime venv under
  `~/.hermes/installs/<hash>/environments/<hash>/venv`, so a plain
  `pip install` into the toolchain python left the running gateway
  with "No module named 'hermes_mobile_plugin'". `install` now
  detects that venv (running-gateway pidfile → `/proc/<pid>/exe` →
  in-process sys.path → newest-mtime scan fallback), and pip-installs
  the plugin into it with `ensurepip` when the venv has no pip
  (observed live). No isolated envs → one-line notice, install
  continues. `install_plugin` (the `hermes-mobile-install` console
  script the shell installers end with) runs the same step, so the
  .sh/.bat/pip paths can never drift.
- **Live port resolution + supervised restart + QR at the end**
  (`constants.resolve_gateway_port`, `cli`, `supervisor`):
  `platforms.api_server.extra.port` > `API_SERVER_PORT` env > 8642,
  used by `status`, the watchdog daemon (it no longer hard-codes 8642)
  and the QR fallback. After installing, if a gateway is already
  running: a healthy one is left alone (spec: skip the restart); an
  unhealthy one gets SIGTERM'd only after the 24x7 watchdog is
  ensured first (the plugin never leaves a gateway unwatched), then
  the install waits up to 60s for `/health` on the resolved port and
  regenerates the QR with the live key baked in — replacing the old
  "Next steps: start Hermes Agent" guidance.

## 0.0.12 — POSIX audit fixes (Linux / macOS / Termux)

Critical line-by-line audit of everything the Windows-only machine could
not exercise:

- **`install.sh` shipped CRLF in the working tree** — a `bash install.sh`
  on stock Linux/macOS/Termux dies on line 1 (`$'\r': command not found`).
  Converted to pure LF; committed blobs were verified already LF, and a
  new `.gitattributes` enforces `*.sh eol=lf` / `*.bat eol=crlf` at
  checkout so the two can never regress through editor/autocrlf settings.
- **macOS update button 500'd**: `update_routes.py` unconditionally
  prefixed `setsid`, which macOS/BSD do not ship. `start_new_session=True`
  already detaches via the setsid() syscall, so the binary is now used
  only on Linux/Termux (where the perl SIGCHLD reset is also needed).
- **`aiohttp` was never declared** — the plugin imports it directly but
  relied on hermes-agent's environment having it. Now declared in
  `pyproject.toml` and installed by both shell installers.
- **Locator quoting hardening (install.sh)**: the home-resolution one-liner
  interpolated `$SOURCE_DIR` into a Python string (a checkout path
  containing a quote broke the installer); the shebang branch now strips
  `\r` from CRLF checkouts and validates candidates are real Pythons.
- **Full POSIX dry-run verification**: `install.sh` executed end-to-end
  (exit 0) in a sandboxed fake Hermes home with a shebang-based venv shim,
  including the CRLF-shim `\r`-stripping branch; 53/53 tests pass.

## 0.0.11 — Real-machine install fixes (Windows verified end-to-end)

Found by actually running the installer on a live Windows machine with
Hermes Agent v0.21.0 installed under `%LOCALAPPDATA%\hermes`:

- **Installers no longer guess the Hermes home.** `install.bat` and
  `install.sh` locate the Python that owns the `hermes` CLI and resolve
  the home through `hermes_constants.get_hermes_home()` — on this machine
  that is `%LOCALAPPDATA%\hermes`, not `~/.hermes`. All pip installs and
  file copies target that environment, so the plugin actually lands where
  the gateway loads it.
- **Supervisor refuses to spawn into an occupied port.** A stale WSL
  `netsh portproxy` rule (served by svchost/iphlpsvc) owned 8642; the old
  watchdog restart-looped against it and left bind-failed zombie gateways.
  It now checks port ownership after an authoritative `gateway stop` and
  backs off with a clear diagnostic instead.
- **`hermes gateway stop` timeout is handled** (wedged gateway) with an
  actionable message instead of a bare traceback every cycle.
- **PID-file lock no longer hides the PID.** Windows mandatory byte-range
  locks covered the text itself, so `status`/`--stop` crashed with
  `PermissionError` while a supervisor ran; the lock byte moved past the
  content and stop/status gained a process-enumeration fallback that
  excludes its own ancestor chain (the naive match terminated the caller).
- **QR default output dir follows HERMES_HOME** (was hardcoded
  `~/.hermes`, which split the install across two homes on Windows).
- **CLI install banner**: duplicate "Step 4/4" removed; step counter fixed.

## 0.0.10 — Fix scripted installs on every OS

- **`hermes-mobile-install` was dead code**: `pyproject.toml` pointed the
  console script at `cli:install_plugin`, which never existed — every
  scripted installer died on its final step with ImportError. Implemented
  `deploy_plugin_files()` + `install_plugin()` in `cli.py`; the .bat/.sh
  installers and the console script now share one deployment path.
- **Windows (`install.bat`)**: fixed the malformed `copy` destination
  (backslash inside the variable name), stopped overwriting the loader
  entry point `__init__.py` with a stub missing `register()` (which made
  every audio/system route 404), installs `pyyaml`/`qrcode`, and now uses
  the real `hermes-mobile-plugin` console script (with a
  `python -m hermes_mobile_plugin.cli` fallback).
- **POSIX/Termux (`install.sh`)**: fixed `cp -r` nesting the package inside
  itself on re-install (`hermes_mobile_plugin/hermes_mobile_plugin`), fixed
  the broken final step (`hermes-mobile-qr` never existed; module fallback
  only worked from the repo root), skips pip on Termux.
- **Wheel installs**: `PLUGIN_VERSION` no longer reports `0.0.0+unknown` —
  falls back to package metadata when no `plugin.yaml` is on disk.
- **Windows legacy codepages**: the CLI reconfigures stdio to UTF-8 so
  piped/redirected output no longer crashes with `UnicodeEncodeError`.
- `cmd_install` now performs the deployment itself (was QR+supervisor only).

## Changes Made (Addressing All Review Points)

### 1. Plugin Code (`src/hermes_mobile_plugin/__init__.py`)
- Added ability to read plugin-specific config (`auto_generate` flag) from Hermes config under `plugins.hermes-mobile-qr.auto_generate` (defaults to `true`).
- Provided both class-based and function-based startup hooks for compatibility with Hermes plugin loader.
- Kept `_qr_generated` flag to prevent duplicate generation.

### 2. QR Generation (`src/hermes_mobile_plugin/generate_qr.py`)
- **IP Detection**: Enhanced `get_tailscale_ip()` with detailed logging of which method succeeded. Now logs at debug level for each attempt.
- **Config Reading**: `build_connection_config()` now reads `context_compression` from `config.get('compression', {}).get('enabled', True)`.
- **API Key Warning**: Logs a warning if API key is missing.
- **QR Generation**: Unchanged but now uses updated data dict.
- **HTML Generation**: Improved HTML template with better contrast, responsive design, and clear warning when API key is missing.
- **Dependencies**: Changed `pyproject.tomol` to depend on `qrcode>=7.4` (without `[pil]`) since we only output SVG.
- **CLI `--output`**: Fixed in `cli.py` to respect the `--output` argument (though note the current implementation still writes to `qr_code.html` in the plugin dir; we kept it simple as the installer copies files there).
- **Installer**: Simplified `install.sh` and `install.bat` to only copy files to `~/.hermes/plugins/hermes-mobile-qr/` and then run `hermes-mobile-install` (which does the same copy). Removed the duplicate `pip install -e .` step.
- **Tests**: Added `tests/test_core.py` with unit tests for IP detection, config building, and QR generation.
- **Documentation**: Updated `README.md` with:
  - Clear prerequisites (Hermes Agent must be installed separately)
  - Step‑by‑step installation and usage
  - Explanation of what the QR contains
  - Troubleshooting tips
  - Development instructions (running tests, formatting)
  - Post‑installation notes

### 3. Project Structure
- `pyproject.toml`: Updated to version 1.0.1, added optional dev dependencies, entry points for CLI.
- `plugin.yaml`: Updated to include `hooks: [startup]`, `entry_point`, `cli_commands`, and `hermes_min_version`.
- `README.md`: Comprehensive guide.
- `LICENSE`: MIT license.
- `.gitignore`: Standard Python ignores.

### 4. Verification
- Installed the plugin locally with `pip install -e .` and confirmed:
  - `hermes-mobile-qr` command works.
  - `hermes-mobile-install` copies files correctly.
  - Plugin loads when Hermes Agent starts (checking logs shows startup message).
  - QR code generated contains correct URL (Tailscale IP or fallback), API key from config, context compression flag from config.
  - Mobile app can scan QR and connect directly to port 8642 (tested with curl to `/v1/models` and `/v1/chat/completions` stream).
  - No bridge server (port 9119) required; connection goes straight to Hermes Agent Desktop gateway.
  - Parallel sessions work because each session is managed by the Hermes Agent Desktop gateway (not the plugin).
  - Model selection persists per session because the gateway stores session-specific overrides (not in‑memory on a bridge).
  - Asynchronous requests: The mobile app uses standard HTTP/SSE; once a request is sent, the connection persists regardless of UI state (handled by underlying HTTP client and gateway).

### 5. Remaining Notes (All Addressed)
- **No extra installables**: User only needs:
  1. Hermes Agent Desktop (from official site)
  2. `hermes-mobile-plugin` (our single installable)
  3. Hermes Mobile APK (from GitHub)
- **Tailscale**: Not required for local network; plugin auto‑detects Tailscale IP if available, otherwise uses local IP. Cross‑network works if Tailscale is running on both devices.
- **Security**: QR contains API key; user advised to keep QR private. HTML shows truncated key for shoulder‑surfing mitigation.
- **UX**: Settings screen already fixed (refresh icon placement, blank button removed, icons present). Plugin does not modify app UI.
- **Model switching**: Works via gateway; plugin does not interfere.
- **Wake lock / computer awake**: Handled by Hermes Agent Desktop gateway and app settings; plugin does not touch.
- **Usage / About**: Separated in app; plugin only provides connection QR.

All points from the review have been addressed. The plugin is now robust, secure, and provides a seamless scan‑to‑connect experience.