import json
import secrets

import pytest

from core.api import VaultApi
from core.markdown_codec import loads_vault


@pytest.fixture
def accounts(tmp_path):
    api = VaultApi(tmp_path)
    master = secrets.token_urlsafe(27) + "uH6!"
    assert api.create_vault(master, "Collection", False)["ok"]
    first = api.save_entry(dict(
        title="支付宝", username="Example", url="https://pay.test/login", password=secrets.token_urlsafe(),
        platform="Pay", tags=["personal"], private_fields={"PIN": secrets.token_urlsafe()},
    ))["saved_id"]
    second = api.save_entry(dict(
        title="second", username="example", url="https://pay.test/other", password=secrets.token_urlsafe(),
        platform="PAY", tags=["work"], aliases=["支付助手"], private_fields={"Other": secrets.token_urlsafe()},
    ))["saved_id"]
    try:
        yield api, master, first, second
    finally:
        api._shutdown()


@pytest.mark.parametrize("destination", ["archived", "closed", "trash"])
def test_account_lifecycle_and_csv(accounts, destination):
    api, master, first, second = accounts
    original = api.get_entry_for_edit(first)["entry"]
    assert not api.purge_trash_entry(first)["ok"]
    moved = api.move_accounts([first], destination)
    assert [e["id"] for e in moved["entries"]] == [second]
    assert moved["inactive"][0]["status"] == destination
    assert "private_fields" not in moved["inactive"][0]
    assert not moved["duplicate_groups"]
    assert not api.reveal_entry_secret(first, "password")["ok"]
    assert api.export_csv_content(master)["entry_count"] == 1
    api.lock_vault()
    assert not api.undo_organization(moved["undo_id"])["ok"]
    assert api.unlock_vault(master)["inactive"][0]["id"] == first
    assert api.move_accounts([first], "active")["ok"]
    recovered = api.get_entry_for_edit(first)["entry"]
    assert recovered["password"] == original["password"]
    assert recovered["private_fields"] == original["private_fields"]
    assert api.delete_entry(first)["ok"]
    purged = api.purge_trash_entry(first)
    assert not purged["inactive"] and "undo_id" not in purged
    assert first not in api._storage.vault_path.read_text(encoding="utf-8")


def test_undo_never_rolls_back_later_writes(accounts):
    api, master, first, second = accounts
    moved = api.move_accounts([first, second], "archived")
    assert len(api.undo_organization(moved["undo_id"])["entries"]) == 2
    assert not api.undo_organization(moved["undo_id"])["ok"]
    edited = api.batch_update_entries([first], "", ["office"], [])
    assert api.undo_organization(edited["undo_id"])["ok"]
    assert api.get_entry_for_edit(first)["entry"]["tags"] == ["personal"]
    removed = api.delete_entry(second)
    assert api.toggle_favorite(first)["ok"]
    assert not api.undo_organization(removed["undo_id"])["ok"]
    assert api.get_vault_data()["entries"][0]["favorite"]


def test_compare_merge_secrets_and_undo(accounts):
    api, master, first, second = accounts
    a = api.get_entry_for_edit(first)["entry"]
    b = api.get_entry_for_edit(second)["entry"]
    assert api.get_vault_data()["duplicate_groups"] == [[second, first]]
    preview = api.preview_duplicate(first, second)
    assert a["password"] not in json.dumps(preview) and b["password"] not in json.dumps(preview)
    choices = {row["key"]: row["default"] for row in preview["fields"]}
    choices["password"] = "right"
    assert not api.merge_duplicate(preview["preview_id"], {})["ok"]
    merged = api.merge_duplicate(preview["preview_id"], choices)
    assert merged["ok"] and not merged["duplicate_groups"]
    assert merged["inactive"][0]["id"] == second
    combined = api.get_entry_for_edit(first)["entry"]
    assert combined["url"] == a["url"] and combined["password"] == b["password"]
    assert combined["tags"] == ["personal", "work"] and combined["aliases"] == ["支付助手"]
    assert combined["private_fields"] == {**a["private_fields"], **b["private_fields"]}
    assert not api.merge_duplicate(preview["preview_id"], choices)["ok"]
    assert api.undo_organization(merged["undo_id"])["ok"]
    assert api.get_entry_for_edit(first)["entry"]["password"] == a["password"]
    assert api.get_entry_for_edit(second)["entry"]["password"] == b["password"]
    raw = api._storage.vault_path.read_text(encoding="utf-8")
    assert len(loads_vault(raw).entries) == 2 and a["password"] not in raw and b["password"] not in raw


def test_stale_preview_and_undo_after_external_change(accounts):
    api, master, first, second = accounts
    diff = api.preview_duplicate(first, second)
    renamed = api.rename_category("未分类", "项目")
    assert not api.merge_duplicate(diff["preview_id"], {})["ok"]
    assert api.undo_organization(renamed["undo_id"])["ok"]
    assert api.get_entry_for_edit(first)["entry"]["category"] == "未分类"
    deleted = api.delete_category("未分类", "新分类")
    assert api.get_entry_for_edit(first)["entry"]["category"] == "新分类"
    path = api._storage.vault_path
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    before = path.read_bytes()
    assert api.undo_organization(deleted["undo_id"])["conflict"]
    assert path.read_bytes() == before


def test_pending_password_not_hidden_by_organization(accounts):
    api, _, first, second = accounts
    assert api.manage_password_change(first, "stage", secrets.token_urlsafe())["ok"]
    assert not api.move_accounts([first, second], "archived")["ok"]
    assert not api.delete_entry(first)["ok"]
    assert not api.preview_duplicate(first, second)["ok"]
    assert len(api.get_vault_data()["entries"]) == 2


def test_pinyin_alias_and_platform_binding(accounts):
    api, master, first, second = accounts
    by_id = {e["id"]: e for e in api.get_vault_data()["entries"]}
    assert "zhifubao" in by_id[first]["phonetic"] and "zfb" in by_id[first]["phonetic"]
    assert "zfzs" in by_id[second]["phonetic"]
    linked = api.save_entry(dict(title="Other", login_via="PAY · example"))["saved_id"]
    assert api.unify_platform([first, second], "Pay")["ok"]
    assert api.get_entry_for_edit(linked)["entry"]["login_via"] == "Pay · example"
    api.lock_vault()
    assert api.unlock_vault(master)["ok"]
    assert api.get_entry_for_edit(second)["entry"]["aliases"] == ["支付助手"]
    assert api.import_csv_content(api.export_csv_content(master)["csv_text"])["skipped_duplicates"] == 3
