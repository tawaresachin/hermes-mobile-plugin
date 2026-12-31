"""Per-device pairing tokens for M3 security enhancement.

Store device tokens and manage short-lived pairing codes. Tokens are stored
as SHA-256 hashes in HERMES_HOME/mobile-devices.json (mode 0600). Pair codes
are kept in memory only behind a lock: single use, 5-minute TTL, constant-time
compare.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .constants import HERMES_HOME

logger = logging.getLogger(__name__)

DEVICES_PATH = HERMES_HOME / "mobile-devices.json"

# Pair code settings
PAIR_CODE_TTL_SECONDS = 300  # 5 minutes
# Persist last_seen at most once per interval so an authenticated request
# does not rewrite mobile-devices.json every time.
_LAST_SEEN_WRITE_INTERVAL_SECONDS = 60.0

# Thread-safe storage for pair codes
_pair_codes: dict[str, tuple[str, float]] = {}  # code -> (device_name, timestamp)
_pair_codes_lock = threading.Lock()

# P1: small in-memory cache for the devices file so authenticated requests do
# not hit the disk every time. Keyed by (mtime_ns, size); every save clears it.
_devices_cache: tuple[tuple[int, int], DevicesFile] | None = None
_devices_cache_lock = threading.Lock()

# F3: serializes every load-modify-save cycle on mobile-devices.json so a
# concurrent revoke cannot be silently undone by a verify/touch write-back of
# a stale whole-file copy. Lock order: _devices_rw_lock (outermost) ->
# _devices_cache_lock (inner, taken only by _load/_save); never the reverse.
_devices_rw_lock = threading.RLock()


@dataclass
class DeviceInfo:
    """Device information stored in mobile-devices.json."""
    id: str
    name: str
    created_at: float
    last_seen: float


@dataclass
class DevicesFile:
    """Structure of the mobile-devices.json file."""
    devices: dict[str, DeviceInfo] = field(default_factory=dict)
    token_hashes: dict[str, str] = field(default_factory=dict)  # device_id -> token_hash


def _hash_token(token: str) -> str:
    """Hash a token using SHA-256 (never store plaintext tokens)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _copy_devices(devices: DevicesFile) -> DevicesFile:
    """Return an independent copy so callers never mutate cached state."""
    return DevicesFile(
        devices={
            dev_id: DeviceInfo(
                id=dev.id,
                name=dev.name,
                created_at=dev.created_at,
                last_seen=dev.last_seen,
            )
            for dev_id, dev in devices.devices.items()
        },
        token_hashes=dict(devices.token_hashes),
    )


def _load_devices_file() -> DevicesFile:
    """Load the devices file, returning empty if not found or invalid.

    Served from an in-memory cache keyed by (mtime_ns, size) so the event
    loop is not doing disk I/O on every authenticated request (P1). Callers
    receive an independent copy and may mutate it freely.
    """
    global _devices_cache
    try:
        stat = DEVICES_PATH.stat()
        signature = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return DevicesFile()
    with _devices_cache_lock:
        if _devices_cache is not None and _devices_cache[0] == signature:
            return _copy_devices(_devices_cache[1])
    try:
        with open(DEVICES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return DevicesFile()
        devices = {}
        for dev_id, dev_data in data.get("devices", {}).items():
            if isinstance(dev_data, dict):
                devices[dev_id] = DeviceInfo(
                    id=dev_id,
                    name=dev_data.get("name", "Unknown"),
                    created_at=dev_data.get("created_at", 0.0),
                    last_seen=dev_data.get("last_seen", 0.0),
                )
        raw_hashes = data.get("token_hashes", {})
        devices_file = DevicesFile(
            devices=devices,
            # F4: a tampered file may carry a non-dict token_hashes; coerce
            # so verify's .items() can never raise AttributeError -> 500.
            token_hashes=raw_hashes if isinstance(raw_hashes, dict) else {},
        )
    except Exception as e: # noqa: BLE001 — F4: a corrupt/tampered file
    # (non-UTF-8 bytes, truncated JSON, deleted between stat and open) must
    # fail closed to an empty store, never propagate into the auth decorator.
        logger.warning("Failed to load devices file: %s", e)
        return DevicesFile()
    with _devices_cache_lock:
        _devices_cache = (signature, devices_file)
    return _copy_devices(devices_file)


def _save_devices_file(devices: DevicesFile) -> None:
    """Save the devices file atomically with proper permissions.

    Raises on failure (P4): callers must not report success when the write
    did not land. The in-memory cache is always invalidated (P1).
    """
    global _devices_cache
    data = {
        "devices": {
            dev_id: {"name": dev.name, "created_at": dev.created_at, "last_seen": dev.last_seen}
            for dev_id, dev in devices.devices.items()
        },
        "token_hashes": devices.token_hashes,
    }

    # Write to temp file, then rename (atomic on POSIX)
    temp_path = DEVICES_PATH.with_suffix(".tmp")
    try:
        DEVICES_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(temp_path, DEVICES_PATH)
        try:
            os.chmod(DEVICES_PATH, 0o600)
        except OSError:
            pass  # Best effort on Windows
    except Exception as e:
        logger.error("Failed to save devices file: %s", e)
        temp_path.unlink(missing_ok=True)
        raise
    finally:
        with _devices_cache_lock:
            _devices_cache = None


def create_pair_code(ttl_seconds: int = PAIR_CODE_TTL_SECONDS) -> str:
    """Generate a new short-lived pairing code.

    Returns a one-time code that can be claimed exactly once within TTL seconds.
    """
    code = secrets.token_urlsafe(32)  # 43 chars of entropy
    now = time.monotonic()
    with _pair_codes_lock:
        for stale in [c for c, (_, exp) in _pair_codes.items() if now > exp]:
            del _pair_codes[stale]
        _pair_codes[code] = ("", now + ttl_seconds)
    return code


def claim_pair_code(code: str, device_name: str) -> tuple[bool, Optional[str], Optional[str]]:
    """Claim a pairing code and receive a device token.

    Returns (success, device_id, device_token) or (False, None, error_message).
    """
    if not isinstance(code, str) or not code:
        return False, None, "Invalid or used pairing code"

    now = time.monotonic()
    matched_code: Optional[str] = None
    expired = False
    with _pair_codes_lock:
        for candidate, (_, expiry) in _pair_codes.items():
            if hmac.compare_digest(candidate, code):
                matched_code = candidate
                if now > expiry:
                    del _pair_codes[candidate]
                    expired = True
                break
        if matched_code is None:
            return False, None, "Invalid or used pairing code"
        if expired:
            return False, None, "Pairing code expired"
        # Remove the code (single use)
        del _pair_codes[matched_code]

    # Generate device token and ID
    device_id = hashlib.sha256(f"{device_name}:{time.time()}:{secrets.token_hex(16)}".encode()).hexdigest()[:16]
    device_token = secrets.token_urlsafe(32)

    # Store in devices file. Serialized (F3) so a concurrent revoke cannot
    # interleave between our load and save and have its deletion overwritten.
    with _devices_rw_lock:
        devices = _load_devices_file()
        now = time.time()
        devices.devices[device_id] = DeviceInfo(
            id=device_id,
            name=device_name,
            created_at=now,
            last_seen=now,
        )
        devices.token_hashes[device_id] = _hash_token(device_token)
        _save_devices_file(devices)

    logger.info("New device paired: %s (%s)", device_name, device_id)
    return True, device_id, device_token


def verify_device_token(token: str) -> Optional[str]:
    """Verify a device token and return the device_id if valid.

    Returns device_id on success, None on failure.
    """
    if not token:
        return None
    token_hash = _hash_token(token)
    devices = _load_devices_file()

    for device_id, stored_hash in devices.token_hashes.items():
        if not isinstance(stored_hash, str):
            # F4: a tampered file may carry a non-str hash; compare_digest
            # would raise TypeError -> 500. Skip it and fail closed.
            continue
        if hmac.compare_digest(stored_hash, token_hash):
            now = time.time()
            device = devices.devices.get(device_id)
            if device is not None and (
                now - device.last_seen >= _LAST_SEEN_WRITE_INTERVAL_SECONDS
            ):
                # F3: re-read under the write lock before writing back. A
                # revoke that landed after our load must be honoured: saving
                # the stale whole-file copy would resurrect the device.
                with _devices_rw_lock:
                    fresh = _load_devices_file()
                    fresh_dev = fresh.devices.get(device_id)
                    if fresh_dev is not None:
                        fresh_dev.last_seen = now
                        try:
                            # Best effort: a failed last_seen write must not
                            # reject an otherwise valid token (P4 guards
                            # claims/revocations).
                            _save_devices_file(fresh)
                        except Exception:
                            logger.warning(
                                "hermes-mobile-plugin: last_seen update not persisted"
                            )
            return device_id
    return None


def list_devices() -> list[dict]:
    """List all devices (without exposing tokens or hashes)."""
    devices = _load_devices_file()
    return [
        {
            "id": dev.id,
            "name": dev.name,
            "created_at": dev.created_at,
            "last_seen": dev.last_seen,
        }
        for dev in devices.devices.values()
    ]


def revoke_device(device_id: str) -> bool:
    """Revoke a device by ID.

    Returns True if device was found and revoked, False otherwise.
    """
    # F3: serialize the load-modify-save so a concurrent verify/touch
    # write-back cannot clobber this deletion (and vice versa).
    with _devices_rw_lock:
        devices = _load_devices_file()
        if device_id not in devices.devices:
            return False

        del devices.devices[device_id]
        if device_id in devices.token_hashes:
            del devices.token_hashes[device_id]

        _save_devices_file(devices)
    logger.info("Device revoked: %s", device_id)
    return True


def touch_device(device_id: str) -> None:
    """Update last_seen for a device."""
    # F3: serialize the load-modify-save like every other device write.
    with _devices_rw_lock:
        devices = _load_devices_file()
        if device_id in devices.devices:
            devices.devices[device_id].last_seen = time.time()
            _save_devices_file(devices)


__all__ = [
    "DeviceInfo",
    "DevicesFile",
    "create_pair_code",
    "claim_pair_code",
    "verify_device_token",
    "list_devices",
    "revoke_device",
    "touch_device",
    "PAIR_CODE_TTL_SECONDS",
]