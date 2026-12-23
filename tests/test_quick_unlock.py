import os
import secrets
import sys
from pathlib import Path

import pytest

from core import quick_unlock
from core.api import VaultApi
from core.crypto import CryptoEngine, InvalidMasterPasswordError


def test_device_key_must_match_vault():
    engine, _, verifier = CryptoEngine.create_new(secrets.token_urlsafe(24))
    token = engine.encrypt_value("sample")
    restored = CryptoEngine.unlock_with_key(engine.device_key(), verifier)
    assert restored.decrypt_token(token) == "sample"
    with pytest.raises(InvalidMasterPasswordError):
        CryptoEngine.unlock_with_key(os.urandom(32), verifier)


def test_device_fallback(tmp_path):
    api = VaultApi(tmp_path)
    password = secrets.token_urlsafe(24)
    created = api.create_vault(password, use_starter_template=False)
    assert created["ok"]
    path = Path(created["vault_path"])
    original = path.read_bytes()
    assert not api.configure_quick_unlock(True, True, "wrong")["ok"]
    assert not api.lock_vault()["quick_unlock"]["enabled"]
    assert not api.configure_quick_unlock(True, True, password)["ok"]
    assert not api.unlock_with_device()["ok"]
    assert not api.get_status()["is_unlocked"]
    assert path.read_bytes() == original
    assert api.unlock_vault(password)["ok"]


@pytest.mark.skipif(sys.platform != "win32", reason="Needs Windows Passport KSP")
def test_unknown_windows_credential(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    api = VaultApi(tmp_path)
    password = secrets.token_urlsafe(24)
    assert api.create_vault(password, use_starter_template=False)["ok"]
    salt = api._doc.header.salt
    path = quick_unlock._record(salt)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"1" + os.urandom(256))
    assert api.lock_vault()["quick_unlock"]["automatic"]
    assert not api.unlock_with_device()["ok"]
    assert not api.get_status()["is_unlocked"]
    path.write_bytes(b"corrupt")
    assert not api.get_status()["quick_unlock"]["enabled"]
    assert not api.unlock_with_device()["ok"]
    assert api.unlock_vault(password)["ok"]


@pytest.mark.skipif(os.getenv("MD_VAULT_INTERACTIVE_AUTH") != "1",
                    reason="Requires a person at the device to accept OS prompts")
def test_native_device_unlock(tmp_path):
    api = VaultApi(tmp_path)
    password = secrets.token_urlsafe(24)
    created = api.create_vault(password, use_starter_template=True)
    assert created["ok"]
    api.lock_vault()
    expected = api.unlock_vault(password)
    assert expected["ok"]
    assert sorted(expected["entries"], key=lambda e: e["id"]) == sorted(
        created["entries"], key=lambda e: e["id"]
    )
    salt = api._doc.header.salt
    record = quick_unlock._record(salt)
    assert not record.exists()
    try:
        enrolled = api.configure_quick_unlock(True, True, password)
        assert enrolled["ok"], enrolled.get("error")
        assert enrolled["quick_unlock"]["automatic"]
        assert api._crypto.device_key() not in record.read_bytes()
        assert api.configure_quick_unlock(True, False)["ok"]
        status = api.lock_vault()
        assert status["quick_unlock"]["enabled"]
        assert not status["quick_unlock"]["automatic"]
        result = api.unlock_with_device()
        assert result["ok"], result.get("error")
        assert result["entries"] == expected["entries"]
        assert api.change_master_password(password, secrets.token_urlsafe(24))["ok"]
        assert not record.exists()
        assert not api.lock_vault()["quick_unlock"]["enabled"]
        assert not api.unlock_with_device()["ok"]
    finally:
        if record.exists():
            quick_unlock.disable(salt)
