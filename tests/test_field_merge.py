import json
import secrets
from pathlib import Path

import pytest

from core.api import VaultApi


@pytest.fixture
def windows(tmp_path: Path):
    first = VaultApi(tmp_path)
    master = secrets.token_urlsafe(24) + "Aa1!"
    assert first.create_vault(master, use_starter_template=False)["ok"]
    original = {
        "title": "Account", "category": "Work", "tags": ["common", "remove"],
        "password": secrets.token_urlsafe(), "private_fields": {"base": secrets.token_urlsafe()},
    }
    original["id"] = first.save_entry(original)["saved_id"]
    second = VaultApi(tmp_path)
    assert second.unlock_vault(master)["ok"]
    yield first, second, original
    first._storage.stop_watching()
    second._storage.stop_watching()


def test_disjoint_changes_same_account_and_named_fields(windows):
    a, b, entry = windows
    local = dict(entry, password=secrets.token_urlsafe(), tags=["common", "local"],
                 private_fields={**entry["private_fields"], "a": secrets.token_urlsafe()})
    remote = dict(entry, notes="from disk", tags=["common", "remove", "remote"],
                  private_fields={**entry["private_fields"], "b": secrets.token_urlsafe()})
    assert b.save_entry(remote)["ok"]
    assert a.save_entry(local)["conflict"]
    assert a.save_entry(local, "merge")["ok"]
    merged = a.get_entry_for_edit(entry["id"])["entry"]
    assert merged["password"] == local["password"] and merged["notes"] == "from disk"
    assert merged["tags"] == ["common", "local", "remote"]
    assert merged["private_fields"] == {**local["private_fields"], **remote["private_fields"]}
    assert b.reload_from_disk()["ok"]
    assert b.get_entry_for_edit(entry["id"])["entry"] == merged


def test_overlapping_changes_require_each_choice_and_stay_masked(windows):
    a, b, entry = windows
    local = dict(entry, notes="left", password=secrets.token_urlsafe(),
                 private_fields={"base": secrets.token_urlsafe()})
    remote = dict(entry, notes="right", password=secrets.token_urlsafe(), private_fields={})
    assert b.save_entry(remote)["ok"]
    before = b._storage.vault_path.read_bytes()
    diff = a.save_entry(local, "merge")
    assert diff["conflict"] and not diff["ok"]
    assert len(diff["field_conflicts"]) == 3
    for secret in [entry["password"], local["password"], remote["password"], local["private_fields"]["base"]]:
        assert secret not in json.dumps(diff)
    assert a.save_entry(local)["conflict"]
    assert a._storage.vault_path.read_bytes() == before
    choices = {row["key"]: "local" if row["label"] == "备注" else "remote"
               for row in diff["field_conflicts"]}
    assert a.save_entry(local, {"revision": diff["revision"], "choices": choices})["ok"]
    final = a.get_entry_for_edit(entry["id"])["entry"]
    assert final["password"] == remote["password"]
    assert final["notes"] == "left" and final["private_fields"] == {}


def test_deletion_conflict_and_recheck_after_preview(windows):
    a, b, entry = windows
    eid = entry["id"]
    assert b.save_entry(dict(entry, notes="v2"))["ok"]
    diff = a.delete_entry(eid, "merge")
    key = diff["field_conflicts"][0]["key"]
    assert b.save_entry(dict(entry, notes="v3"))["ok"]
    stale = a.delete_entry(eid, {"revision": diff["revision"], "choices": {key: "local"}})
    assert not stale["ok"] and stale["conflict"]
    retry = a.delete_entry(eid, "merge")
    assert a.delete_entry(eid, {"revision": retry["revision"], "choices": {key: "remote"}})["ok"]
    assert a.get_entry_for_edit(eid)["entry"]["notes"] == "v3"
    assert b.reload_from_disk()["ok"]
    assert b.delete_entry(eid)["ok"]
    diff = a.toggle_favorite(eid, "merge")
    assert diff["conflict"] and diff["field_conflicts"][0]["remote"] == "已删除"
    assert a.toggle_favorite(eid, {"revision": diff["revision"], "choices": {key: "remote"}})["entries"] == []


def test_late_external_save_is_not_overwritten(windows, monkeypatch):
    a, b, entry = windows
    assert b.save_entry(dict(entry, notes="remote"))["ok"]
    original_prune = a._storage.prune_backups
    path = a._storage.vault_path

    def change_during_backup(*args, **kwargs):
        original_prune(*args, **kwargs)
        path.write_text(path.read_text(encoding="utf-8") + "\n<!-- new external save -->\n", encoding="utf-8")

    monkeypatch.setattr(a._storage, "prune_backups", change_during_backup)
    assert a.toggle_favorite(entry["id"], "merge")["conflict"]
    assert "new external save" in path.read_text(encoding="utf-8")
    assert not a.get_vault_data()["entries"][0]["favorite"]


def test_unedited_combined_totp_input_does_not_override_external_change(windows):
    import base64

    a, b, entry = windows
    seed = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    updated = base64.b32encode(secrets.token_bytes(20)).decode("ascii")
    assert a.save_entry(dict(entry, totp_secret=seed, two_fa_recovery="backup"))["ok"]
    assert b.reload_from_disk()["ok"]
    draft = a.get_entry_for_edit(entry["id"])["entry"]
    draft["notes"] = "description only"
    assert b.save_entry(dict(entry, totp_secret=updated, two_fa_recovery="backup"))["ok"]
    assert a.save_entry(draft, "merge")["ok"]
    assert a.reveal_entry_secret(entry["id"], "totp_secret")["value"] == updated
    assert a.get_entry_for_edit(entry["id"])["entry"]["notes"] == "description only"


def test_failed_reload_does_not_consume_conflict(windows):
    a, b, entry = windows
    path = a._storage.vault_path
    path.write_text("", encoding="utf-8")
    assert not a.reload_from_disk()["ok"]
    assert a.toggle_favorite(entry["id"])["conflict"]
    assert not a.toggle_favorite(entry["id"], "merge")["ok"]
    assert path.read_bytes() == b""
