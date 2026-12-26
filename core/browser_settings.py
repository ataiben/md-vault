"""Opt-in Native Messaging host registration, scoped to the current OS user."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, Optional

from core.browser_bridge import EXTENSION, HOST, SiteListener

BROWSERS = {"Chrome": "Google/Chrome", "Edge": "Microsoft Edge"}


def manifest_path(root: Path, browser: str) -> Path:
    if browser not in BROWSERS:
        raise ValueError("请选择 Chrome 或 Edge")
    if sys.platform == "win32":
        folder = root / browser
    else:
        folder = root.parent.parent / BROWSERS[browser] / "NativeMessagingHosts"
    return folder / f"{HOST}.json"


def make_manifest(program: Path, extension_id: str) -> dict:
    if not re.fullmatch(r"[a-p]{32}", extension_id):
        raise ValueError("扩展 ID 应为 32 个小写字母（a 到 p）")
    return {
        "name": HOST, "description": "MD-Vault site lookup", "type": "stdio",
        "path": str(program), "allowed_origins": [f"chrome-extension://{extension_id}/"],
    }


def _windows_key(browser: str) -> str:
    product = "Google\\Chrome" if browser == "Chrome" else "Microsoft\\Edge"
    return f"Software\\{product}\\NativeMessagingHosts\\{HOST}"


def _registered_path(browser: str) -> Optional[Path]:
    import winreg

    try:
        return Path(winreg.QueryValue(winreg.HKEY_CURRENT_USER, _windows_key(browser)))
    except FileNotFoundError:
        return None


def register(root: Path, browser: str, program: Path, extension_id: str) -> None:
    path = manifest_path(root, browser)
    if sys.platform == "win32":
        import winreg

        registered = _registered_path(browser)
        if registered and registered != path:
            raise OSError("此浏览器已有另一个 MD-Vault 主机，请先在原客户端解除配对")
    if extension_id:
        manifest = make_manifest(program, extension_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        if sys.platform == "win32":
            winreg.SetValue(winreg.HKEY_CURRENT_USER, _windows_key(browser), winreg.REG_SZ, str(path))
    else:
        if sys.platform == "win32" and registered:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _windows_key(browser))
        path.unlink(missing_ok=True)


class BrowserLink:
    def __init__(self, root: Path, program: Path, resources: Path, lookup: Callable[[str], bool]):
        self.root = root
        self.program = program
        self.resources = resources
        self.lookup = lookup
        self.pairs: Dict[str, str] = {}
        self.errors: Dict[str, str] = {}
        self.listener: Optional[SiteListener] = None
        self.refresh()

    def refresh(self) -> None:
        self.errors = {}
        pairs = {}
        for browser in BROWSERS:
            path = manifest_path(self.root, browser)
            try:
                if not path.exists():
                    continue
                manifest = json.loads(path.read_text(encoding="utf-8"))
                origins = manifest["allowed_origins"]
                if not isinstance(origins, list) or len(origins) != 1:
                    raise ValueError("主机配置中的来源无效")
                match = EXTENSION.fullmatch(origins[0])
                if not match or manifest != make_manifest(self.program, match[1]):
                    raise ValueError("程序位置或配对信息已更改，请重新配对")
                if sys.platform == "win32" and _registered_path(browser) != path:
                    raise ValueError("未找到本机注册信息，请重新配对")
                pairs[browser] = match[1]
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.errors[browser] = str(exc)
        self.pairs = pairs
        if not pairs:
            self.close()
        elif self.listener is None:
            try:
                self.listener = SiteListener(self.root, self._dispatch)
            except OSError as exc:
                self.errors.update({browser: f"本机通信未启动，请重新配对。{exc}" for browser in pairs})

    def _dispatch(self, caller: str, origin: Optional[str]) -> str:
        if caller not in (f"chrome-extension://{item}/" for item in self.pairs.values()):
            return "unpaired"
        if origin is None:
            return "connected"
        return "opened" if self.lookup(origin) else "unavailable"

    def update(self, browser: str, extension_id: str) -> None:
        try:
            register(self.root, browser, self.program, extension_id)
        finally:
            self.refresh()
        if browser in self.errors:
            raise OSError(self.errors[browser])

    def prepare_extension(self, open_folder: bool) -> Path:
        folder = self.root / "extension"
        shutil.copytree(self.resources, folder, dirs_exist_ok=True)
        if open_folder:
            if sys.platform == "win32":
                os.startfile(str(folder))
            else:
                subprocess.run(["open", str(folder)], check=True)
        return folder

    def close(self) -> None:
        if self.listener:
            self.listener.close()
            self.listener = None
