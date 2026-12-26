import secrets
from datetime import datetime, timedelta
from pathlib import Path

from core.api import VaultApi
from core.health import audit_vault_health
from core.markdown_codec import dumps_vault, loads_vault
from core.models import AccountEntry


def test_password_age_only_changes_with_the_password(tmp_path: Path):
    api = VaultApi(tmp_path)
    master = secrets.token_urlsafe(24) + "aZ9!"
    path = Path(api.create_vault(master, use_starter_template=False)["vault_path"])
    payload = {"title": "Example", "password": secrets.token_urlsafe()}
    saved = api.save_entry(payload)
    payload["id"] = saved["saved_id"]
    assert saved["entries"][0]["password_changed_at"]
    doc = loads_vault(path.read_text("utf-8"))
    old = "2024-01-03 14:29"
    doc.entries[0].password_changed_at = old
    path.write_text(dumps_vault(doc), encoding="utf-8")
    assert api.reload_from_disk()["ok"]
    assert api.toggle_favorite(payload["id"])["entries"][0]["password_changed_at"] == old
    payload["notes"] = "New description"
    assert api.save_entry(payload)["entries"][0]["password_changed_at"] == old
    changed_master = secrets.token_urlsafe(24) + "bC7!"
    assert api.change_master_password(master, changed_master)["ok"]
    api.lock_vault()
    assert api.unlock_vault(changed_master)["entries"][0]["password_changed_at"] == old
    assert api.get_password_health_report()["report"]["summary"]["stale_count"] == 1
    exported = api.export_csv_content(changed_master)["csv_text"]
    imported = VaultApi(tmp_path / "imported")
    assert imported.create_vault(master, use_starter_template=False)["ok"]
    assert imported.import_csv_content(exported)["entries"][0]["password_changed_at"] == old
    imported._storage.stop_watching()
    payload["password"] = secrets.token_urlsafe()
    new_time = api.save_entry(payload)["entries"][0]["password_changed_at"]
    assert new_time and new_time != old
    assert api.get_password_health_report()["report"]["summary"]["stale_count"] == 0
    payload["password"] = ""
    assert not api.save_entry(payload)["entries"][0]["password_changed_at"]
    assert "密码变更时间" not in path.read_text("utf-8")
    api._storage.stop_watching()


def test_unknown_dates_and_exact_threshold():
    now = datetime(2026, 12, 1, 15, 30)
    cutoff = now - timedelta(days=180)
    entries = [
        AccountEntry(title="Old vault", updated_at="2000-01-01", password=secrets.token_urlsafe()),
        AccountEntry(title="Unclear", password_changed_at="not a date", password=secrets.token_urlsafe()),
        AccountEntry(title="Clock skew", password_changed_at="2040-01-01", password=secrets.token_urlsafe()),
        AccountEntry(title="Note", updated_at="2000-01-01"),
        AccountEntry(title="Boundary", password_changed_at=str(cutoff), password=secrets.token_urlsafe()),
        AccountEntry(title="Recent", password_changed_at=str(cutoff + timedelta(seconds=1)),
                     password=secrets.token_urlsafe()),
    ]
    report = audit_vault_health(entries, now=now)
    assert report["summary"]["unknown_password_age_count"] == 3
    assert [item["title"] for item in report["stale_entries"]] == ["Boundary"]
    assert report["stale_entries"][0]["age_days"] == 180


def test_import_and_handwritten_replacement_have_unknown_age(tmp_path: Path):
    api = VaultApi(tmp_path)
    path = Path(api.create_vault(secrets.token_urlsafe(24) + "Aa1!", use_starter_template=False)["vault_path"])
    imported = api.import_csv_content("title,password,updated_at\nExternal,example,2000-01-01\n")
    assert imported["entries"][0]["password_changed_at"] is None
    assert api.get_password_health_report()["report"]["summary"]["unknown_password_age_count"] == 1
    assert not api.import_csv_content("title,password,password_changed_at\nBad,example,wrong\n")["ok"]
    doc = loads_vault(path.read_text("utf-8"))
    doc.entries[0].password_changed_at = "2020-01-01"
    doc.entries[0].password = secrets.token_urlsafe()
    path.write_text(dumps_vault(doc), encoding="utf-8")
    assert api.reload_from_disk()["entries"][0]["password_changed_at"] is None
    api._storage.stop_watching()
