import secrets

import pytest

from core.api import VaultApi
from core.crypto import ACCOUNT_VERIFIER, VERIFIER_AAD
from core.importer import parse_imported_csv
from core.markdown_codec import loads_vault


def _master():
    return secrets.token_urlsafe(24) + "dF5!"


def test_add_sites_upgrade_and_preserve_across_edit_and_rotation(tmp_path):
    api = VaultApi(tmp_path)
    master = _master()
    try:
        assert api.create_vault(master, "Sites", False)["vault_version"] == 2
        data = {"title": "Sample", "username": "demo", "url": "https://example.test/a",
                "custom_fields": {"关联站点": "existing text"}}
        assert api.save_entry(data)["vault_version"] == 2
        entry = api.get_vault_data()["entries"][0]
        sites = ["https://login.example.test", "https://login.example.test:8443"]
        edit = dict(data, id=entry["id"], origins=sites + sites)
        result = api.save_entry(edit)
        assert result["vault_version"] == 4 and result["entries"][0]["origins"] == sites
        for bad in (["http://example.test"], ["https://*.test"], ["https://user@site.test"],
                    ["https://example.test/abc"], ["https://example.test:0"], "https://example.test"):
            assert not api.save_entry(dict(edit, origins=bad))["ok"]
        assert api.save_entry(dict(data, id=entry["id"]))["entries"][0]["origins"] == sites
        other = _master()
        assert api.change_master_password(master, other)["ok"]
        api.lock_vault()
        assert api.unlock_vault(other)["entries"][0]["origins"] == sites
        doc = loads_vault(api._storage.vault_path.read_text(encoding="utf-8"))
        assert doc.entries[0].custom_fields == data["custom_fields"]
        assert api._crypto.decrypt_token(doc.header.verifier, aad=VERIFIER_AAD) == ACCOUNT_VERIFIER
        csv = api.export_csv_content(other)["csv_text"]
        parsed = parse_imported_csv(csv)
        assert parsed["entries"][0].origins == sites
        assert parsed["rows"][0]["origins"] == sites
        assert api.import_csv_content(csv)["skipped_duplicates"] == 1
        assert api.save_entry(dict(edit, origins=[]))["vault_version"] == 4
    finally:
        api._shutdown()


def test_edit_sites_on_two_devices(tmp_path):
    master = _master()
    left = VaultApi(tmp_path)
    right = VaultApi(tmp_path)
    try:
        assert left.create_vault(master, "Merge", False)["ok"]
        original = ["https://remove.test"]
        eid = left.save_entry({"title": "A", "origins": original})["saved_id"]
        assert right.unlock_vault(master)["ok"]
        assert left.save_entry({"title": "A", "id": eid, "origins": ["https://new.test"]})["ok"]
        result = right.save_entry({"title": "A", "id": eid, "origins": original + ["https://b.test"]}, "merge")
        assert set(result["entries"][0]["origins"]) == {"https://new.test", "https://b.test"}
    finally:
        left._shutdown()
        right._shutdown()


def test_unknown_format_and_invalid_site_refused():
    with pytest.raises(ValueError, match="升级"):
        loads_vault("---\nvault_version: 5\n---\n")
    with pytest.raises(ValueError, match="HTTPS"):
        loads_vault("## Cat\n### Site\n#### MD-Vault · 账号管理\n- **关联站点**: http://site.test")
