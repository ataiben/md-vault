"""Round trips that previously changed the meaning of Markdown and CSV input."""
import csv
import io
import json
import secrets

import pytest

from core.api import VaultApi
from core.importer import export_entries_to_csv, parse_imported_csv
from core.markdown_codec import dumps_vault, loads_vault
from core.models import AccountEntry, SecurityQA, VaultDocument, VaultHeader


@pytest.mark.parametrize("notes", [
    "Text\n# Title\n## Category\n### Account\n#### 密保与恢复信息\n- **登录密码**: not-a-field\n---",
    "Text\n---",
    "> Quoted text\n\n```\n### Examples\n```",
    "Original notes\n> Keep this as is",
])
def test_notes_cannot_become_credentials_or_account_headings(notes):
    original = AccountEntry(
        title="Original", category="目录索引", notes=notes, username="a`b", tags=["`tag", "tag``2", "a,b"],
    )
    other = AccountEntry(title="Other", category="Other", notes="### Heading\n---")
    vault = VaultDocument(header=VaultHeader(), categories=["Other", "目录索引"], entries=[original, other])
    for _ in range(2):
        vault = loads_vault(dumps_vault(vault))
        assert vault.categories == ["Other", "目录索引"]
        assert vault.entries == [other, original]
    handwritten = loads_vault("## 目录索引\n### A\n#### 备注说明\n> Example")
    assert handwritten.entries[0].category == "目录索引"
    assert handwritten.entries[0].notes == "> Example"


def test_native_csv_different_password_age_is_a_reviewable_conflict():
    current = AccountEntry(title="App", password=secrets.token_urlsafe(), password_changed_at="2025-03-01 09:00")
    earlier = current.model_copy(update={"password_changed_at": "2024-01-02 12:00"})
    csv_text = export_entries_to_csv([current, earlier, earlier])
    parsed = parse_imported_csv(csv_text, existing_entries=[current])
    assert [row["kind"] for row in parsed["rows"]] == ["duplicate", "conflict", "duplicate"]
    assert parsed["rows"][1]["different"] == ["密码变更时间"]
    assert [e.password_changed_at for e in parsed["entries"]] == [earlier.password_changed_at]


def test_reimport_native_csv_preserves_fields_and_only_hides_exact_duplicates(tmp_path):
    answer, secret = secrets.token_urlsafe(), secrets.token_urlsafe()
    original = AccountEntry(
        title="Sample", category="Cloud/Storage", username="test@example.org", notes="### Reminder\n---",
        password="  " + secret + " ", tags=["local;only", "work,cloud", "中文；标签"],
        security_questions=[SecurityQA(question="First question?", answer=answer)],
        custom_fields={"Region": "East"}, private_fields={"Private": secrets.token_urlsafe()},
    )
    exported = export_entries_to_csv([original])
    parsed = parse_imported_csv(exported)["entries"][0]
    assert parsed.model_dump(exclude={"id"}) == original.model_dump(exclude={"id"})
    master = secrets.token_urlsafe() + "Bb1!"
    api = VaultApi(tmp_path)
    assert api.create_vault(master, use_starter_template=False)["ok"]
    try:
        preview = api.preview_csv_content(exported)
        assert answer not in json.dumps(preview) and secret not in json.dumps(preview)
        entry_id = preview["rows"][0]["id"]
        assert api.confirm_csv_import(preview["preview_id"], [entry_id])["ok"]
        disk = api._storage.vault_path.read_text(encoding="utf-8")
        assert answer not in disk and secret not in disk
        api.lock_vault()
        assert len(api.unlock_vault(master)["entries"]) == 1
        assert api.reveal_entry_secret(entry_id, "qa_0")["value"] == answer
        assert api.reveal_entry_secret(entry_id, "password")["value"] == original.password
        assert api.preview_csv_content(exported)["rows"][0]["kind"] == "duplicate"
        changed = api.preview_csv_content(exported.replace(answer, secrets.token_urlsafe()))
        assert changed["rows"][0]["different"] == ["密保问答"]
        assert api.preview_csv_content(exported.replace("East", "West"))["rows"][0]["different"] == ["自定义字段"]
    finally:
        api._storage.stop_watching()


@pytest.mark.parametrize(("column", "data"), [
    ("md_vault_custom_fields", {"密码": "override"}),
    ("md_vault_custom_fields", {"A": "text\n### New entry"}),
    ("md_vault_security_questions", [{"question": "Q\n## Injected", "answer": "A"}]),
    ("md_vault_security_questions", [{"question": "missing answer"}]),
])
def test_bad_csv_metadata_never_changes_markdown_structure(column, data):
    text = io.StringIO()
    csv.writer(text).writerows([["title", column], ["App", json.dumps(data)]])
    with pytest.raises(ValueError, match="CSV 第 2 行"):
        parse_imported_csv(text.getvalue())
