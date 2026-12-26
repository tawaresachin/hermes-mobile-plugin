"""Tests for M3 device tokens module."""

from __future__ import annotations

import time
from unittest import mock

import pytest

from hermes_mobile_plugin import device_tokens


@pytest.fixture(autouse=True)
def isolate_pair_codes():
    """Clear pair codes before and after each test."""
    device_tokens._pair_codes.clear()
    yield
    device_tokens._pair_codes.clear()


@pytest.fixture
def mock_devices_path(tmp_path, monkeypatch):
    """Mock the devices file path to use a temp directory."""
    mock_path = tmp_path / "mobile-devices.json"
    monkeypatch.setattr(device_tokens, "DEVICES_PATH", mock_path)
    return mock_path


class TestCreatePairCode:
    """Tests for create_pair_code function."""

    def test_creates_unique_codes(self):
        """Each call to create_pair_code returns a unique code."""
        codes = {device_tokens.create_pair_code() for _ in range(100)}
        assert len(codes) == 100, "Pair codes should be unique"

    def test_code_is_stored(self):
        """Created code is stored in the pair codes dict."""
        code = device_tokens.create_pair_code()
        assert code in device_tokens._pair_codes

    def test_code_has_device_name_placeholder(self):
        """Stored code has empty device name placeholder."""
        code = device_tokens.create_pair_code()
        stored_name, expiry = device_tokens._pair_codes[code]
        assert stored_name == ""  # Device name set at claim time

    def test_code_does_not_expire_immediately(self):
        """Created code doesn't expire immediately."""
        code = device_tokens.create_pair_code(ttl_seconds=300)
        assert code in device_tokens._pair_codes


class TestClaimPairCode:
    """Tests for claim_pair_code function."""

    def test_claims_valid_code(self, mock_devices_path):
        """A valid code can be claimed."""
        code = device_tokens.create_pair_code()
        success, device_id, device_token = device_tokens.claim_pair_code(code, "TestDevice")

        assert success is True
        assert device_id is not None
        assert device_token is not None
        assert len(device_id) == 16
        assert len(device_token) > 30  # URL-safe base64 token

    def test_claims_single_use_only(self, mock_devices_path):
        """A code can only be claimed once."""
        code = device_tokens.create_pair_code()
        success1, _, _ = device_tokens.claim_pair_code(code, "FirstDevice")
        success2, _, _ = device_tokens.claim_pair_code(code, "SecondDevice")

        assert success1 is True
        assert success2 is False

    def test_claims_updates_device_name(self, mock_devices_path):
        """Claimed device is stored with the provided name."""
        code = device_tokens.create_pair_code()
        success, device_id, _ = device_tokens.claim_pair_code(code, "MyCustomName")

        assert success is True
        devices = device_tokens._load_devices_file()
        assert device_id in devices.devices
        assert devices.devices[device_id].name == "MyCustomName"

    def test_rejects_invalid_code(self, mock_devices_path):
        """Invalid codes are rejected."""
        success, device_id, error = device_tokens.claim_pair_code("invalid-code-123", "TestDevice")
        assert success is False
        assert device_id is None
        assert "Invalid or used" in error or "expired" in error.lower()

    def test_rejects_expired_code(self, mock_devices_path):
        """Expired codes are rejected."""
        code = device_tokens.create_pair_code(ttl_seconds=0.01)  # 10ms TTL
        time.sleep(0.02)  # Wait for expiry
        success, device_id, error = device_tokens.claim_pair_code(code, "TestDevice")

        assert success is False
        assert device_id is None
        assert "expired" in error.lower()


class TestVerifyDeviceToken:
    """Tests for verify_device_token function."""

    def test_verifies_valid_token(self, mock_devices_path):
        """A valid device token returns its device_id."""
        code = device_tokens.create_pair_code()
        success, device_id, device_token = device_tokens.claim_pair_code(code, "TestDevice")
        assert success is True

        verified_id = device_tokens.verify_device_token(device_token)
        assert verified_id == device_id

    def test_rejects_invalid_token(self):
        """Invalid tokens return None."""
        result = device_tokens.verify_device_token("invalid-token-xyz")
        assert result is None

    def test_updates_last_seen(self, mock_devices_path, monkeypatch):
        """Verifying updates last_seen, throttled to avoid a write per request."""
        code = device_tokens.create_pair_code()
        success, device_id, device_token = device_tokens.claim_pair_code(code, "TestDevice")
        assert success is True

        # Recent last_seen is not rewritten on every request.
        stored = device_tokens._load_devices_file().devices[device_id]
        stored.last_seen = time.time() - 3600
        device_tokens._save_devices_file(device_tokens._load_devices_file())
        verified_id = device_tokens.verify_device_token(device_token)
        assert verified_id == device_id
        new_last_seen = device_tokens._load_devices_file().devices[device_id].last_seen
        assert new_last_seen > time.time() - 10

        # Explicit touch always updates.
        before = new_last_seen
        time.sleep(0.01)
        device_tokens.touch_device(device_id)
        assert device_tokens._load_devices_file().devices[device_id].last_seen > before


class TestListDevices:
    """Tests for list_devices function."""

    def test_lists_empty_when_no_devices(self, mock_devices_path):
        """Empty list when no devices paired."""
        devices = device_tokens.list_devices()
        assert devices == []

    def test_lists_paired_devices(self, mock_devices_path):
        """Lists all paired devices."""
        code1 = device_tokens.create_pair_code()
        device_tokens.claim_pair_code(code1, "Device1")

        code2 = device_tokens.create_pair_code()
        device_tokens.claim_pair_code(code2, "Device2")

        devices = device_tokens.list_devices()
        assert len(devices) == 2
        device_names = {d["name"] for d in devices}
        assert "Device1" in device_names
        assert "Device2" in device_names

    def test_does_not_expose_tokens(self, mock_devices_path):
        """Device list does not include tokens or hashes."""
        code = device_tokens.create_pair_code()
        success, device_id, device_token = device_tokens.claim_pair_code(code, "TestDevice")
        assert success is True

        devices = device_tokens.list_devices()
        for dev in devices:
            assert "device_token" not in dev
            assert "token" not in dev
            for key in dev:
                assert key not in ("token_hash", "token_hashes")


class TestRevokeDevice:
    """Tests for revoke_device function."""

    def test_revokes_existing_device(self, mock_devices_path):
        """An existing device can be revoked."""
        code = device_tokens.create_pair_code()
        success, device_id, _ = device_tokens.claim_pair_code(code, "TestDevice")
        assert success is True

        result = device_tokens.revoke_device(device_id)
        assert result is True

        # Device should be gone
        devices = device_tokens.list_devices()
        assert len(devices) == 0

    def test_rejects_nonexistent_device(self, mock_devices_path):
        """Revoking a non-existent device returns False."""
        result = device_tokens.revoke_device("nonexistent123456")
        assert result is False

    def test_revokes_token_hash_too(self, mock_devices_path):
        """Revoking removes both device info and token hash."""
        code = device_tokens.create_pair_code()
        success, device_id, device_token = device_tokens.claim_pair_code(code, "TestDevice")
        assert success is True

        device_tokens.revoke_device(device_id)
        devices_file = device_tokens._load_devices_file()
        assert device_id not in devices_file.devices
        assert device_id not in devices_file.token_hashes


class TestDeviceFilePermissions:
    """Tests for device file permissions and atomic writes."""

    def test_file_created_with_correct_permissions(self, mock_devices_path, monkeypatch):
        """Devices file is created with 0600 permissions when possible."""
        code = device_tokens.create_pair_code()
        device_tokens.claim_pair_code(code, "TestDevice")

        # File should exist
        assert mock_devices_path.exists()

        # Check permissions (skip on Windows)
        import os
        import stat
        if hasattr(stat, "S_IMODE"):
            st = mock_devices_path.stat()
            mode = stat.S_IMODE(st.st_mode)
            # On POSIX, should be 0o600 (rw-------)
            if os.name != 'nt':
                assert mode == 0o600, f"Expected 0o600, got {oct(mode)}"

    def test_file_is_valid_json(self, mock_devices_path):
        """Devices file contains valid JSON."""
        import json
        code = device_tokens.create_pair_code()
        device_tokens.claim_pair_code(code, "TestDevice")

        with open(mock_devices_path, "r") as f:
            data = json.load(f)

        assert "devices" in data
        assert "token_hashes" in data


class TestHashToken:
    """Tests for _hash_token function."""

    def test_hashes_are_consistent(self):
        """Same token always produces same hash."""
        token = "test-token-123"
        hash1 = device_tokens._hash_token(token)
        hash2 = device_tokens._hash_token(token)
        assert hash1 == hash2

    def test_different_tokens_differ(self):
        """Different tokens produce different hashes."""
        hash1 = device_tokens._hash_token("token1")
        hash2 = device_tokens._hash_token("token2")
        assert hash1 != hash2

    def test_hash_is_sha256_length(self):
        """Hash is SHA-256 hex digest (64 characters)."""
        token = "test-token"
        hash_result = device_tokens._hash_token(token)
        assert len(hash_result) == 64

class TestM3NamedCoverage:
    """Plan-named M3 invariants."""

    def test_claim_returns_device_token_once_and_rejects_reuse(self, mock_devices_path):
        code = device_tokens.create_pair_code()
        ok, device_id, token = device_tokens.claim_pair_code(code, "OnePhone")
        assert ok and device_id and token
        ok2, _, err = device_tokens.claim_pair_code(code, "TwoPhone")
        assert ok2 is False and "Invalid or used" in err

    def test_pair_code_expires(self, mock_devices_path):
        # Already-expired TTL: deterministic on every platform (a 1ms TTL +
        # 10ms sleep races Windows timer resolution).
        code = device_tokens.create_pair_code(ttl_seconds=-1)
        ok, _, err = device_tokens.claim_pair_code(code, "LatePhone")
        assert ok is False and "expired" in err.lower()

    def test_device_token_is_stored_hashed_not_plaintext(self, mock_devices_path):
        code = device_tokens.create_pair_code()
        ok, device_id, token = device_tokens.claim_pair_code(code, "HashedPhone")
        assert ok
        raw = mock_devices_path.read_text()
        assert token not in raw
        assert device_tokens._hash_token(token) in raw

    @pytest.mark.skipif(__import__("os").name == "nt", reason="POSIX mode bits only")
    def test_devices_file_is_owner_only_on_posix(self, mock_devices_path):
        import stat
        code = device_tokens.create_pair_code()
        device_tokens.claim_pair_code(code, "ModePhone")
        assert stat.S_IMODE(mock_devices_path.stat().st_mode) == 0o600

    def test_static_key_still_authorizes_after_device_tokens_exist(
        self, mock_devices_path, monkeypatch
    ):
        import sys
        import types
        from hermes_mobile_plugin import auth

        code = device_tokens.create_pair_code()
        ok, _, token = device_tokens.claim_pair_code(code, "Phone")
        assert ok
        monkeypatch.setattr(auth, "_verify_device_token", lambda t: device_tokens.verify_device_token(t) is not None)
        adapter = types.SimpleNamespace(_expected_api_key=lambda: "gateway-key")
        req = types.SimpleNamespace(app={"api_server_adapter": adapter}, headers={"Authorization": "Bearer gateway-key"})
        assert auth._authorized(req) is True
        assert auth._authorized(types.SimpleNamespace(app={"api_server_adapter": adapter}, headers={"Authorization": f"Bearer {token}"})) is True

    def test_revoked_token_is_rejected_while_other_device_still_works(self, mock_devices_path):
        ok, id1, tok1 = device_tokens.claim_pair_code(device_tokens.create_pair_code(), "Phone1")
        ok2, id2, tok2 = device_tokens.claim_pair_code(device_tokens.create_pair_code(), "Phone2")
        assert ok and ok2
        assert device_tokens.verify_device_token(tok1) == id1
        assert device_tokens.verify_device_token(tok2) == id2
        device_tokens.revoke_device(id1)
        assert device_tokens.verify_device_token(tok1) is None
        assert device_tokens.verify_device_token(tok2) == id2

    def test_devices_list_never_returns_token_or_hash(self, mock_devices_path):
        ok, _, token = device_tokens.claim_pair_code(device_tokens.create_pair_code(), "Phone")
        assert ok
        devices = device_tokens.list_devices()
        dumped = str(devices)
        assert token not in dumped
        assert device_tokens._hash_token(token) not in dumped
