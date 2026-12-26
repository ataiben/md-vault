import json
import secrets
from pathlib import Path

import pytest

from core.api import VaultApi
from core.crypto import CryptoEngine
from core.markdown_codec import decrypt_entry_for_view, dumps_vault, loads_vault
from core.storage import VaultStorage


@pytest.fixture
def vault(tmp_path):
    api = VaultApi(tmp_path)
    assert api.create_vault(secrets.token_urlsafe(24) + "Aa1!", use_starter_template=False)["ok"]
    yield api
    api._storage.stop_watching()


def test_restore_one_password_or_entry_without_reverting_others(vault):
    old = secrets.token_urlsafe()
    new = secrets.token_urlsafe()
    token = secrets.token_urlsafe()
    saved = vault.save_entry({"title": "Original", "password": old, "private_fields": {"API": token}})
    eid = saved["saved_id"]
    assert vault.save_entry({
        "title": "Edited", "id": eid, "password": new, "notes": "new description",
        "private_fields": {},
    })["ok"]
    other = vault.save_entry({"title": "Unrelated"})["saved_id"]
    history = vault.list_backups(eid)["backups"]
    assert len(history) == 1 and "登录密码" in history[0]["fields"]
    name = history[0]["filename"]
    preview = vault.preview_backup(name)
    assert preview["ok"]
    assert {row["kind"] for row in preview["changes"]} == {"changed", "current_only"}
    response = json.dumps(preview)
    assert not any(secret in response for secret in [old, new, token])
    live = vault._storage.vault_path
    before = live.read_bytes()
    restored = vault.restore_backup(name, eid, True, preview["preview_id"])
    assert restored["ok"]
    assert any(p.read_bytes() == before for p in vault._storage.backup_dir.glob("*.md"))
    entry = vault.get_entry_for_edit(eid)["entry"]
    assert entry["password"] == old
    assert entry["title"] == "Edited" and entry["notes"] == "new description"
    assert not entry["private_fields"]
    assert not vault.restore_backup(name, eid, True, preview["preview_id"])["ok"]
    assert vault.restore_backup(name, eid)["ok"]
    recovered = vault.get_entry_for_edit(eid)["entry"]
    assert recovered["title"] == "Original" and recovered["private_fields"] == {"API": token}
    assert vault.get_entry_for_edit(other)["entry"]["title"] == "Unrelated"
    assert token not in live.read_text("utf-8")


def test_deleted_account_old_preview_and_external_conflict(vault):
    eid = vault.save_entry({"title": "Deleted"})["saved_id"]
    assert vault.delete_entry(eid)["ok"]
    name = vault.list_backups()["backups"][0]["filename"]
    preview = vault.preview_backup(name)
    assert preview["changes"][0]["kind"] == "deleted"
    assert not vault.restore_backup(name, eid, True, preview["preview_id"])["ok"]
    assert vault.save_entry({"title": "More recent"})["ok"]
    assert not vault.restore_backup(name, eid, False, preview["preview_id"])["ok"]
    assert len(vault.restore_backup(name, eid)["entries"]) == 2
    path = vault._storage.vault_path
    preview = vault.preview_backup(name)
    path.write_text(path.read_text("utf-8") + "\n", encoding="utf-8")
    before = path.read_bytes()
    assert vault.restore_backup(name, preview_id=preview["preview_id"])["conflict"]
    assert path.read_bytes() == before
    vault.lock_vault()
    assert not vault.preview_backup(name)["ok"]
    assert not vault.restore_backup(name, eid)["ok"]


def test_invalid_snapshot_and_failed_backup_never_replace_live_file(vault, monkeypatch):
    eid = vault.save_entry({"title": "First", "password": secrets.token_urlsafe()})["saved_id"]
    assert vault.toggle_favorite(eid)["ok"]
    storage = vault._storage
    name = vault.list_backups()["backups"][0]["filename"]
    before = storage.vault_path.read_bytes()
    old = loads_vault(storage.read_backup_markdown(name))
    old.entries[0].id = "changed_id"
    (storage.backup_dir / name).write_text(dumps_vault(old), encoding="utf-8")
    assert not vault.restore_backup(name)["ok"]
    assert storage.vault_path.read_bytes() == before
    assert vault.get_vault_data()["is_unlocked"]

    # A regular file where the backup directory should be forces a real filesystem error.
    blocked = storage.vault_path.parent / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(VaultStorage, "backup_dir", property(lambda self: blocked))
    failed = vault.toggle_favorite(eid)
    assert not failed["ok"] and "快照" in failed["error"]
    assert storage.vault_path.read_bytes() == before


def test_snapshot_names_match_exact_vault_only(tmp_path: Path):
    storage = VaultStorage(tmp_path)
    storage.set_vault_path(tmp_path / "work[1].md")
    storage.stop_watching()
    storage.backup_dir.mkdir()
    other = storage.backup_dir / "work[1]_old_20260301_200000.md"
    other.write_text("different vault", encoding="utf-8")
    own = storage.backup_dir / "work[1]_20260301_200000.md"
    own.write_text("this vault", encoding="utf-8")
    assert [b["filename"] for b in storage.list_backups()] == [own.name]
    with pytest.raises(ValueError):
        storage.read_backup_markdown(other.name)
    storage.prune_backups(storage.backup_dir, "work[1]", keep_recent=0, keep_hourly=0,
                          keep_daily=0, keep_weekly=0)
    assert other.exists() and not own.exists()


@pytest.mark.parametrize("operation", ["initialize", "unlock", "reload", "merge", "overwrite", "rotate"])
def test_handwritten_secrets_are_sealed_in_snapshot_before_replacement(tmp_path, operation):
    api = VaultApi(tmp_path)
    master = secrets.token_urlsafe(24) + "Aa4!"
    storage = api._storage
    path = storage.vault_path
    if operation != "initialize":
        assert api.create_vault(master, use_starter_template=False)["ok"]
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    before = path.read_text("utf-8") if path.exists() else ""
    pwd, private = secrets.token_urlsafe(), secrets.token_urlsafe()
    edit = ("\n## External\n### Handwritten\n<!-- id: external -->\n"
            f"- **登录密码**: {pwd}\n#### 密保与恢复信息\n- **私密字段 · Test**: {private}\n")
    path.write_text(before + edit, encoding="utf-8")
    try:
        if operation in ("initialize", "unlock"):
            api.lock_vault()
            if operation == "initialize":
                assert not api.unlock_vault("")["ok"]
                assert not storage.list_backups()
            result = api.unlock_vault(master)
        elif operation == "reload":
            result = api.reload_from_disk()
        elif operation == "rotate":
            result = api.change_master_password(master, secrets.token_urlsafe(24) + "Bb1!", "merge")
        else:
            result = api.save_entry({"title": "Local"}, conflict_mode=operation)
        assert result["ok"] and result["auto_sealed"]
        live = path.read_text(encoding="utf-8")
        snapshots = [storage.read_backup_markdown(item["filename"]) for item in storage.list_backups()]
        assert snapshots
        assert all(pwd not in text and private not in text for text in [live, *snapshots])
        old = loads_vault(snapshots[0])
        assert [e.id for e in old.entries] == ["external"]
        reader = CryptoEngine.unlock_existing(master, old.header.salt, old.header.verifier, old.header.kdf_iterations)
        restored = decrypt_entry_for_view(old.entries[0], reader)
        assert restored.password == pwd and restored.private_fields["Test"] == private
        reader.lock()
        if operation != "overwrite":
            assert api.reveal_entry_secret("external", "password")["value"] == pwd
    finally:
        storage.stop_watching()
