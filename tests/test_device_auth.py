"""Paired device tokens must authenticate the gateway core API too."""

from __future__ import annotations

from types import SimpleNamespace

from hermes_mobile_plugin import auth


def test_install_device_token_auth_accepts_valid_token(monkeypatch) -> None:
    class _Adapter:
        def _check_auth(self, request):
            return SimpleNamespace(status=401)

    adapter = _Adapter()
    monkeypatch.setattr(auth, "_verify_device_token", lambda token: token == "good-token")
    auth.install_device_token_auth(adapter)
    assert adapter._mobile_device_token_auth is True
    # Idempotent: second install leaves the already-wrapped method intact.
    wrapped = adapter._check_auth
    auth.install_device_token_auth(adapter)
    assert adapter._check_auth is wrapped

    req = lambda token: SimpleNamespace(headers={"Authorization": f"Bearer {token}"})
    assert adapter._check_auth(req("good-token")) is None
    assert adapter._check_auth(req("bad-token")).status == 401
    assert adapter._check_auth(SimpleNamespace(headers={})).status == 401


def test_install_device_token_auth_noop_without_check_auth() -> None:
    auth.install_device_token_auth(None)
    auth.install_device_token_auth(SimpleNamespace())
