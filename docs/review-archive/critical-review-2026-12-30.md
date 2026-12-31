# Critical review — hermes-mobile-plugin

Date: 2026-12-30 · Scope: this repository only (plugin code, tests, CI, packaging).
Method: every finding below was checked against the current source, then re-checked
in a self-review pass. Candidates that did not survive verification are listed at
the end. No finding relies on host (Hermes Agent) internals that were not read here.

Baseline: `.venv/bin/python -m pytest tests -q` → **271 passed, 1 skipped**
(skipped: `tests/test_capabilities_routes.py:252`, needs a Hermes Agent install).
CI exists (`.github/workflows/ci.yml`: pytest matrix + install.sh dry-run; plus
`auto-tag.yml`, `pypi.yml`).

Context that bounds severity: this is a self-hosted, single-owner pairing plugin.
"Device token" exposures matter when a token leaks (lost phone, backed-up app
data) or a paired device is decommissioned but not revoked.

## Findings summary

| # | Area | Finding | Severity |
|---|------|---------|----------|
| S1 | Security | Device tokens carry full gateway-key scope (revoke others, PTY shell, update, provider keys, profile/capability writes) | High |
| S2 | Security / accuracy | `require_key_strict` is an alias of `require_key` — "strict" routes are not stricter | Medium-High — **FIXED** |
| S3 | Security | `allow_keyless` also unlocks privileged routes, accepting any Bearer value | Medium |
| S4 | Security | No failed-auth throttling on gateway-key / device-token verification | Low-Medium |
| P1 | Performance | Synchronous file write + `fsync` on the event loop per device mutation | Low |
| SC1 | Scalability | Pending pairings live only in memory; a gateway restart drops them | Low |
| PG1 | Production | Runtime dependencies unbounded above (`>=` floors, no lockfile) | Low-Medium |
| PG2 | Production | aiohttp `AppKey` deprecation: 40 warnings in test output; breaks on aiohttp 4 | Low |

## S1 — Device tokens have full gateway scope

Evidence:
- `src/hermes_mobile_plugin/auth.py:124-127` — `_authorized()` accepts a valid
  device token for every route, checked before the gateway key.
- `src/hermes_mobile_plugin/pair_routes.py:266` — `_device_revoke_route` guards
  with `_authorized()` only; its own docstring states "gateway API key or a
  paired device token". A device token can list all devices (`:252`) and revoke
  any device, including others.
- PTY websocket (`pty_routes.py`, `_authorized_ws`) uses the same `_authorized()`
  path → a device token opens an interactive shell.
- Update routes (`update_routes.py`, `@require_key`) and provider routes
  (`providers_routes.py`, `@require_key`, including writing provider API keys)
  accept device tokens the same way.

Impact: the least-trusted credential in the system (a phone token) is equivalent
to the gateway master key. Pairing a phone for chat silently grants shell,
self-update, and credential-storage rights.

Fix: split the two credential types.
1. Add `_is_gateway_key(request)` in `auth.py` (Bearer equals expected key via
   `hmac.compare_digest`; no device-token fallback, no keyless fallback).
2. Add `require_gateway_key(handler)` decorator next to `require_key`, and apply
   it to: device revoke/list, PTY websocket, update routes, provider write
   routes, and the write routes currently marked strict (S2).
3. Keep `require_key` (device token or gateway key) for chat/media/read paths
   the mobile app needs.
4. Update tests that pin device-token access to the privileged routes.

## S2 — `require_key_strict` is not strict — FIXED

Evidence (pre-fix):
- `src/hermes_mobile_plugin/auth.py:188` — `require_key_strict = require_key`
  (no comment explaining the alias).
- The same alias is repeated per module, e.g. `agent_profiles_routes.py:45`,
  `audio_routes.py:54`, `capabilities_routes.py:44`, `kanban_routes.py:48`,
  `learning_graph_routes.py:22`, and used on write routes in those files
  (agent profiles `:626`+, capabilities `:336`+, kanban `:757`).

Impact: route annotations promise a stricter check than the code performs.
Anyone auditing by decorator name will overestimate the protection on profile,
capability, and kanban writes. This is the root cause behind part of S1.

Fix applied (2026-12-30):
- `auth.py` now has a single `_gate(gateway_only)` factory; `require_key`
  accepts gateway Bearer key OR paired device token, `require_gateway`
  accepts gateway Bearer key ONLY (device tokens get 403). The
  `require_key_strict` name remains only as a backward-compatible alias of
  `require_gateway` (now genuinely strict) with a comment; no route imports
  it anymore.
- Mutation routes switched to `@require_gateway`: agent profiles create/
  delete/update/install (5 routes), kanban write (1 route). Read routes
  (profile GETs, capabilities GETs, learning-graph GETs, audio transcribe/
  voices/models) keep `@require_key`.
- `CHANGES.md` updated to reference `require_gateway`.
- Verified: `python -m compileall` clean; full suite `287 passed, 1 skipped`.
- Regression coverage: `tests/test_security.py` pins gateway-only behavior
  for privileged routes (device token → 403), read routes accept device
  tokens.

## S3 — `allow_keyless` unlocks privileged routes too

Evidence: `auth.py:109-113` and `:143-147` — when no gateway key is configured
and `allow_keyless` is set, `_authorized()` returns `True` for every route,
including with an arbitrary Bearer value (the `:143` branch runs after a token
was presented and failed both device and key checks). The warning is logged
(`:110-111`), and the default is fail-closed (`:148-149`, `:149` returns False),
so this is opt-in — but the opt-in is all-or-nothing.

Impact: an operator enabling keyless chat also exposes PTY shell, updates, and
provider-key writes to the network with no credential at all.

Fix: privileged routes (the S1 set) must require a real gateway key even under
`allow_keyless` — i.e. the gateway-key-only decorator must not consult the
keyless branch. `allow_keyless` then means "chat/read without a key", which is
the behaviour its name suggests. Keep the existing startup warning.

## S4 — No throttling on failed authentication

Evidence: `auth.py` contains no failure counter or lockout (search finds no
`_rate_limited`/`_FAIL` call sites in the package). The only limiter present is
`_claim_rate_limited` for the pairing-claim endpoint (`pair_routes.py:181`,
called at `:207`). Gateway-key and device-token guessing against any
`@require_key` route is unthrottled; `hmac.compare_digest` (`auth.py:151`)
prevents timing leaks but not online guessing.

Impact bounded by credential entropy (not measured here); still, a limiter is
cheap insurance and a standard production expectation.

Fix: mirror the `_claim_rate_limited` pattern in the `require_key` wrapper:
per-remote-IP failure count with expiry (bounded dict, periodic sweep as in the
pairing store), return 429 after a small threshold (e.g. 10 failures / 60 s).
Do not count successes. Add a test with repeated bad Bearer values.

## P1 — Blocking `fsync` on the event loop

Evidence: `_atomic_write_json` (`auth.py`) writes the whole device file and
calls `fsync` synchronously; it is reached from async handlers via
`revoke_device()` (called by `_device_revoke_route`, `pair_routes.py:266`).

Impact: small today (device lists are tiny), but every device mutation stalls
the gateway's event loop for the duration of a disk flush; cost grows with
device count and slow disks. Under load this adds latency to unrelated requests
sharing the loop.

Fix: run the write off-loop at async call sites —
`await asyncio.to_thread(_atomic_write_json, ...)`. Keep the synchronous
function for non-async callers. No behavioural change otherwise.

## SC1 — Pending pairings are memory-only

Evidence: `_PENDING_PAIRINGS` is a module-level dict with TTL expiry and a
bounded size (`MAX_PENDING`), held only in process memory. Device records
persist (that is the `_atomic_write_json` path); pairings-in-flight do not.

Impact: restarting the gateway inside the pairing window (5 min TTL) forces the
user to re-pair. Acceptable for a single-gateway home setup; it does mean the
plugin could not be run as multiple gateway replicas sharing pairing state —
out of scope for the current single-process host design, noted for completeness.

Fix (only if restart-surviving pairing is wanted): persist pending pairings
alongside devices with their expiry timestamps, reload on startup, drop expired
entries. Otherwise document the behaviour in the pairing docs.

## PG1 — Unbounded dependency floors

Evidence: `pyproject.toml` declares `pyyaml>=6.0`, `qrcode>=7.4`, `aiohttp>=3.8`,
`ruamel.yaml>=0.18` with no upper bounds and no lockfile; `install.sh:112`
installs the same floors. The plugin loads inside the host's venv, so a future
breaking release of any of these can break gateway startup on upgrade —
PG2's warnings are an early symptom of exactly this drift.

Fix: add upper bounds (`<next-major`) for the runtime deps and generate them
from the versions CI actually tests. If the host pins its own versions, state
the tested range in the README instead.

## PG2 — aiohttp AppKey deprecation

Evidence: full test run emits 40 warnings, e.g.
`NotAppKeyWarning` at `tests/test_pty_routes.py:50` (same pattern in plugin
code attaching string keys to `web.Application`).

Fix: migrate string app keys to `web.AppKey[T]` instances in plugin and tests.
Small mechanical change; removes the warnings and the aiohttp-4 breakage risk.

## Investigated and rejected (self-review)

Checked during review; **not** findings:

- **Timing attacks on key comparison** — rejected: `hmac.compare_digest` is used
  (`auth.py:151`).
- **Keyless-by-default exposure** — rejected: with no key configured and no
  opt-in, requests are refused (`auth.py:101-115`, fail-closed, unresolved key
  also refuses at `:98-100`). S3 is only about the opt-in flag's breadth.
- **Version drift between manifest / package / constants** — rejected:
  `PLUGIN_VERSION` is read from `plugin.yaml` (`constants.py:18-24`,
  `_read_plugin_version`), with package-metadata fallback; pyproject and both
  manifests currently agree (0.0.50) and `auto-tag.yml` maintains them.
- **Unbounded in-memory caches** — rejected: `_CTX_CACHE` is bounded with TTL;
  `_PENDING_PAIRINGS` is capped (`MAX_PENDING`) with expiry sweeps.
- **QR re-render / pairing-poll cost** — rejected: pairing status checks are
  dict lookups; nothing server-side scales with poll rate in a harmful way.
- **Git argument injection in update flow** — rejected: subprocess calls use
  argv lists; the branch string comes from `git rev-parse` output and is passed
  as an argument, and the behind-count is `int()`-guarded by `isdigit()`.
- **curl-remote-code installer** — rejected: `install.sh` copies from the local
  checkout (line 126) and only pip-installs declared deps (line 112); it does
  not fetch plugin code remotely. (The pip URL is still PG1's concern.)
- **Unauthenticated diagnostics upload** — rejected: diag routes in
  `system_routes.py` carry `@require_key` (lines 355, 385, 421, 507, 566, 744).
  Note they accept device tokens — covered by S1, not a separate finding.
- **Test-suite health** — 271 passed / 1 skipped with a documented reason;
  `qr_text` cache behaviour is pinned by passing tests. No stale-test finding.

## Not checked

- Hermes Agent host code (not in this repo): how the gateway itself treats the
  same credentials end-to-end.
- The mobile app's token storage choices.
- Load/stress behaviour beyond code inspection; no benchmarks were run.
- CVE status of the pinned dependency floors (no advisory lookup performed).
