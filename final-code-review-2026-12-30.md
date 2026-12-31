# Critical code review — hermes-mobile-plugin (final, consolidated)

**Date:** 2026-12-30 · **Scope:** this repository only (plugin source, tests, CI, packaging).
**Method:** every finding was checked against the current working tree, then re-checked in a
self-review pass. Candidates that did not survive verification are listed under
"Investigated and rejected." No finding relies on Hermes Agent host internals that were not
read here. This pass focused on the still-open information-disclosure item (R2); the
high/medium findings from earlier rounds were re-confirmed as fixed by the test suite and
the existing review files, not re-litigated.

**Baseline:** `.venv/bin/python -m pytest tests -q` → **287 passed, 1 skipped** (skip:
`tests/test_capabilities_routes.py`, needs a Hermes Agent install). `python -m compileall`
clean.

## Verdict

No critical or high-severity issue is open in the current tree. The high-severity
authentication findings from earlier rounds (device-token gateway scope, the fake
`require_key_strict`, keyless breadth, missing auth throttling) and the persistence/locking
findings are fixed and covered by `tests/test_security.py`, `tests/test_providers_routes.py`,
and `tests/test_pty_routes.py`. The one low-severity information-disclosure hardening item
(R2, raw exception text in 5xx bodies) has been addressed. The two documented items (R1, R3)
are accepted design trade-offs, not defects.

---

## Active finding — R2: raw exception text returned in 5xx error bodies (Low) — FIXED

`grep -rn "str(exc)" src/` finds the remaining sites. Most are 4xx validation responses
(truncated, behind `require_key`/`require_gateway`) — acceptable. Two 5xx sites returned raw
exception text to the caller; both are now genericized, with the exception logged
server-side. This is hardening, not a demonstrated leak: the routes are authenticated, and
no specific secret-leaking exception path was confirmed. Severity was Low.

### Fixed — `update_routes.py:154` (git update fallback)

Was: `return {"ok": False, "error": f"git fallback failed: {str(exc)[:200]}"}`. The truncated
git exception text could surface internal paths/branch state. Now:
```python
except Exception as exc:
    logger.exception("git update fallback failed")
    return {"ok": False, "error": "git fallback failed"}
```
(`update_routes.py` already defines `logger` at module level.)

### Fixed — `providers_routes.py:173` (endpoint validate)

Was: `str(exc)[:300]` / `str(exc)[:200]` in `error`/`message` with status 500. Now the
specific text stays server-side only:
```python
except Exception as exc:
    logger.exception("mobile providers validate failed")
    return _json_response({"ok": False, "reachable": False,
                           "error": "endpoint validation failed",
                           "message": "endpoint validation failed",
                           "models": []}, status=500)
```
(`logger.exception` was already present, so the detail is retained in the log.)

---

## Other findings (recorded in earlier review files, not re-verified in this pass)

- **R1 — pending pair codes are memory-only** (documented/accepted limitation). A restart
  inside the 5-minute pairing window forces re-pairing. See `SECURITY_REVIEW.md`. Smallest
  correct fix is to keep the documented limitation; persisting codes would widen the attack
  surface for no real gain.
- **R3 — one residual aiohttp `AppKey` deprecation warning** in `tests/test_security.py`
  (string app key `app["api_server_adapter"]`). See `SECURITY_REVIEW.md`. Fix: use the
  `API_SERVER_ADAPTER_KEY` `web.AppKey` instance already exported from `auth.py`.

---

## Investigated and rejected (self-review — not reported)

- **The 4xx `str(exc)` sites** — `capabilities_routes.py:319`, `system_routes.py:391,428`,
  `learning_graph_routes.py:47`, `commands_routes.py:132`, `kanban_routes.py:541`,
  `agent_profiles_routes.py:643,749,844,900`, `audio_routes.py:134,178,342` — these are
  bounded/truncated validation responses behind auth. Not information leaks. Not reported.
- **`audio_routes.py:157,192`** — these wrap `transcribe_audio`/`synthesize_speech`, whose
  5xx messages were genericized in `audio.py`; the `str(exc)` here is now the generic
  message, so no leak remains. Not reported.
- **`kanban_routes.py:111` (`_unavailable`)** — initially flagged as an R2 leak, but
  `_unavailable` is only ever called from `except KanbanUnavailable` blocks (lines
  451–762), and `KanbanUnavailable` carries intentional, user-friendly messages (e.g.
  "profile management is not available on this agent"). Surfacing it is safe, not a leak. A
  blanket genericization was attempted and correctly reverted because it broke
  `test_swarm_reports_unavailable_without_profile_support`, which pins that intended
  behavior. Not reported as a finding.
- **Device-token gateway scope / keyless breadth / missing throttling / persistence race**
  — earlier high/medium findings; fixed in the current tree and covered by tests. Not
  re-reported as open.
- **Edits to `app.py` / `agent.py` / `session.py` / `gateway_client.py` / `tools.py`** —
  these files do not exist in this repository (`find` and `git status` confirm). Any change
  attributed to them is invalid and is not claimed here.

## Not checked

- Hermes Agent host code (not in this repo): end-to-end credential treatment by the gateway.
- Mobile app token storage.
- Load/stress behaviour beyond code inspection; no benchmarks were run.
- CVE status of locked dependency versions (no advisory lookup performed).