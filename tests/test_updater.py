import hashlib
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import zipfile
from pathlib import Path

import pytest

from core.api import VaultApi
from core.updater import (
    _extract_windows_exe_from_zip,
    _macos_swap_commands,
    apply_update_and_prepare_restart,
    _spawn_windows_powershell,
    _windows_hidden_creationflags,
    build_clean_subprocess_env,
    build_windows_updater_ps_script,
    check_for_updates,
    is_newer_version,
    parse_version,
    verify_sha256_from_sums,
)


def test_semantic_version_parsing_and_comparison():
    assert parse_version("v0.2.0") == (0, 2, 0, 1)
    assert parse_version("0.10.0") > parse_version("0.2.9")
    assert parse_version("v1.0.0") > parse_version("v1.0.0-beta.1")
    assert is_newer_version("v0.2.1", "0.2.0") is True
    assert is_newer_version("v0.2.0", "0.2.0") is False
    assert is_newer_version("v0.1.9", "0.2.0") is False


def test_check_for_updates_api_and_rate_limit_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("sys.platform", "win32")

    fake_release_json = json.dumps(
        {
            "tag_name": "v0.3.0",
            "html_url": "https://github.com/ataiben/md-vault/releases/tag/v0.3.0",
            "body": "- 新增本地一键自动更新",
            "published_at": "2026-11-11T10:00:00Z",
            "assets": [
                {
                    "name": "MD-Vault-Windows-x64.zip",
                    "browser_download_url": "https://example.com/MD-Vault-Windows-x64.zip",
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": "https://example.com/SHA256SUMS.txt",
                },
            ],
        }
    ).encode("utf-8")

    class DummyResp:
        def __init__(self, data: bytes, url: str = ""):
            self._data = data
            self._url = url

        def read(self) -> bytes:
            return self._data

        def geturl(self) -> str:
            return self._url

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=8.0: DummyResp(fake_release_json))
    res = check_for_updates(tmp_path, current_version="0.2.0")
    assert res["ok"] is True
    assert res["has_update"] is True
    assert res["latest_version"] == "0.3.0"
    assert res["asset_name"] == "MD-Vault-Windows-x64.zip"
    assert res["sha256_url"] == "https://example.com/SHA256SUMS.txt"

    # Simulate GitHub API 403 rate limit -> fallback to /releases/latest redirect
    def rate_limited_urlopen(req, timeout=8.0):
        url = req.full_url
        if "api.github.com" in url:
            raise urllib.error.HTTPError(url, 403, "rate limit exceeded", hdrs=None, fp=None)
        return DummyResp(b"", url="https://github.com/ataiben/md-vault/releases/tag/v0.4.0")

    monkeypatch.setattr("urllib.request.urlopen", rate_limited_urlopen)
    fallback_res = check_for_updates(tmp_path, current_version="0.2.0")
    assert fallback_res["ok"] is True
    assert fallback_res["has_update"] is True
    assert fallback_res["latest_version"] == "0.4.0"
    assert fallback_res["download_url"].endswith("/v0.4.0/MD-Vault-Windows-x64.zip")


def test_sha256_verification_and_windows_zip_extraction(tmp_path: Path):
    zip_path = tmp_path / "MD-Vault-Windows-x64.zip"
    dummy_exe_bytes = b"MZ" + (b"\x90" * (600 * 1024))
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("MD-Vault.exe", dummy_exe_bytes)
        zf.writestr("README.md", "hello")

    actual_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sums_ok = f"{actual_sha}  MD-Vault-Windows-x64.zip\n"
    assert verify_sha256_from_sums(zip_path, "MD-Vault-Windows-x64.zip", sums_ok) is True

    sums_tampered = f"{'0' * 64}  MD-Vault-Windows-x64.zip\n"
    with pytest.raises(ValueError, match="SHA-256"):
        verify_sha256_from_sums(zip_path, "MD-Vault-Windows-x64.zip", sums_tampered)

    extract_dir = tmp_path / "extracted"
    extract_dir.mkdir()
    extracted_exe = _extract_windows_exe_from_zip(zip_path, extract_dir)
    assert extracted_exe.name == "MD-Vault.exe"
    assert extracted_exe.stat().st_size == len(dummy_exe_bytes)

    # Verify PowerShell script safely quotes Chinese paths and single quotes
    cn_dir = tmp_path / "中文目录'测试"
    ps = build_windows_updater_ps_script(
        pid=12345,
        staged_exe=cn_dir / "MD-Vault.exe.new",
        target_exe=cn_dir / "MD-Vault.exe",
        temp_dir=extract_dir,
    )
    assert "Wait-Process -Id 12345" in ps
    assert "中文目录''测试" in ps


def test_update_requires_checksum_before_staging(tmp_path: Path):
    # Use urllib's real file handler and real verification, without installing anything.
    asset = tmp_path / "MD-Vault-Windows-x64.zip"
    asset.write_bytes(os.urandom(256))
    sums = tmp_path / "SHA256SUMS.txt"
    info = {"asset_name": asset.name, "download_url": asset.as_uri()}
    absent = apply_update_and_prepare_restart(tmp_path, info)
    assert not absent["ok"] and "缺少 SHA256SUMS.txt" in absent["error"]
    info["sha256_url"] = sums.as_uri()
    unavailable = apply_update_and_prepare_restart(tmp_path, info)
    assert not unavailable["ok"] and "SHA256SUMS.txt" in unavailable["error"]
    sums.write_text(f"{hashlib.sha256(asset.read_bytes()).hexdigest()}  other.zip\n", encoding="utf-8")
    unlisted = apply_update_and_prepare_restart(tmp_path, info)
    assert not unlisted["ok"] and "未找到" in unlisted["error"]
    sums.write_text(f"{'0' * 64}  {asset.name}\n", encoding="utf-8")
    corrupt = apply_update_and_prepare_restart(tmp_path, info)
    assert not corrupt["ok"] and "SHA-256" in corrupt["error"]


@pytest.mark.skipif(sys.platform == "win32", reason="The macOS updater uses /bin/sh and mv")
@pytest.mark.parametrize("incoming", [True, False])
def test_macos_bundle_swap_retains_previous_copy(tmp_path: Path, incoming):
    target = tmp_path / "Local user's MD-Vault.app"
    target.mkdir()
    (target / "original").write_text("installed", encoding="utf-8")
    staged = tmp_path / "MD-Vault.app"
    previous = tmp_path / "previous.app"
    if incoming:
        staged.mkdir()
        (staged / "new").write_text("new", encoding="utf-8")
    commands = _macos_swap_commands(target, staged, previous)
    result = subprocess.run(["/bin/sh", "-c", commands], capture_output=True, timeout=5)
    if incoming:
        assert result.returncode == 0
        assert (target / "new").is_file() and (previous / "original").is_file()
    else:
        assert result.returncode == 1
        assert (target / "original").is_file() and not previous.exists()


def test_auto_update_preference_persistence(tmp_path: Path):
    api = VaultApi(tmp_path)
    assert api.get_status()["auto_check_updates"] is True

    res = api.set_auto_check_updates(False)
    assert res["ok"] is True
    assert res["auto_check_updates"] is False

    # Switch vault path and ensure both vault_path and auto_check_updates coexist in .vault_prefs.json
    custom_md = tmp_path / "custom" / "my_vault.md"
    api._storage.set_vault_path(custom_md)

    api2 = VaultApi(tmp_path)
    st = api2.get_status()
    assert st["auto_check_updates"] is False
    assert Path(st["vault_path"]) == custom_md.resolve()
    api._storage.stop_watching()
    api2._storage.stop_watching()


def test_clean_env_and_windows_creationflags(monkeypatch):
    monkeypatch.setenv("_MEIPASS2", r"C:\Temp\_MEI99999")
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", r"C:\Temp\_MEI99999")
    monkeypatch.setenv("PYTHONPATH", r"C:\Temp\bad")
    monkeypatch.setenv("MDVAULT_KEEP_ME", "yes")

    clean = build_clean_subprocess_env()
    assert "_MEIPASS2" not in clean
    assert "_PYI_APPLICATION_HOME_DIR" not in clean
    assert "PYTHONPATH" not in clean
    assert clean.get("MDVAULT_KEEP_ME") == "yes"

    flags = _windows_hidden_creationflags()
    detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    assert (flags & create_no_window) != 0
    # Regression guard: DETACHED_PROCESS + CREATE_NO_WINDOW causes powershell.exe to exit without running
    assert (flags & detached) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell self-update E2E test")
def test_windows_powershell_swap_and_relaunch_e2e(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("_MEIPASS2", r"C:\Temp\_MEI_POLLUTED")

    app_dir = tmp_path / "app_dir"
    temp_dir = tmp_path / "temp_update"
    app_dir.mkdir()
    temp_dir.mkdir()
    (temp_dir / "dummy.zip").write_bytes(b"zip")

    target_cmd = app_dir / "FakeVaultUpdateTest.cmd"
    staged_cmd = app_dir / "FakeVaultUpdateTest.cmd.new"
    marker_file = app_dir / "relaunched_marker.txt"

    target_cmd.write_text("@echo off\r\necho OLD>nul\r\n", encoding="utf-8")
    staged_cmd.write_text(
        f'@echo off\r\necho UPDATED_MEI=%_MEIPASS2%> "{marker_file}"\r\n',
        encoding="utf-8",
    )

    # Use a non-existent PID so Wait-Process finishes immediately
    ps = build_windows_updater_ps_script(
        pid=99999999,
        staged_exe=staged_cmd,
        target_exe=target_cmd,
        temp_dir=temp_dir,
    )
    _spawn_windows_powershell(ps)

    deadline = time.time() + 10.0
    while time.time() < deadline and not marker_file.exists():
        time.sleep(0.2)

    assert marker_file.exists(), "Updated binary was not relaunched by PowerShell helper"
    assert not staged_cmd.exists(), "Staged .new file was not moved onto target"
    assert not temp_dir.exists(), "Temporary update folder was not cleaned up"
    marker_content = marker_file.read_text(encoding="utf-8").strip()
    assert marker_content == "UPDATED_MEI="
    assert not list(app_dir.glob("*.bak"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell self-update E2E test")
def test_windows_missing_download_preserves_installed_file(tmp_path: Path):
    target = tmp_path / "Original.cmd"
    marker = tmp_path / "original_restarted.txt"
    original = f'@echo off\r\necho RETAINED> "{marker}"\r\n'.encode("utf-8")
    target.write_bytes(original)
    temp_dir = tmp_path / "staging"
    temp_dir.mkdir()
    _spawn_windows_powershell(build_windows_updater_ps_script(
        99999999, tmp_path / "unavailable.cmd.new", target, temp_dir,
    ))
    deadline = time.monotonic() + 10
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert target.read_bytes() == original
    assert marker.exists() and not temp_dir.exists()
