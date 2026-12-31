# Re-review (round 2) of the hermes-mobile-plugin worktree — 2026-12-30

Scope: the uncommitted diff in `/Users/sachintaware/Documents/github/hermes-mobile-plugin`
(20 files, +447/−150), re-reviewed against the current bytes, not the prior
review files. The tree changed mid-review, so every finding below was pinned
to one consistent snapshot:

- `device_tokens.py` md5 `5190b2dcdffd18cc5430b1c2c7e57ad3` (298 lines)
- `auth.py` md5 `116bc9c68a993be281ee209eb323c431`
- `pty_routes.py` md5 `5ed8c280bf02bac27ee01ea26ce12b75`
- `commands_routes.py` md5 `e850b9625c24481fe466a92cf63e544b`

Verification run against that snapshot: `pytest` → **287 passed, 1 skipped**;
`ruff check .` → clean. mypy is not installed in this environment, so no mypy
claim is made or relied on here.

> Note on prior artifacts: `re-review-issues-2026-12-30.md` in the repo root
> describes a state that does **not** match the current bytes (it cites a
> 128-bit pair code and a "devices-file lock" at `device_tokens.py:281-322`;
> the current file is 298 lines, the pair code is 256-bit at `:164`, and no
> such lock exists). Treat that file as stale or correct it. This report is
> the accurate one for the current tree.

## Confirmed good (current snapshot)

- **PTY WS gate** is gateway-key-only and fail-closed via
  `auth._gateway_authorized` (`pty_routes.py:123-128`, `:141`); device token →
  403, keyless closed, unresolved key closed. 401/403 matrix tested.
- **Scope split** is enforced: `require_gateway` on provider upsert, update
  apply, device revoke, and device list; `require_key` on phone-scope routes.
- **Auth throttle** is a real limiter: 10 failures / 60 s per caller, applied
  *after* credential resolution, cleared on success, and the keyless no-header
  path never records (`auth.py:104-134`, `:250-268`).
- **Keyless opt-in** is config-only; a presented-but-failed credential can
  never ride the keyless path (`auth.py:149-172`, `:194-197`).
- **Devices-file cache** is conservative (see rejected candidate #1);
  `_save_devices_file` raises on failure and always invalidates the cache in
  `finally` (`device_tokens.py:124-156`).

## Issues found (valid, after self-review)

### F1 — Stale security docstring misdescribes the PTY gate (accuracy, low)

`pty_routes.py:31-34` claims the WS upgrade is gated "via
``audio_routes._authorized``" and that a key that cannot be resolved "fails
closed, exactly like /api/mobile/*". The actual gate is
`auth._gateway_authorized` (`pty_routes.py:123-128`, `:141`), which is
gateway-key-only. Two errors:

1. Wrong function named — `audio_routes._authorized` is the *permissive* gate
   that also accepts device tokens and the keyless opt-in.
2. "exactly like /api/mobile/*" is now false — `/api/mobile/*` accepts device
   tokens and is keyless-open when opted in; the PTY WS accepts neither.

Risk: a maintainer trusts the docstring and "fixes" the code to match it,
reopening a keyless PTY. The "Endpoints" list also omits
`GET /api/mobile/pty/info`.

**Fix:** rewrite the Security-model bullet to describe
`auth._gateway_authorized` (gateway Bearer key only; device token → 403;
keyless closed; unresolved key → closed), and add the info endpoint to the
list.

### F2 — commands_routes docstring understates its own access (accuracy, low)

`commands_routes.py:21-22` says "Auth: both routes require the gateway Bearer
key". Both routes are actually `@require_key` (`commands_routes.py:108`,
`:123`), which accepts the gateway Bearer key **or** a paired device token
(`auth.py:275-287`).

Tightening to `require_gateway` would break the phone app's command palette
(the app authenticates with a device token), and `GET /commands` already
exposes skill names to device tokens — so the accurate fix is the docstring,
not the code.

**Fix:** change the line to "Auth: both routes accept the gateway Bearer key
or a paired device token (`@require_key`)."

### F3 — Revocation can be silently undone by a concurrent verify/touch (security, medium)

`verify_device_token` (`device_tokens.py:219-246`) loads an independent copy
at `:227` and, when `last_seen` is ≥60 s stale, writes the **whole file back**
at `:240`. `touch_device` (`:281-286`) does the same. `revoke_device`
(`:263-278`) deletes and saves. Nothing serializes these read-modify-write
cycles.

Race: if a `revoke_device` commits between a verify's load and its save, the
verify's whole-file save resurrects the deleted device **and** its
`token_hash` — the revoked device keeps authenticating, and because `last_seen`
is now fresh, subsequent verifies won't even rewrite it. Pre-existing (not
introduced by the new cache), but a real race. The window is narrow — the save
is gated to once per 60 s per device and the load→save gap is short — so
severity is medium, not high; but the consequence is silent loss of a
security control, and the fix is cheap.

**Fix:** add a module-level `_devices_rw_lock`. Wrap the load-modify-save
critical sections of `claim_pair_code`, `revoke_device`, `touch_device`, and
verify's last_seen save in it. Lock ordering: `_devices_rw_lock` outermost,
`_devices_cache_lock` innermost (never the reverse — `_load_devices_file`
takes the cache lock, so it must be called while holding the rw lock, and
must not itself take the rw lock). In verify's save path, reload the latest
file inside the lock and only set `last_seen` if the device still exists.

### F4 — Corrupt devices file raises an uncaught exception → 500 on every authenticated route (robustness, low)

`_load_devices_file` only catches `(json.JSONDecodeError, KeyError, TypeError)`
(`device_tokens.py:116`). But:

- `json.load` raises `UnicodeDecodeError` (a `ValueError`) on non-UTF-8 bytes;
- a stat→open race (file deleted in between) raises `FileNotFoundError`
  (an `OSError`);
- `verify_device_token`'s `hmac.compare_digest(stored_hash, token_hash)`
  raises `TypeError` if a stored hash is not a `str` (tampered file).

Any of these propagates out of the auth decorator → **500 on every
require_key/require_gateway route** instead of a fail-closed 401. Requires
write access to `HERMES_HOME` (the box is already owned), so severity is low;
the fix is cheap.

**Fix:** broaden the except to
`(json.JSONDecodeError, KeyError, TypeError, ValueError, OSError)` (or
`except Exception`), treat as empty, and invalidate the cache. In
`verify_device_token`, skip non-`str` stored hashes rather than feeding them
to `compare_digest`.

## Rejected candidates (self-review — not reported)

1. **New `(mtime_ns, size)` cache TOCTOU** — rejected. The only failure
   direction is conservative: if the file changes during a read, the cached
   signature won't match the next `stat`, so it reloads. It can never serve
   content older than its cache key.
2. **Synchronous fsync/file I/O on the event loop** (claim save, verify
   last_seen save) — rejected as a finding. Claim is loopback-only and
   rate-limited (20/min); verify's save is gated to once per 60 s per device;
   the file is small. Negligible at this scale.
3. **Unlimited pair-code issuance** — rejected. The pair endpoint is
   loopback-only, codes are 256-bit (`token_urlsafe(32)`, `:164`), 5-minute
   TTL, single-use, constant-time compare (`:184-197`).
4. **`require_key_strict` alias kept** — rejected. It is a documented
   backward-compat export (`auth.py:300-302`) that now enforces what the name
   promises (`= require_gateway`); no internal callers.
5. **Concurrent claims losing a device** (last-writer-wins) — folded into F3
   (same serialization fix), not a separate finding.

## Verdict

No blocking defects in the current snapshot. F3 is the one worth fixing before
relying on revoke as a security control; F1/F2 are doc-accuracy fixes that
prevent a future maintainer from reintroducing a keyless PTY; F4 is a cheap
robustness hardening. Tests (287) and lint are green against the pinned
snapshot.