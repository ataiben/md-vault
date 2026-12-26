import json
import secrets
from pathlib import Path

import pytest

from core.api import VaultApi
from core.markdown_codec import loads_vault


@pytest.fixture
def vault(tmp_path):
    api = VaultApi(tmp_path)
    assert api.create_vault(secrets.token_urlsafe(24) + "Aa1!", use_starter_template=False)["ok"]
    yield api
    api._storage.stop_watching()


def test_preview_is_redacted_and_commit_includes_only_selections(vault):
    secret = secrets.token_urlsafe()
    new = secrets.token_urlsafe()
    header = "title,url,username,password,note,two_fa_recovery\n"
    original = f"Site,https://example.org/login,demo,{secret},,one\n"
    assert vault.import_csv_content(header + original)["ok"]
    before = vault._storage.vault_path.read_bytes()
    source = (header + original + f"Site,https://example.org/login,demo,{secret},,two\n"
              + f"Other,https://example.org/signin,demo,{new},,one\n"
              + f"New,https://test.example,another,{new},password: {new},\n")
    preview = vault.preview_csv_content(source)
    assert preview["ok"]
    rows = preview["rows"]
    assert [r["kind"] for r in rows] == ["duplicate", "conflict", "conflict", "new"]
    assert rows[1]["different"] == ["恢复信息"]
    assert secret not in json.dumps(preview) and new not in json.dumps(preview)
    assert vault._storage.vault_path.read_bytes() == before
    token = preview["preview_id"]
    assert not vault.confirm_csv_import(token, [rows[0]["id"]])["ok"]
    chosen = [rows[1]["id"], rows[3]["id"]]
    result = vault.confirm_csv_import(token, chosen)
    assert result["ok"] and result["imported_count"] == 2 and result["protected_notes"] == 1
    assert len(result["entries"]) == 3
    assert not vault.confirm_csv_import(token, chosen)["ok"]
    assert vault.reveal_entry_secret(chosen[0], "2fa")["value"] == "two"
    assert new not in vault._storage.vault_path.read_text(encoding="utf-8")


def test_csv_cancel_lock_and_edit_invalidate_preview(vault):
    csv_text = "name,username,password\nService,example,  trailing spaces  "
    path = vault._storage.vault_path
    before = path.read_bytes()
    preview = vault.preview_csv_content(csv_text)
    vault.cancel_csv_import(preview["preview_id"])
    assert not vault.confirm_csv_import(preview["preview_id"], [preview["rows"][0]["id"]])["ok"]
    assert path.read_bytes() == before
    p2 = vault.preview_csv_content(csv_text)
    result = vault.import_csv_content(csv_text)
    eid = result["entries"][0]["id"]
    assert vault.reveal_entry_secret(eid, "password")["value"] == "  trailing spaces  "
    assert not vault.confirm_csv_import(p2["preview_id"], [])["ok"]
    p3 = vault.preview_csv_content(csv_text)
    assert vault.toggle_favorite(eid)["ok"]
    assert not vault.confirm_csv_import(p3["preview_id"], [])["ok"]
    assert not vault.preview_csv_content("name,password,password\nInvalid,one,two")["ok"]
    assert not vault.preview_csv_content("name,password\nInvalid,one,two")["ok"]
    p4 = vault.preview_csv_content(csv_text)
    vault.lock_vault()
    assert not vault.confirm_csv_import(p4["preview_id"], [])["ok"]


def test_batch_metadata_is_atomic_and_preserves_encrypted_fields(vault):
    ids = []
    for name in ("One", "Two", "Other"):
        ids.append(vault.save_entry({
            "title": name, "category": "Original", "password": secrets.token_urlsafe(),
            "private_fields": {"code": secrets.token_urlsafe()}, "tags": ["old"],
        })["saved_id"])
    assert vault.add_category("Target")["ok"]
    path = vault._storage.vault_path
    before = path.read_bytes()
    snapshots = len(vault.list_backups()["backups"])
    assert not vault.batch_update_entries([ids[0], "missing"], "Target", [], [])["ok"]
    assert not vault.batch_update_entries(ids, "", ["both"], ["both"])["ok"]
    assert path.read_bytes() == before
    result = vault.batch_update_entries(ids[:2], "Target", ["new"], ["old"])
    assert result["ok"] and result["changed_count"] == 2
    assert len(vault.list_backups()["backups"]) == snapshots + 1
    original = {e.id: e for e in loads_vault(before.decode()).entries}
    current = {e.id: e for e in loads_vault(path.read_text(encoding="utf-8")).entries}
    assert current[ids[2]] == original[ids[2]]
    for eid in ids[:2]:
        assert current[eid].tags == ["new"] and current[eid].category == "Target"
        assert current[eid].password == original[eid].password
        assert current[eid].private_fields == original[eid].private_fields
        assert current[eid].password_changed_at == original[eid].password_changed_at


def test_recent_paths_switch_requires_unlock_and_forget_keeps_file(vault, tmp_path: Path):
    old = vault._storage.vault_path.resolve()
    target = tmp_path / "another.md"
    assert not vault.switch_recent_vault(str(target))["ok"]
    assert vault._switch_vault_path(target)["ok"]
    assert not vault.recent_vaults()["ok"]
    master = secrets.token_urlsafe(24) + "Bb2!"
    assert vault.create_vault(master, use_starter_template=False)["ok"]
    assert vault.recent_vaults()["paths"] == [str(old)]
    switched = vault.switch_recent_vault(str(old))
    assert switched["ok"] and not switched["is_unlocked"]
    assert not vault.get_vault_data()["ok"]
    assert not vault.unlock_vault(master)["ok"]
    assert vault._switch_vault_path(target)["ok"]
    assert vault.unlock_vault(master)["ok"]
    assert vault.forget_recent_vault(str(old))["paths"] == []
    assert old.exists()
