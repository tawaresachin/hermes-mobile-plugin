# Re-review of the security fixes (uncommitted worktree) — 2026-12-30

Scope: the uncommitted diff in `/Users/sachintaware/Documents/github/hermes-mobile-plugin`
(`git diff` + untracked `uv.lock`), re-reviewed against the previous findings in
`production_code_review_issues.md` and `docs/critical-review-2026-12-30.md`.

Verified baseline: full suite passes locally (287 passed), and local
`ruff check .` now matches CI (pyproject pins `select = ["E9", "F821"]`), so the
old "local ruff fails / CI passes" drift is gone.

## Confirmed fixed (from the previous review)

- **S1/S3** — `auth.py` now distinguishes credentials (`_credential_type` returns
  `"gateway" | "device" | None`, auth.py:152-167). Device tokens are accepted on
  phone-scope routes via `require_key` and rejected with 403 on the gateway-only
  set (`require_gateway`, auth.py:291-297): provider upsert, update apply, PTY
  (REST + WS, pty_routes.py:333), device revoke, and `GET /api/mobile/devices`.
  Fail-closed when the key cannot be resolved (auth.py:56-63, :169-178); keyless
  opt-in is config-only (S3). Covered by tests in `tests/test_providers_routes.py`,
  `tests/test_pty_routes.py`, `tests/test_security.py`.
- **P1** — device-token verification served from an in-memory cache keyed by
  `(mtime_ns, size)` with an independent copy per caller (device_tokens.py:131-169);
  the cache is invalidated in `finally` on every save, so a failed write never
  leaves stale state.
- **P4** — `_save_devices_file` raises on failure instead of reporting success.
- **P2** — auth throttle is a real limiter: 10 failures / 60 s window per caller,
  enforced before the constant-time comparison (auth.py:245-285), with tests for
  both the limit and keyless non-throttling.
- **SC2** — pair codes are 128-bit (16 bytes), single-use, hashed at rest, and
  claimed atomically under the devices-file lock (device_tokens.py:281-322,
  :325-348); `/pair` is loopback-gated with Host-header and proxy-header checks
  (pair_routes.py:109-155).
- **S5** — empty gateway key fails closed at request time (auth.py:169-178, :294).

Each finding below was self-reviewed and kept only if it is backed by evidence in
the current tree. Rejected candidates are listed at the end with reasons.

---

## Finding 1 — HIGH (security): the S2 fix is a no-op for 15 routes; module-local
## `require_key_strict` aliases shadow it, leaving documented host-write protections
## unenforced against device tokens

**Evidence**

- `auth.py:300-302` states the fix: *"S2: this alias used to be a silent
  `= require_key` in 5 route modules (which accepted device tokens on routes that
  must never accept them, like `POST /kanban/swarm/install`); now it enforces what
  the name promised."*
- But the 5 module-local aliases still exist and are still `= require_key`:
  - `agent_profiles_routes.py:45`
  - `kanban_routes.py:48`
  - `capabilities_routes.py:44`
  - `learning_graph_routes.py:22`
  - `audio_routes.py:54` (dead — defined, never used)
- Nothing imports `require_key_strict` from `auth`; the central alias
  (auth.py:302, exported at :308) is dead code. Every decorated route below uses
  its module-local `= require_key` copy, which **accepts a paired device token**.

**What this leaves reachable with a phone device token**

- `POST /api/mobile/agent-profiles`, `PATCH/DELETE /{name}`, `POST /active`,
  `PUT /{name}/soul` (agent_profiles_routes.py:640, :734, :790, :825, :868, :889)
  — profile CRUD, active-profile switch, and SOUL.md writes.
- `POST /api/mobile/kanban/swarm/install` (kanban_routes.py:757) — clones the
  active profile and rewrites `config.yaml`.

Three written guarantees contradict this:

1. `kanban_routes.py:758-761` (the route's own docstring): the key requirement
   exists so *"a keyless gateway must not hand `.env` credentials to anyone on the
   LAN."* Under the local alias, a keyless gateway **does** hand `.env`
   credentials to any paired device, because `require_key` accepts device tokens
   regardless of whether a key is configured.
2. `CHANGES.md:99-102`: *"The install route requires a non-empty gateway key
   (`require_key_strict`, the same rule the profile routes follow)"* — not enforced
   against device tokens on either route family.
3. `auth.py:9-11`: privileged routes must use `require_gateway`; these host
   mutations do not.

This is the same class as the S1 set (update apply was made gateway-only because
it "replaces host code"; swarm install clones `.env` credentials and rewrites
`config.yaml`).

**Proposed fix**

1. Delete the module-local aliases (`agent_profiles_routes.py:45`,
   `kanban_routes.py:48`, `capabilities_routes.py:44`,
   `learning_graph_routes.py:22`) and the dead one in `audio_routes.py:54`.
2. Import the real decorators from `auth` in each module
   (`from .auth import require_key, require_gateway`).
3. Apply `require_gateway` to the host-mutation routes: agent-profile
   POST/PATCH/DELETE, `POST /active`, `PUT /{name}/soul`, and
   `POST /kanban/swarm/install`. Keep `require_key` for the read-only routes
   (profile list/get/active-GET, soul GET, capabilities, learning graph).
   If device-token profile management is actually intended, the alternative is to
   correct the docstring/CHANGES/auth comments — but as it stands the code
   contradicts three written guarantees, and the S1 precedent says host writes
   belong on `require_gateway`.
4. Correct the comment at `auth.py:300-302` to describe what the code enforces.
5. Add regression tests mirroring the existing paired-device 403 tests: a valid
   device token must get 403 on each gateway-only route.

---

## Finding 2 — LOW (build/reproducibility): `uv.lock` is untracked and CI still
## resolves dependencies fresh (PG1 only half-fixed)

**Evidence**

- `git status` shows `?? uv.lock` (untracked); it is not in `.gitignore`.
- `.github/workflows/ci.yml` still runs
  `python -m pip install -e ".[dev]" pytest-asyncio` with no lockfile input, so CI
  gets a fresh resolve on every run — the reproducibility problem the original
  review raised (and which `uv.lock` was generated to solve) remains in CI.

**Proposed fix**

- `git add uv.lock` and commit it.
- Switch the CI install step to `uv sync --frozen` (add `astral-sh/setup-uv`), or
  commit a pinned requirements export and `pip-sync` it. Keep the pytest matrix
  otherwise unchanged.

---

## Finding 3 — LOW (docs): pending pair codes are silently lost on gateway restart
## (SC1 remains open as a documentation task)

**Evidence**

- Pair codes are in-memory only (`pair_routes.py` claim flow; `device_tokens.py`
  module docstring: "Codes are hashed at rest; pair codes themselves are kept in
  memory only"). A gateway restart or crash discards every pending code.
- This is an acceptable trade-off (codes are single-use with a 5-minute TTL and
  rate-limited), but neither `README.md` (pairing section, :32, :151) nor
  `CHANGES.md` tells operators that a restart invalidates pending codes. The
  original SC1 proposed exactly this documentation step; it is still not done.

**Proposed fix**

- Add one line to the README pairing section and a CHANGES.md note: *"Pair codes
  live in memory only; restarting the gateway invalidates pending codes — the app
  must generate a fresh code from the loopback `/pair` page."* No code change
  needed; persistent storage would widen the attack surface for no real gain.

---

## Candidates examined and rejected (self-review)

- **"Device token accepted on keyless gateway" as a new bug** — `require_key`
  accepting device tokens on phone-scope routes is the intended design; the defect
  is only where a route promises gateway-key semantics (Finding 1).
- **`_serve_file_route` arbitrary-file-read** — rides the host's
  `validate_media_delivery_path` with resolved-symlink and denylist checks, fails
  closed to 404, and is the same check Telegram delivery uses. Not introduced by
  this diff; no evidence of a bypass.
- **Devices-file cache race** — the signature check is self-healing: a stale
  signature forces a reload on the next request, and the cached content is always
  a consistent snapshot taken after the stat. No stale-data path found.
- **`_load_devices_file` except-tuple gaps (OSError/AttributeError)** — pre-existing
  shape, atomic writes prevent partial files, and any failure is fail-closed (empty
  device list / 500, never an auth bypass). No realistic corruption path shown.
- **Synchronous `claim_pair_code` on the event loop** — one-shot, rate-limited,
  ~500-byte atomic write; negligible.
- **PTY WS returns 401 for device tokens while REST gateway routes return 403** —
  both reject; the 401 is asserted by the new tests, so it is deliberate. Cosmetic
  at most.
- **60 s negative cache delaying a newly configured key** — pre-existing
  config/env resolution chain with a narrow window; not introduced or worsened by
  this diff.