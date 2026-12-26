import io
import json
import os
import secrets
import struct
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from core import browser_settings
from core.api import VaultApi
from core.browser_bridge import EXTENSION, HOST, forward, native_request, valid_origin
from core.browser_settings import BrowserLink, make_manifest, manifest_path

EXT_ID = "ab" * 16
CALLER = f"chrome-extension://{EXT_ID}/"
SITE = "https://example.org:8443"


def _frame(request):
    payload = json.dumps(request).encode()
    return struct.pack("=I", len(payload)) + payload


def _response(frame):
    assert struct.unpack("=I", frame[:4])[0] == len(frame) - 4
    return json.loads(frame[4:])


def test_extension_permissions_and_host_registration():
    folder = Path(__file__).resolve().parents[1] / "browser_extension"
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["permissions"]) == {"activeTab", "nativeMessaging"}
    assert not {"host_permissions", "content_scripts", "background", "externally_connectable"}.intersection(manifest)
    assert (folder / manifest["action"]["default_popup"]).is_file()
    assert HOST in (folder / "popup.js").read_text(encoding="utf-8")
    config = make_manifest(Path(sys.executable), EXT_ID)
    assert config["allowed_origins"] == [CALLER]
    assert EXTENSION.fullmatch(CALLER)
    for invalid in ("", "a" * 31, "c" * 31 + "z", "*", "../profile"):
        with pytest.raises(ValueError):
            make_manifest(Path(sys.executable), invalid)


def test_extension_and_desktop_share_icons():
    project = Path(__file__).resolve().parents[1]
    extension = project / "browser_extension"
    assets = project / "ui" / "assets"
    manifest = json.loads((extension / "manifest.json").read_text(encoding="utf-8"))
    icons = manifest["icons"]
    toolbar = manifest["action"]["default_icon"]
    assert {"16", "32"} <= toolbar.keys()
    assert toolbar.items() <= icons.items()
    assert {"48", "128"} <= icons.keys()
    with Image.open(assets / "icon.ico") as desktop:
        for size, name in icons.items():
            with Image.open(extension / name) as icon:
                assert icon.size == (int(size), int(size))
                assert icon.size in desktop.ico.sizes()
                assert desktop.ico.getimage(icon.size).tobytes() == icon.tobytes()
    assert (extension / icons["64"]).read_bytes() == (assets / "icon-topbar.png").read_bytes()
    popup = extension / manifest["action"]["default_popup"]
    assert f'src="{icons["64"]}"' in popup.read_text(encoding="utf-8")


def test_origin_and_native_message_boundaries(tmp_path):
    for site in ("https://example.org", SITE, "https://[::1]:9443", "https://[2001:db8::1]",
                 "https://xn--fiqs8s.example"):
        assert valid_origin(site)
    for site in ("https://example.org:65536", "http://example.org", "file:///local", "https://example.org/",
                 "https://example.org?x=1", "https://example.org#fragment", "https://user@site.test",
                 "https://example.org\\path", "https://example.org\n", "https://[123:2]", None):
        assert not valid_origin(site)
    for frame in (_frame({"origin": SITE, "url": "private path"}), _frame({"origin": SITE + "/path"}),
                  _frame({"origin": "https://[123:2]:8443"}),
                  _frame({"action": "ping", "origin": SITE}), _frame({"origin": None}), _frame({"action": "open"}),
                  _frame(["open", SITE]), b"1", b"\x01\0\0\0{", b"\xff" * 4, _frame({"origin": SITE})[:-1]):
        output = io.BytesIO()
        native_request(CALLER, io.BytesIO(frame), output, tmp_path)
        assert _response(output.getvalue()) == {"status": "invalid"}
    output = io.BytesIO()
    native_request("https://example.org", io.BytesIO(_frame({"origin": SITE})), output, tmp_path)
    assert _response(output.getvalue()) == {"status": "invalid"}


def test_prepare_and_update_unpacked_extension(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_settings, "sys", SimpleNamespace(platform="darwin"))
    source = Path(__file__).resolve().parents[1] / "browser_extension"
    root = tmp_path / "MD-Vault" / "Browser"
    api = VaultApi(tmp_path)
    try:
        assert api.create_vault(secrets.token_urlsafe(24) + "Aa1!", "Browser test", False)["ok"]
        assert not api.prepare_browser_extension(False)["ok"]
        api._browser_link = BrowserLink(root, Path(sys.executable), source, api._open_site_search)
        folder = root / "extension"
        prepared = {"ok": True, "folder": str(folder)}
        assert api.prepare_browser_extension(False) == prepared
        assert (folder / "manifest.json").read_bytes() == (source / "manifest.json").read_bytes()
        assert (folder / "icons/16.png").read_bytes() == (source / "icons/16.png").read_bytes()
        (folder / "popup.js").write_text("old version", encoding="utf-8")
        assert api.prepare_browser_extension(False) == prepared
        assert (folder / "popup.js").read_bytes() == (source / "popup.js").read_bytes()
        assert api.browser_settings() == {"available": True, "pairs": {}, "errors": {}}
        assert api._browser_link.listener is None
        assert api.set_browser_pairing("Edge", EXT_ID)["pairs"] == {"Edge": EXT_ID}
        api.lock_vault()
        assert not api.prepare_browser_extension(False)["ok"]
        assert not api.set_browser_pairing("Edge", "")["ok"]
        assert forward(root, CALLER, None) == "connected"
        assert forward(root, CALLER, SITE) == "unavailable"
    finally:
        api._shutdown()


def test_paired_local_channel_and_revocation(tmp_path, monkeypatch):
    # Use the per-user file registration layout inside the temporary directory.
    # IPC uses the actual host OS transport and the CLI runs in a separate process.
    monkeypatch.setattr(browser_settings, "sys", SimpleNamespace(platform="darwin"))
    home = tmp_path / "home"
    base = tmp_path / "local" if sys.platform == "win32" else home / "Library" / "Application Support"
    root = base / "MD-Vault" / "Browser"
    seen = []

    def record_site(site):
        seen.append(site)
        return True

    program = Path(sys.executable)
    link = BrowserLink(root, program, tmp_path, record_site)
    try:
        assert link.listener is None
        link.update("Chrome", EXT_ID)
        assert manifest_path(root, "Chrome").is_file()
        assert link.pairs == {"Chrome": EXT_ID}
        assert forward(root, CALLER.replace("ab", "cd"), SITE) == "unpaired"
        assert forward(root, CALLER.replace("ab", "cd"), None) == "unpaired"
        output = io.BytesIO()
        native_request(CALLER, io.BytesIO(_frame({"action": "ping"})), output, root)
        assert _response(output.getvalue()) == {"status": "connected"}
        assert not seen
        frame = _frame({"origin": SITE})
        env = {**os.environ, "LOCALAPPDATA": str(base), "HOME": str(home)}
        run = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parents[1] / "app.py"), CALLER],
            input=frame, capture_output=True, timeout=15, env=env, check=True,
        )
        assert _response(run.stdout) == {"status": "opened"}
        assert seen == [SITE]
        assert SITE not in (root / "desktop.ipc").read_text(encoding="utf-8")
        link.update("Chrome", "")
        assert not link.pairs and link.listener is None
        assert not (root / "desktop.ipc").exists()
        assert not manifest_path(root, "Chrome").exists()
        assert forward(root, CALLER, SITE) == "unavailable"
        assert forward(root, CALLER, None) == "unavailable"
    finally:
        link.close()
