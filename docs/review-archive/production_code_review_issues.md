# Production Readiness Review — Hermes Mobile Plugin (Corrected)

Date: 2026-12-29 · Branch: `feat/hermes-mobile-plugin` · Version: 0.1.13

## Review method

The first review pass produced 17 findings. Every finding was re-verified against the
current working tree before being kept: claims were checked at the cited file and line,
the test suite was re-run, and warning counts were reproduced. Findings whose evidence
turned out to be stale or wrong were corrected or dropped. Nothing below is assumed;
each finding cites observed code, and inferences are labeled as such.

Verification baseline (re-run during this pass):

```
.venv/bin/python -m pytest tests -q -W always::Warning
271 passed, 1 skipped, 43 warnings in 5.88s
```

## Verification verdict on the original report

| Original finding | Verdict | Note |
|---|---|---|
| S1 Device token has gateway scope | **Valid** | Line refs drifted; scope confirmed (auth.py:164-166, 228) |
| S2 `require_key_strict` is an alias | **Valid** | Confirmed at auth.py:228 plus 5 module aliases |
| S3 `allow_keyless` bypasses presented Bearer | **Valid** | Flow confirmed at auth.py:174-188 |
| S4 No auth brute-force throttle | **Valid, evidence corrected** | Throttle IS implemented (auth.py:101-118) but never called — dead code, not missing code |
| P1 Synchronous `fsync` on device mutation | **Evidence wrong, direction valid** | No fsync on this path; the real issue is per-request disk reads/writes on the auth hot path |
| P2, P3 | Dropped | Speculative / negligible |
| SC1 In-memory pending pairings | **Mechanism valid, evidence wrong** | Store is `_pair_codes` (device_tokens.py:36), not `_PENDING_PAIRINGS`; no `MAX_PENDING` exists |
| SC2, SC3, SC4 | Dropped | No evidence supplied in the original report |
| PG1 No lockfile | **Valid** | No lockfile in repo; lower-bound pins in pyproject.toml |
| PG2 String app keys | **Valid** | 43 warnings reproduced (original said 40) |
| PG3 Unused pydantic dep | Dropped | No such dependency |
| PG4 Unbounded body read | Dropped | Test passes: 271 passed |
| S5, S6, S7 | Dropped | No evidence supplied |
| D1, D2, D3, D4 | Dropped | No evidence supplied |
| T1, T4 | Dropped | Vague / test-side only |

One new finding was added from this pass (P4 below): revocation reports success even
when persistence fails, and verification reads from disk per request, so a failed save
means the revoked device keeps working immediately.

---

## Security

### S1 (Critical) — Device tokens carry full gateway scope

Evidence (observed):

- `auth.py:164-166` — `_authorized()` returns `True` for any valid device token before
  any gateway-key check.
- `auth.py:228` — `require_key_strict = require_key`; the strict decorator does not
  distinguish credential type. Five modules alias it (`chat_routes`, `session_routes`,
  `system_routes`, `config_routes`, `pty_routes`).
- `pair_routes.py:260, 272` — device list and device revoke routes are guarded only by
  `_authorized(request)`.
- `pty_routes.py:123-127` — the WebSocket guard calls `audio_routes._authorized`, which
  re-exports `auth._authorized` (audio_routes.py:51). Same acceptance rule.
- `providers_routes.py:178-182` — provider upsert/delete/activate are registered with
  plain `require_key`.
- `update_routes.py:205, 222, 364` — update routes use plain `require_key`.

Impact: a paired phone (device token) can trigger gateway-level actions — provider
key upsert, update apply, PTY sessions, revoking other devices — that the gateway key
is meant to gate.

Proposed fix: add credential-type-aware gating.

1. In `auth.py`, expose the credential type from `_authorized` (e.g. return
   `"gateway" | "device" | None`, or add a `require_gateway` decorator that rejects
   device tokens).
2. Apply the gateway-only gate to the write/mutation routes listed above:
   `pair_routes.py` revoke/devices, `providers_routes.py` POST/DELETE/activate,
   `update_routes.py`, and the `require_key_strict` alias set.
3. Read-only routes may keep accepting device tokens.
4. Add tests asserting a device token gets 403 on each gateway-only route.

### S2 (High) — `require_key_strict` does not enforce anything stronger

Evidence (observed): `auth.py:228` is `require_key_strict = require_key`; the five
aliases import the same object. The name promises a higher bar that does not exist.

Impact: any code review or audit relying on the name is misled; write routes are
effectively gated by the same rule as read routes (see S1).

Proposed fix: same as S1 step 1-2. Once `require_gateway` exists, redefine
`require_key_strict = require_gateway` (or delete the alias and update imports).

### S3 (High) — `allow_keyless` accepts any presented Bearer value

Evidence (observed), `auth.py:174-188` flow in `_authorized`:

1. No auth header → keyless path (opt-in via `HERMES_ALLOW_KEYLESS`).
2. Header present → try device token; if valid, accept.
3. Device token invalid → if no gateway key is configured and keyless is on,
   `return True` — regardless of the Bearer value presented.

So with `HERMES_ALLOW_KEYLESS=1` and no key configured, any random Bearer string is
accepted on every route, including the gateway-only routes of S1.

Proposed fix: in step 3, accept the request only when no credential was presented at
all. If a Bearer token was presented and failed device verification, reject with 401
instead of falling through to the keyless acceptance.

### S4 (Medium) — Auth failure throttle exists but is never wired in

Evidence (observed): `auth.py:101-118` defines `_auth_throttled`, `_record_auth_failure`,
`_clear_auth_failures` with per-caller counting, a 60s window, and a 10-attempt limit.
The comment block at `auth.py:84-89` states the intent ("Mirrors the pairing-claim
limiter in pair_routes.py"). A grep across `src/` and `tests/` finds zero call sites:
the limiter is dead code. Brute-forcing device tokens or gateway keys is unthrottled;
each guess costs a full disk read of the device file (see P1).

Proposed fix: wire the existing limiter into the `require_key` wrapper:

1. At entry, `if _auth_throttled(caller): return 429` (caller = peer host).
2. On device-token failure and gateway-key mismatch, `_record_auth_failure(caller)`.
3. On success, `_clear_auth_failures(caller)`.
4. Keep the keyless no-header path uncounted, matching the comment's stated design.
5. Add a test: 11 bad tokens from one caller → 429 on the 11th; a good token clears
   the counter.

---

## Performance

### P1 (Medium) — Auth hot path does synchronous disk I/O per request

Evidence (observed), corrected from the original report (which cited a nonexistent
`_atomic_write_json` and an fsync claim that does not apply here):

- `device_tokens.py:183` — `verify_device_token` calls `_load_devices_file()` on every
  invocation: a full file read + JSON parse per authenticated request.
- `device_tokens.py:190-192` — when `last_seen` crosses the write interval, the same
  request path performs a synchronous temp-file write, `os.replace`, and `chmod`.
- `pair_routes.py:281` — `_device_revoke_route` calls synchronous `revoke_device`,
  which writes the device file on the event loop.

All three run inside async handlers. On a slow or loaded disk this stalls the event
loop for every concurrent request.

Proposed fix:

1. Cache the parsed device file in memory, invalidated by file mtime/size (cheap stat
   per request instead of read+parse), or load once at startup.
2. Move `_save_devices_file` calls off the event loop with
   `await asyncio.to_thread(_save_devices_file, devices)` in async handlers, or keep
   the sync write but only for the throttled `last_seen` path behind the cache.
3. Keep the existing tmp + `os.replace` atomicity; it is correct.

### P4 (Low) — Revocation reports success when persistence fails

Evidence (observed): `_save_devices_file` (`device_tokens.py:108-112`) swallows all
exceptions and only logs. `revoke_device` (`device_tokens.py:213-229`) ignores the save
result and returns `True`. Because `verify_device_token` re-reads the file per request
(P1), a failed save means the "revoked" device keeps working immediately — not just
after restart.

Proposed fix: make `_save_devices_file` raise on failure (or return bool); have
`revoke_device` propagate it so `_device_revoke_route` returns 500 instead of success.
Log the failed state as unrevoked.

---

## Production-grade support

### PG1 (Low) — No lockfile; unpinned dependency floors

Evidence (observed): no `uv.lock`, `poetry.lock`, or equivalent in the repo.
`pyproject.toml` declares `pyyaml>=6.0`, `qrcode>=7.4`, `aiohttp>=3.8`,
`ruamel.yaml>=0.18` — lower bounds only. Transitive resolution is not reproducible
across installs.

Proposed fix: generate and commit a lockfile (`uv lock` / `pip-tools compile`) and
install from it in CI and deploy scripts.

### PG2 (Low) — String aiohttp app keys produce warnings on every test run

Evidence (observed): 43 warnings reproduced with `-W always::Warning`, dominated by
`NotAppKeyWarning` from string keys such as `app["api_server_adapter"]`,
`app["config"]`, `app["hermes_key"]` across plugin modules and test fixtures
(e.g. `tests/test_agent_profiles_routes.py:47`, `tests/test_pair_routes.py:31`,
`tests/test_pty_routes.py:50`).

Proposed fix: module-level `web.AppKey("hermes_key")` etc. constants, assigned once at
registration and read via the key. Mechanical change, removes 40+ warnings and the
risk of silent key collisions between string keys.

### SC1 (Low) — Pending pairing codes live only in memory

Evidence (observed), corrected from the original report (which cited a nonexistent
`_PENDING_PAIRINGS` and `MAX_PENDING`): the store is `_pair_codes`
(`device_tokens.py:36`), an in-memory dict of code → (name, expiry). Stale entries are
pruned on each create/claim (TTL only); there is no explicit size cap, and growth is
bounded in practice by that pruning. A gateway restart discards unclaimed codes,
forcing re-pairing.

Proposed fix: either persist pending codes alongside the devices file (same tmp +
`os.replace` pattern), or document the restart-loses-codes behavior as accepted. Given
the TTL is short, documenting is the smaller change.

---

## Excluded from the original report (no valid evidence found)

- **S5** (plaintext gateway key in config), **S6** (permissive config write),
  **S7** (prompt-injection in config comments): no evidence supplied or reproducible.
- **P2** (unbounded YAML parse): no demonstrated unbounded input path.
- **P3** (unbatched device writes): `verify_device_token` already throttles
  `last_seen` writes by interval; the real cost is the per-request read (P1).
- **SC2, SC3, SC4**: no evidence supplied.
- **PG3** (unused pydantic dependency): dependency not present.
- **PG4** (unbounded body read): test suite passes (271 passed); no reproduced failure.
- **D1-D4**: no evidence supplied.
- **T1, T4**: test-side observations only; the auth-wiring gap they point at is
  covered by S1/S2 test additions above.
- A `ResourceWarning` from aiohttp payload handling was traced to
  `tests/test_agent_profiles_routes.py::test_soul_write_size_cap_is_413` sending a
  large raw body — test-side only, not plugin code.

## Summary

| ID | Severity | One-line |
|---|---|---|
| S1 | Critical | Device token accepted on gateway-scoped routes |
| S2 | High | `require_key_strict` is an alias, enforces nothing |
| S3 | High | `allow_keyless` accepts any presented Bearer value |
| S4 | Medium | Auth throttle implemented but dead code |
| P1 | Medium | Per-request synchronous disk I/O on auth path |
| P4 | Low | Revocation success reported despite save failure |
| PG1 | Low | No lockfile |
| PG2 | Low | 43 aiohttp app-key warnings |
| SC1 | Low | Pending pairings lost on restart |

Fix order: S1+S2 together (credential-type gate), then S3 (one-line flow change),
then S4 (wire existing limiter), then P1/P4, then PG1/PG2/SC1.