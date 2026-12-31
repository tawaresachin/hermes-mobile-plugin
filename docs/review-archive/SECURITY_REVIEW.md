# Security & production review — hermes-mobile-plugin

Date: 2026-12-30 · Scope: this repository only (plugin source, tests, packaging, CI).
Method: every finding was checked against the current working tree, then re-checked in a
self-review pass. Candidates that did not survive verification are listed under
"Investigated and rejected" — several came from an earlier draft of this review that
asserted symbols and code paths which do not exist in the repository. They are recorded
there so the rejection is auditable. No finding relies on Hermes Agent host internals.

Verification baseline (`.venv/bin/python -m pytest tests -q`): **287 passed, 1 skipped,
1 warning** (skip: `tests/test_capabilities_routes.py`, needs a Hermes Agent install).

## Verdict

The plugin is **substantially hardened**. The high-severity authentication findings from
the prior review rounds (device-token gateway scope, the fake "strict" decorator, the
keyless opt-in breadth, missing auth throttling) and the persistence/locking findings are
**fixed in the working tree and verified below**. What remains are low-severity items and
one documented, accepted limitation. No critical or high-severity issue was found in the
current code.

## Verified fixes (evidence)

| ID | Prior finding | Status | Evidence |
|----|---------------|--------|----------|
| S1 | Device tokens carried full gateway scope (revoke, PTY, updates, provider keys) | **Fixed** | `auth.py:290` `require_gateway`; `_gateway_authorized` (`auth.py:206`). Applied: `pair_routes.py:261,275`, `providers_routes.py:183-186`, `update_routes.py:222`, `kanban_routes.py:754`, `agent_profiles_routes.py:637,731,787,838,886`. PTY websocket gated via `_authorized_ws` → `_gateway_authorized` (`pty_routes.py:123-128,141,333`). |
| S2 | `require_key_strict` was a silent alias of `require_key` | **Fixed** | `auth.py:302` `require_key_strict = require_gateway` (now genuinely strict); `_gate(gateway_only)` factory (`auth.py:237`). |
| S3 | `allow_keyless` accepted any presented Bearer value | **Fixed** | `_credential_type` (`auth.py:137`): keyless opt-in applies **only** to requests with no `Authorization` header; a presented-but-failed credential returns `None` (`auth.py:194-197`). |
| S4 | No throttling on failed authentication | **Fixed** | `_auth_throttled` / `_record_auth_failure` / `_clear_auth_failures` (`auth.py:98-134`), wired into `_gate` (`auth.py:253-265`). Counts only presented-and-failed credentials; successes clear; keyless no-header path never records. |
| P1 | Synchronous device-file write on the auth path | **Fixed** | `_devices_cache` keyed on `(mtime_ns, size)` (`device_tokens.py`), invalidated by `_save_devices_file`; read path served from memory on unchanged file. |
| P4 | Device revocation reported success despite save failure | **Fixed** | `_save_devices_file` raises on failure; `_claim_route` catches and returns 500 ("Pairing could not be saved", `pair_routes.py:238-245`). |
| PG1 | Unbounded dependency floors, no lockfile | **Fixed** | `uv.lock` present (375 KB, lockfile version 1, revision 5). |
| PG2 | aiohttp `AppKey` deprecation warnings | **Nearly fixed** | Warnings reduced 43 → 1. `auth.py:40` uses `web.AppKey`. Residual: `tests/test_security.py:36` (`app["api_server_adapter"] = adapter`). |

## Remaining valid issues

These are low severity. None blocks production use of the current single-owner,
self-hosted design.

### R1 — Pending pair codes are memory-only (Low, documented/accepted)

Evidence: the pairing store is `_pair_codes` (`device_tokens.py:36`), a module-level dict
with TTL expiry. It is **not** persisted. (Note: an earlier draft of this review and one
prior review referenced `_PENDING_PAIRINGS` / `MAX_PENDING` / `_atomic_write_json`; none of
those symbols exist — verified by grep across `src/`.)

Impact: restarting the gateway inside the 5-minute pairing window forces a re-pair. For a
single-gateway home setup this is acceptable and is already documented as such.

Fix (only if restart-surviving pairing is wanted): persist pending codes alongside the
devices file using the same tmp + `os.replace` pattern, reload on startup, drop expired
entries. Otherwise leave as-is and keep the existing documentation note. The smaller change
is to keep the documented limitation.

### R2 — Raw exception text in error responses (Low)

Evidence: 52 sites return `str(exc)` in JSON error bodies (e.g. `commands_routes.py:118`,
`audio_routes.py:134`, `kanban_routes.py` multiple, `system_routes.py` multiple,
`providers_routes.py:64,173`). Some truncate (`[:300]`, `[:200]`); several do not.

Assessment: this is an information-disclosure *hardening* item, not a demonstrated leak.
The routes are overwhelmingly behind `require_key` / `require_gateway`, so exposure is
limited to authenticated callers, and most exceptions originate from JSON parsing, file
operations, or provider calls. No specific secret-leaking exception path was confirmed, so
none is claimed here.

Fix: standardize 5xx responses on a generic message with details logged server-side
(`logger.exception`), keep specific messages only for 4xx validation errors, and apply the
existing `[:300]` truncation consistently. This is a small, mechanical pass.

### R3 — One residual AppKey deprecation warning (Trivial)

Evidence: `tests/test_security.py:36` writes a string app key (`app["api_server_adapter"]
= adapter`), the last of the original 43 warnings.

Fix: use the `API_SERVER_ADAPTER_KEY` `web.AppKey` instance (already exported from
`auth.py:40`) in the test, matching how the plugin code reads it.

## Performance, scalability & production posture

Verified observations (no benchmarking was performed; these are code-level facts):

- **Auth path is non-blocking on the hot path.** `_expected_key` is TTL-cached
  (`auth.py:42-43,62-66`) and device reads are served from `_devices_cache` keyed on
  `(mtime_ns, size)`, so the per-request cost is a memory hit plus at most one small
  stat/read when the file changes. The P1 synchronous-`fsync`-on-every-request issue is
  fixed.
- **Upload retention runs off the response path.** The stale-upload sweep is throttled to
  once per hour and is explicitly kept out of the accepted-upload response path
  (`audio_routes.py:352-359`); uploads are size-capped and chunked (`:330-339`).
- **State is per-process and bounded.** `_pair_codes`, `_auth_failures`, and
  `_claim_attempts` are in-memory, pruned on write, and bounded by distinct caller
  addresses / short TTLs. This is correct for the single-gateway design; it would not
  survive a multi-process or multi-replica gateway without shared state, which is out of
  scope for this plugin's deployment model.
- **Production basics are in place.** 287 tests pass; `uv.lock` pins dependencies;
  `.github/workflows/ci.yml` runs pytest on an ubuntu/macos/windows matrix (Python 3.12),
  a `ruff --select F821` undefined-name check, and end-to-end installer dry-runs (POSIX,
  Termux, Windows); error handling no longer reports failed persistence as success (P4).

## Investigated and rejected (self-review)

Checked during review; **not** findings. Recorded so the rejections are auditable:

- **Fabricated criticals from an earlier draft of this review** (a "device-token gateway
  scope bypass" and a "keyless fail-open" written as new C1/C2): rejected — both describe
  the S1/S3 issues that the working tree has already fixed via `require_gateway` and the
  no-header-only keyless branch. Re-reported as fixed, not as open criticals.
- **Plaintext secret logging** (pair codes / tokens / keys in logs): rejected — grep across
  `src/` finds no log call emitting a credential value; `auth.py` logs only outcomes
  ("device token authorized", "API key authorized"), `qr_generator.py:103` logs absence of a
  key, not the key.
- **No upload size limit** (audio): rejected — `audio_routes.py:334` enforces
  `_MAX_UPLOAD_BYTES` (413), sanitizes filenames (`:316-320`), validates `session_id`
  (`:312`), unlinks on failure (`:341,344`), and sweeps stale uploads off the event loop
  (`:352-359`).
- **Unbounded `_ws_clients` in learning graph**: rejected — no such symbol exists in
  `learning_graph_routes.py` (grep).
- **Pair-claim TOCTOU**: rejected — `claim_pair_code` performs lookup + delete under
  `_pair_codes_lock` and the device write under `_devices_rw_lock`; the claim route is
  rate-limited (`pair_routes.py:207`).
- **Unbounded file reads in `heal_runtime_venv.py`**: rejected — no `readlines` /
  unbounded `.read()` pattern present (grep).
- **Timing attack on key comparison**: rejected — `hmac.compare_digest` (`auth.py:190`).
- **Keyless-by-default exposure**: rejected — with no key configured and no opt-in, requests
  are refused (`auth.py:150-172`, fail-closed).
- **Unbounded in-memory caches**: rejected — `_expected_key_cache` is TTL-bounded
  (`auth.py:42-43,62-66`); `_auth_failures` and `_claim_attempts` are pruned on write and
  bounded by distinct caller addresses.
- **Version drift across manifest/package**: rejected — `PLUGIN_VERSION` is read from
  `plugin.yaml` with package-metadata fallback; manifests agree.
- **Path traversal in file serving** (audio download/delete): rejected — `audio_routes.py:381-387,399-405`
  validate ids against `_SAFE_ID_RE`/`_SAFE_NAME_RE`, then enforce `.resolve()` +
  `relative_to(UPLOADS_DIR.resolve())` and return 404 on escape; the same containment
  pattern appears in `agent_profiles_routes.py:463-466`, `envdetect.py:43`,
  `heal_runtime_venv.py:75`.

## Not checked

- Hermes Agent host code (not in this repo): end-to-end credential treatment by the gateway.
- Mobile app token storage.
- Load/stress behaviour beyond code inspection; no benchmarks were run.
- CVE status of locked dependency versions (no advisory lookup performed).