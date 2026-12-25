"""M10 — diagnostic upload rotation, total size cap and atomic writes."""

from __future__ import annotations

import json

import pytest

from hermes_mobile_plugin import system_routes


class _Adapter:
    def _expected_api_key(self) -> str:
        return "test-key"


class _Req:
    def __init__(self, payload: dict, key: str = "test-key") -> None:
        self.app = {"api_server_adapter": _Adapter()}
        self.headers = {"Authorization": f"Bearer {key}"}
        self._body = json.dumps(payload).encode("utf-8")

    async def read(self) -> bytes:
        return self._body


def _payload(device="phone", log="line", version="1.0"):
    return {"device": device, "version": version, "log": log}


@pytest.fixture(autouse=True)
def diag_dir(tmp_path, monkeypatch):
    d = tmp_path / "diag"
    monkeypatch.setattr(system_routes, "_DIAG_DIR", d)
    return d


async def _post(device="phone", log="line", version="1.0", key="test-key"):
    resp = await system_routes._diag_route(
        _Req(_payload(device=device, log=log, version=version), key=key)
    )
    return resp.status, json.loads(resp.text)


@pytest.mark.asyncio
async def test_diag_rotates_and_keeps_at_most_three_files_per_device(diag_dir):
    for i in range(4):
        status, body = await _post(log=f"upload-{i}")
        assert status == 200 and body["ok"] is True

    names = sorted(p.name for p in diag_dir.iterdir())
    assert names == ["phone.log", "phone.log.1", "phone.log.2"]
    assert "upload-3" in (diag_dir / "phone.log").read_text()
    assert "upload-2" in (diag_dir / "phone.log.1").read_text()
    assert "upload-1" in (diag_dir / "phone.log.2").read_text()


@pytest.mark.asyncio
async def test_diag_rejects_when_total_directory_cap_is_reached(diag_dir, monkeypatch):
    monkeypatch.setattr(system_routes, "_DIAG_DIR_CAP", 200)
    diag_dir.mkdir(parents=True)
    # Another device fills the directory to the cap.
    (diag_dir / "other.log").write_bytes(b"x" * 250)

    status, body = await _post(log="new evidence")

    assert status == 507
    assert body == {"ok": False, "error": "diag storage full"}
    assert not (diag_dir / "phone.log").exists()
    assert (diag_dir / "other.log").read_bytes() == b"x" * 250


@pytest.mark.asyncio
async def test_diag_rejects_payload_over_two_mb(diag_dir):
    status, body = await _post(log="x" * (2 * 1024 * 1024 + 1))
    assert status == 413
    assert "2 MB" in body["error"]
    assert not diag_dir.exists() or not any(diag_dir.iterdir())


@pytest.mark.asyncio
async def test_diag_sanitizes_device_name_and_stays_inside_diag_dir(diag_dir, tmp_path):
    status, body = await _post(device="../../etc/passwd", log="hi")
    assert status == 200
    written = diag_dir / ".._.._etc_passwd.log"
    assert written.exists()
    assert body["path"] == str(written)
    assert written.resolve().is_relative_to(diag_dir.resolve())
    assert not (tmp_path / "etc").exists()


@pytest.mark.asyncio
async def test_diag_write_is_atomic_on_failure(diag_dir, monkeypatch):
    status, _ = await _post(log="original evidence")
    assert status == 200
    original = (diag_dir / "phone.log").read_text()

    def boom(src, dst):
        if str(src).endswith(".tmp"):
            raise OSError("disk full")
        return real_replace(src, dst)

    import os as _os
    real_replace = _os.replace
    monkeypatch.setattr(system_routes.os, "replace", boom)

    status, body = await _post(log="new evidence")
    assert status == 500
    assert body["ok"] is False
    assert (diag_dir / "phone.log").read_text() == original
    assert not list(diag_dir.glob("*.tmp"))
