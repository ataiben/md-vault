import base64
import io
import json
import secrets

import pytest
import zxingcpp
from PIL import Image

from core.api import VaultApi
from core.importer import parse_imported_csv
from core.qr import decode_totp_image
from core.totp import extract_totp_from_text, recovery_codes


def _seed():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def _qr(text):
    barcode = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
    return Image.fromarray(zxingcpp.write_barcode_to_image(barcode))


def _png(image):
    stream = io.BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


@pytest.fixture
def unlocked(tmp_path):
    api = VaultApi(tmp_path)
    master = secrets.token_urlsafe(24) + "Aa4!"
    assert api.create_vault(master, use_starter_template=False)["ok"]
    yield api, master
    api._storage.stop_watching()


def test_import_qr_replaces_only_active_seed(unlocked, tmp_path):
    api, _ = unlocked
    uri = "otpauth://totp/App?secret=" + _seed() + "&algorithm=SHA256&digits=8&period=45"
    png = _png(_qr(uri))
    path = tmp_path / "qr.png"
    path.write_bytes(png)
    assert decode_totp_image(path) == uri
    encoded = base64.b64encode(png).decode()
    old = _seed()
    codes = f"- [ ] {old}\n- [x] {secrets.token_urlsafe()}"
    first = api.import_totp_qr(codes, encoded)
    assert first == {"ok": True, "value": uri + "\n" + codes, "replacing": False}
    preview = api.preview_totp_secret(first["value"])
    assert preview["ok"] and preview["period"] == 45 and len(preview["code"]) == 8
    replaced = api.import_totp_qr(f"{codes}\nTOTP: {old}\n备用信息", encoded)
    assert replaced["replacing"] and replaced["value"] == f"{codes}\nTOTP: {uri}\n备用信息"
    assert not api.get_vault_data()["entries"]
    assert not api.import_totp_qr("", "invalid://")["ok"]
    api.lock_vault()
    assert not api.import_totp_qr("", encoded)["ok"]


def test_reject_ambiguous_unrelated_and_invalid_qr():
    with pytest.raises(ValueError, match="无法读取图片"):
        decode_totp_image(b"not an image")
    with pytest.raises(ValueError, match="未找到二维码"):
        decode_totp_image(_png(Image.new("L", (200, 200), 255)))
    for uri in ("https://example.com", "otpauth://hotp/Test?secret=" + _seed(),
                "otpauth://totp/Test?digits=6", "otpauth://totp/Test?secret=" + _seed() + "&period=0"):
        with pytest.raises(ValueError, match="动态码"):
            decode_totp_image(_png(_qr(uri)))
    left = _qr("otpauth://totp/A?secret=" + _seed())
    right = _qr("otpauth://totp/B?secret=" + _seed())
    pair = Image.new("L", (left.width + right.width + 20, max(left.height, right.height)), 255)
    pair.paste(left, (0, 0))
    pair.paste(right, (left.width + 20, 0))
    with pytest.raises(ValueError, match="多个二维码"):
        decode_totp_image(_png(pair))


def test_recovery_status_is_encrypted_and_reversible(unlocked):
    api, master = unlocked
    seed, first, second = _seed(), _seed(), secrets.token_urlsafe()
    codes = f"- [ ] {first}\n- [x] {second}"
    assert not extract_totp_from_text(codes)
    value = f"TOTP: {seed}\n备用说明\n{codes}"
    res = api.save_entry({"title": "App", "two_fa_recovery": value})
    row = res["entries"][0]
    entry_id = row["id"]
    assert row["has_totp"] and row["has_two_fa"]
    assert row["recovery_code_used"] == [False, True]
    assert all(v not in json.dumps(res) for v in (seed, first, second))
    assert api.reveal_entry_secret(entry_id, "recovery_text")["value"] == "备用说明"
    assert api.reveal_entry_secret(entry_id, "recovery:0")["value"] == first
    assert api.reveal_entry_secret(entry_id, "recovery:1")["value"] == second
    assert not api.reveal_entry_secret(entry_id, "recovery:-1")["ok"]
    before = api._storage.vault_path.read_bytes()
    for index in (-1, 2, True):
        assert not api.mark_recovery_code(entry_id, index, True)["ok"]
    assert api._storage.vault_path.read_bytes() == before
    assert api.mark_recovery_code(entry_id, 0, True)["entries"][0]["recovery_code_used"] == [True, True]
    on_disk = api._storage.vault_path.read_text(encoding="utf-8")
    assert all(v not in on_disk for v in (seed, first, second))
    api.lock_vault()
    assert not api.mark_recovery_code(entry_id, 0, False)["ok"]
    assert not api.reveal_entry_secret(entry_id, "recovery:0")["ok"]
    assert api.unlock_vault(master)["entries"][0]["recovery_code_used"] == [True, True]
    assert api.get_entry_totp(entry_id)["ok"]
    assert api.reveal_entry_secret(entry_id, "totp_secret")["value"] == seed
    assert f"- [x] {first}" in api.export_csv_content(master)["csv_text"]
    assert api.mark_recovery_code(entry_id, 0, False)["ok"]
    assert api.get_entry_for_edit(entry_id)["entry"]["two_fa_recovery"] == value
    assert recovery_codes("legacy note\ncode1\ncode2") == []


def test_legacy_standalone_seed_survives_recovery_edits(unlocked):
    api, master = unlocked
    seed = _seed()
    reference = "ref/" + seed + "/account"
    entry_id = api.save_entry({
        "title": "Standalone", "totp_secret": seed, "two_fa_recovery": reference,
    })["saved_id"]
    entry = api.get_entry_for_edit(entry_id)["entry"]
    assert extract_totp_from_text(entry["two_fa_recovery"]) == seed
    code = secrets.token_urlsafe(16)
    entry["two_fa_recovery"] += "\n- [ ] " + code
    assert api.save_entry(entry)["ok"]
    api.lock_vault()
    assert api.unlock_vault(master)["ok"]
    assert api.get_entry_totp(entry_id)["source"] == "totp_secret"
    assert api.reveal_entry_secret(entry_id, "totp_secret")["value"] == seed
    assert api.reveal_entry_secret(entry_id, "recovery:0")["value"] == code
    assert api.reveal_entry_secret(entry_id, "recovery_text")["value"] == reference


def test_expiry_and_login_provider_round_trip_and_validation(unlocked):
    api, master = unlocked
    data = {"title": "Linked", "platform": "Service", "login_via": "Apple · demo@example.org",
            "expires_on": "2028-02-29", "private_fields": {"API Key": secrets.token_urlsafe()}}
    saved = api.save_entry(data)
    assert saved["ok"]
    api.lock_vault()
    row = api.unlock_vault(master)["entries"][0]
    assert row["login_via"] == data["login_via"] and row["expires_on"] == data["expires_on"]
    assert row["private_field_names"] == ["API Key"]
    csv_text = api.export_csv_content(master)["csv_text"]
    imported = parse_imported_csv(csv_text)["entries"][0]
    for key in data:
        assert getattr(imported, key) == data[key]
    assert api.preview_csv_content(csv_text)["rows"][0]["kind"] == "duplicate"
    other = api.preview_csv_content(csv_text.replace("2028-02-29", "2029-03-01"))
    assert other["rows"][0]["different"] == ["凭据到期日"]
    original = api._storage.vault_path.read_bytes()
    for invalid in ("2027-02-29", "2028-2-29", "20280229", "invalid"):
        response = api.save_entry({**data, "expires_on": invalid})
        assert not response["ok"] and response["error_field"] == "expires_on"
        assert not api.preview_csv_content(csv_text.replace("2028-02-29", invalid))["ok"]
    assert not api.save_entry({**data, "login_via": "Apple\n## x"})["ok"]
    assert api._storage.vault_path.read_bytes() == original
