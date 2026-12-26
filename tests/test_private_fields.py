import json
import secrets
from pathlib import Path

import pytest

from core.api import VaultApi
from core.crypto import PRIVATE_VERIFIER, VERIFIER_AAD, VERIFIER_PLAINTEXT, CryptoIntegrityError
from core.markdown_codec import decrypt_entry_for_view, loads_vault
from core.models import PRIVATE_NOTE


def _master():
    return secrets.token_urlsafe(24) + "eX5!"


def test_private_field_lifecycle_and_rotation(tmp_path: Path):
    api = VaultApi(tmp_path)
    master = _master()
    created = api.create_vault(master, use_starter_template=False)
    assert created["vault_version"] == 2
    vault = Path(created["vault_path"])
    assert api._crypto.decrypt_token(loads_vault(vault.read_text("utf-8")).header.verifier,
                                     aad=VERIFIER_AAD) == VERIFIER_PLAINTEXT
    fields = {"API & TOTP": secrets.token_urlsafe(), PRIVATE_NOTE: "  第一行\n### 第二行\n "}
    saved = api.save_entry({"title": "测试", "private_fields": fields, "custom_fields": {"区域": "东区"}})
    assert saved["ok"] and saved["vault_version"] == 3
    eid = saved["saved_id"]
    assert saved["entries"][0]["private_field_names"] == list(fields)
    raw = vault.read_text("utf-8")
    assert all(value not in raw and value not in str(saved) for value in fields.values())
    doc = loads_vault(raw)
    assert doc.entries[0].custom_fields == {"区域": "东区"}
    assert api._crypto.decrypt_token(doc.header.verifier, aad=VERIFIER_AAD) == PRIVATE_VERIFIER
    assert all(value.startswith("ENC[v2:") for value in doc.entries[0].private_fields.values())
    doc.entries[0].private_fields["API & TOTP"] = doc.entries[0].private_fields[PRIVATE_NOTE]
    with pytest.raises(CryptoIntegrityError):
        decrypt_entry_for_view(doc.entries[0], api._crypto)

    assert api.save_entry({"id": eid, "title": "重命名"})["ok"]
    assert api.get_entry_for_edit(eid)["entry"]["private_fields"] == fields
    assert not api.save_entry({"id": eid, "title": "测试", "private_fields": {"bad**:": "x"}})["ok"]
    new_master = _master()
    assert api.change_master_password(master, new_master)["ok"]
    api.lock_vault()
    assert not api.reveal_entry_secret(eid, "private:API & TOTP")["ok"]
    assert not api.copy_entry_secret(eid, "private:API & TOTP")["ok"]
    assert api.unlock_vault(new_master)["ok"]
    for name, value in fields.items():
        assert api.reveal_entry_secret(eid, f"private:{name}")["value"] == value
    assert api.save_entry({"id": eid, "title": "测试", "private_fields": {}})["ok"]
    assert not api.reveal_entry_secret(eid, "private:API & TOTP")["ok"]
    assert not loads_vault(vault.read_text("utf-8")).entries[0].private_fields
    api._storage.stop_watching()


def test_csv_protect_notes_and_round_trip(tmp_path: Path):
    api = VaultApi(tmp_path)
    master = _master()
    created = api.create_vault(master, use_starter_template=False)
    secret = secrets.token_urlsafe()
    notes = f"password: {secret}"
    csv_text = f"title,username,notes\nExample,user,{notes}\nExample2,user,ordinary\n"
    result = api.import_csv_content(csv_text)
    assert result["ok"] and result["protected_notes"] == 1
    assert secret not in json.dumps(result)
    assert secret not in Path(created["vault_path"]).read_text("utf-8")
    assert result["entries"][1]["notes"] == "ordinary"
    assert api.import_csv_content(csv_text)["skipped_duplicates"] == 2
    assert not api.export_csv_content(_master())["ok"]
    exported = api.export_csv_content(master)["csv_text"]
    other = VaultApi(tmp_path / "other")
    assert other.create_vault(_master(), use_starter_template=False)["ok"]
    imported = other.import_csv_content(exported)
    assert imported["ok"] and imported["imported_count"] == 2
    eid = imported["entries"][0]["id"]
    assert other.reveal_entry_secret(eid, f"private:{PRIVATE_NOTE}")["value"] == notes
    malformed = other.import_csv_content("title,md_vault_private_fields\nBroken,[]\n")
    assert not malformed["ok"] and "第 2 行" in malformed["error"]
    api._storage.stop_watching()
    other._storage.stop_watching()


def test_external_private_fields_are_sealed_and_duplicates_rejected(tmp_path: Path):
    api = VaultApi(tmp_path)
    created = api.create_vault(_master(), use_starter_template=False)
    vault = Path(created["vault_path"])
    raw = vault.read_text("utf-8")
    field = "- **私密字段 · Example**: handwritten\n"
    raw += "\n## Test\n### External\n#### 密保与恢复信息\n" + field
    with pytest.raises(ValueError, match="重复"):
        loads_vault(raw + field)
    vault.write_text(raw, encoding="utf-8")
    reloaded = api.reload_from_disk()
    assert reloaded["ok"] and reloaded["auto_sealed"]
    assert "handwritten" not in vault.read_text("utf-8")
    eid = reloaded["entries"][0]["id"]
    assert api.reveal_entry_secret(eid, "private:Example")["value"] == "handwritten"
    api._storage.stop_watching()
