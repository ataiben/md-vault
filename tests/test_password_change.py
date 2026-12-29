import secrets

import pytest

from core.api import VaultApi
from core.crypto import CryptoIntegrityError
from core.markdown_codec import decrypt_entry_for_view, loads_vault


def _random():
    return secrets.token_urlsafe(27) + "kJ6!"


@pytest.fixture
def client(tmp_path):
    api = VaultApi(tmp_path)
    master, original = _random(), _random()
    assert api.create_vault(master, "Rotation", False)["ok"]
    eid = api.save_entry(dict(title="Example", password=original))["saved_id"]
    try:
        yield api, eid, master, original
    finally:
        api._shutdown()


def test_stage_reopen_rotate_and_confirm(client, tmp_path):
    api, eid, master, original = client
    new = _random()
    before = api.get_vault_data()["entries"][0]
    assert not api.manage_password_change(eid, "stage", original)["ok"]
    result = api.manage_password_change(eid, "stage", new)
    assert result["ok"] and result["vault_version"] == 4 and new not in str(result)
    entry = result["entries"][0]
    assert entry["has_pending_password"] and entry["password_changed_at"] == before["password_changed_at"]
    assert new not in api.export_csv_content(master)["csv_text"]
    assert not api.manage_password_change(eid, "stage", _random())["ok"]
    edited = api.get_entry_for_edit(eid)["entry"]
    assert new not in str(edited) and edited["password"] == original
    assert api.save_entry(dict(edited, notes="As before"))["ok"]
    revision = api._storage.vault_path.read_text(encoding="utf-8")
    sealed = loads_vault(revision).entries[0]
    sealed.pending_password = sealed.password
    with pytest.raises(CryptoIntegrityError):
        decrypt_entry_for_view(sealed, api._crypto)
    master2 = _random()
    assert api.change_master_password(master, master2)["ok"]
    api.lock_vault()
    assert not api.manage_password_change(eid, "confirm")["ok"]
    assert not api.reveal_entry_secret(eid, "pending_password")["ok"]
    api._shutdown()
    reopened = VaultApi(tmp_path)
    try:
        assert reopened.unlock_vault(master2)["entries"][0]["has_pending_password"]
        assert reopened.reveal_entry_secret(eid, "password")["value"] == original
        assert reopened.reveal_entry_secret(eid, "pending_password")["value"] == new
        assert not reopened.save_entry(dict(edited, password=_random()))["ok"]
        assert reopened.manage_password_change(eid, "confirm")["ok"]
        assert not reopened.manage_password_change(eid, "confirm")["ok"]
        assert reopened.reveal_entry_secret(eid, "password")["value"] == new
        assert not reopened.reveal_entry_secret(eid, "pending_password")["ok"]
        for file in tmp_path.rglob("*.md"):
            raw = file.read_text(encoding="utf-8")
            assert original not in raw and new not in raw
    finally:
        reopened._shutdown()


def test_stale_confirmation_and_discard(client, tmp_path):
    api, eid, master, original = client
    assert api.manage_password_change(eid, "stage", _random())["ok"]
    other = VaultApi(tmp_path)
    try:
        assert other.unlock_vault(master)["ok"]
        assert api.manage_password_change(eid, "discard")["ok"]
        assert not other.manage_password_change(eid, "confirm")["ok"]
        assert api.reveal_entry_secret(eid, "password")["value"] == original
        assert not api.get_vault_data()["entries"][0]["has_pending_password"]
    finally:
        other._shutdown()


def test_sync_conflict_keeps_new_and_current_password_as_a_pair(client, tmp_path):
    api, eid, master, original = client
    new = _random()
    assert api.manage_password_change(eid, "stage", new)["ok"]
    other = VaultApi(tmp_path)
    try:
        assert other.unlock_vault(master)["ok"]
        row = dict(other.get_entry_for_edit(eid)["entry"], password=new, confirm_pending=True)
        assert api.manage_password_change(eid, "discard")["ok"]
        response = other.save_entry(row, "merge")
        assert response["conflict"] and original not in str(response) and new not in str(response)
        conflict, = response["field_conflicts"]
        assert conflict["label"] == "登录密码与待确认密码"
        mode = {"revision": response["revision"], "choices": {conflict["key"]: "remote"}}
        assert other.save_entry(row, mode)["ok"]
        assert other.reveal_entry_secret(eid, "password")["value"] == original
        assert not other.reveal_entry_secret(eid, "pending_password")["ok"]
    finally:
        other._shutdown()


def test_editor_confirmation_must_match(client):
    api, eid, master, original = client
    new = _random()
    assert api.manage_password_change(eid, "stage", new)["ok"]
    row = api.get_entry_for_edit(eid)["entry"]
    assert not api.save_entry(dict(row, password=_random(), confirm_pending=True))["ok"]
    assert api.save_entry(dict(row, password=new, confirm_pending=True))["ok"]
    assert api.reveal_entry_secret(eid, "password")["value"] == new
    assert not api.get_vault_data()["entries"][0]["has_pending_password"]
