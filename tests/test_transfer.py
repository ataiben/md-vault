import secrets
import sys
from types import SimpleNamespace

import pytest

from core.api import VaultApi
from core.transfer import verify_backup


def master():
    return secrets.token_urlsafe(27) + "uH6!"


@pytest.fixture
def windows(tmp_path, monkeypatch):
    # Only replace native file picking. All file I/O, authentication and checks are real.
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(OPEN_DIALOG=1, SAVE_DIALOG=2))
    home = tmp_path / "source"
    home.mkdir()
    api = VaultApi(home)
    key = master()
    assert api.create_vault(key, "Original", False)["ok"]
    first = api.save_entry(dict(title="Sample", password=master(), aliases=["主力"]))["saved_id"]
    assert api.manage_password_change(first, "stage", master())["ok"]
    other = api.save_entry(dict(title="Old login", password=master()))["saved_id"]
    assert api.move_accounts([other], "archived")["ok"]
    dest = tmp_path / "other"
    dest.mkdir()
    second = VaultApi(dest)
    paths = []
    picker = SimpleNamespace(create_file_dialog=lambda *args, **kwargs: paths.pop(0))
    second._window = api._window = picker
    try:
        yield api, second, key, paths
    finally:
        api._shutdown()
        second._shutdown()


def test_missing_library_not_a_new_install(tmp_path):
    api = VaultApi(tmp_path)
    assert not api.get_status()["vault_issue"]
    key = master()
    assert api.create_vault(key, "Mine", False)["ok"]
    live = api._storage.vault_path
    api._shutdown()
    moved = tmp_path / "moved.md"
    live.rename(moved)
    api = VaultApi(tmp_path)
    try:
        assert api.get_status()["vault_issue"] and not api.get_status()["exists"]
        assert not api.create_vault(master(), "Unexpected", False)["ok"]
        assert not live.exists()
        moved.rename(live)
        assert not api.get_status()["vault_issue"] and api.unlock_vault(key)["ok"]
        assert api._switch_vault_path(tmp_path / "another.md")["ok"]
        assert not api.get_status()["vault_issue"]
        assert api.create_vault(master(), "Other", False)["ok"]
    finally:
        api._shutdown()


@pytest.mark.parametrize("text", [
    "# 会议笔记\n### 参会人\n成员 A 和 B",
    "---\nvault_version: 2\nsalt: cut-short",
    "---\nvault_version: []\n---\n",
    "---\nkdf_iterations: 0\n---\n",
    "---\nvault_version: 2\nverifier: [\nconfidential-line\n---\n",
    "---\nvault_version: 2\nsalt: missing-verifier\n---\n",
])
def test_bad_files_never_initialized_or_echoed(tmp_path, text):
    api = VaultApi(tmp_path)
    try:
        path = api._storage.vault_path
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        original = path.read_bytes()
        status = api.get_status()
        assert status["vault_issue"] and "confidential-line" not in status["vault_issue"]
        assert not api.unlock_vault(master())["ok"]
        assert path.read_bytes() == original
    finally:
        api._shutdown()


def test_handwritten_account_can_still_be_initialized(tmp_path):
    api = VaultApi(tmp_path)
    try:
        path = api._storage.vault_path
        path.parent.mkdir(exist_ok=True)
        path.write_text("## Personal\n### Sample\n- **登录账号**: demo@example.org", encoding="utf-8")
        assert not api.get_status()["vault_issue"]
        key = master()
        assert api.unlock_vault(key)["entries"][0]["username"] == "demo@example.org"
        api.lock_vault()
        assert api.unlock_vault(key)["ok"]
    finally:
        api._shutdown()


def test_old_backup_and_bad_credential(windows, tmp_path):
    api, second, key, paths = windows
    live = api._storage.vault_path
    checked = verify_backup(live, key)
    assert not checked.summary["checksum"]
    assert checked.summary["entry_count"] == 2
    raw = live.read_text(encoding="utf-8")
    sample = next(entry for entry in api._doc.entries if entry.pending_password)
    assert sample.password in raw and sample.password != sample.pending_password
    damaged = tmp_path / "broken.md"
    damaged.write_text(raw.replace(sample.password, sample.pending_password), encoding="utf-8")
    paths.extend([[str(damaged)], [str(live)]])
    token = second.choose_backup_file()["token"]
    assert not second.check_backup(token, key)["ok"]
    token = second.choose_backup_file()["token"]
    assert second.check_backup(token, key)["ok"]
    second.lock_vault()
    assert not second.restore_backup_copy(token)["ok"]


def test_transfer_to_fresh_device_and_verify_before_switch(windows, tmp_path):
    api, second, key, paths = windows
    backup = tmp_path / "portable.md"
    dest = tmp_path / "restored.md"
    paths.extend([str(backup), [str(backup)], str(dest)])
    result = api.export_vault_file()
    assert result["ok"] and result["entry_count"] == 2
    assert api.backup_status()["last_backup"]["available"]
    assert api.backup_status()["snapshot_count"] >= 1
    assert api.backup_status()["last_backup"]["path"] == str(backup)
    original = backup.read_bytes()
    check = second.choose_backup_file()
    token = check["token"]
    assert not second.restore_backup_copy(token)["ok"]
    assert not second.check_backup(token, master())["ok"]
    info = second.check_backup(token, key)
    assert info["ok"] and info["checksum"] and info["entry_count"] == 2
    assert info["inactive_count"] == 1 and info["pending_count"] == 1
    assert not second.get_status()["exists"]
    restored = second.restore_backup_copy(token)
    assert restored["ok"] and not restored["is_unlocked"] and restored["vault_path"] == str(dest)
    assert backup.read_bytes() == original and "md-vault-backup-sha256" not in dest.read_text("utf-8")
    opened = second.unlock_vault(key)
    assert opened["entries"][0]["aliases"] == ["主力"] and opened["inactive"][0]["status"] == "archived"
    eid = opened["entries"][0]["id"]
    for field in ("password", "pending_password"):
        original_value = api.reveal_entry_secret(eid, field)["value"]
        assert original_value == second.reveal_entry_secret(eid, field)["value"]
        assert original_value.encode() not in original and original_value not in str(info)


def test_refuse_overwrite_and_detect_truncation_or_stale_preview(windows, tmp_path):
    api, other, key, paths = windows
    live = api._storage.vault_path
    backup = tmp_path / "copy.md"
    original = live.read_bytes()
    paths.extend([str(live), str(backup), [str(backup)], str(live), str(tmp_path / "new.md")])
    assert not api.export_vault_file()["ok"]
    assert live.read_bytes() == original
    assert api.export_vault_file()["ok"]
    token = other.choose_backup_file()["token"]
    assert other.check_backup(token, key)["ok"]
    assert not other.restore_backup_copy(token)["ok"]
    assert live.read_bytes() == original
    backup.write_bytes(backup.read_bytes()[:-80])
    assert not other.restore_backup_copy(token)["ok"]
    assert not (tmp_path / "new.md").exists()
    assert not other.check_backup(token, key)["ok"]
    assert not other.restore_backup_copy(token)["ok"]
    selected = other.get_status()["vault_path"]
    paths.append([str(backup)])
    opened = other.choose_existing_vault_file()
    assert not opened["ok"] and "备份校验失败" in opened["error"]
    assert other.get_status()["vault_path"] == selected
