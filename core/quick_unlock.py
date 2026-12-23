"""One opt-in credential per vault salt and OS user, outside the Markdown file."""
import base64
import os
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from core.crypto import CryptoEngine

LABEL = {"win32": "Windows Hello", "darwin": "Mac 系统验证"}.get(sys.platform)


def _mac(operation, identity, data):
    if getattr(sys, "frozen", False):
        command = [str(Path(sys._MEIPASS) / "mdvault-auth")]
    else:
        command = ["/usr/bin/xcrun", "swift", str(Path(__file__).with_name("Auth.swift"))]
    result = subprocess.run(
        [*command, operation, identity], input=data, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=120,
    )
    if result.returncode == 2:
        raise OSError("此 Mac 无法使用安全隔区或系统验证")
    if result.returncode:
        raise OSError("Mac 系统验证已取消或失败，请检查 Touch ID 或系统密码设置")
    return result.stdout


def _record(salt):
    if not LABEL:
        raise OSError("当前系统不支持快捷解锁")
    identity = base64.b64decode(salt, altchars=b"-_", validate=True).hex()
    if len(identity) != 32:
        raise ValueError("快捷解锁需要标准密码库盐值")
    root = (Path(os.environ["LOCALAPPDATA"]) if sys.platform == "win32"
            else Path.home() / "Library" / "Application Support")
    return root / "MD-Vault" / "QuickUnlock" / identity


def status(salt):
    info = {"label": LABEL, "enabled": False, "automatic": False}
    if LABEL and salt:
        try:
            path = _record(salt)
            if path.is_file():
                data = path.read_bytes()
                if data[:1] not in (b"0", b"1") or len(data) < 2:
                    raise ValueError("本机快捷解锁凭据损坏")
                info.update(enabled=True, automatic=data[:1] == b"1")
        except (OSError, ValueError) as exc:
            info.update(error=str(exc))
    return info


def _write(path, automatic, wrapped):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write((b"1" if automatic else b"0") + wrapped)
            f.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def disable(salt):
    path = _record(salt)
    if sys.platform == "win32":
        from core import hello
        hello.remove(path.name)
    path.unlink(missing_ok=True)


def _recover(identity, wrapped):
    if sys.platform == "win32":
        from core import hello
        return hello.recover(identity, wrapped)
    return _mac("recover", identity, wrapped)


def enable(header, engine, automatic):
    path = _record(header.salt)
    if sys.platform == "win32":
        from core import hello
        hello.remove(path.name)
        wrapped = hello.protect(path.name, engine.device_key())
    else:
        wrapped = _mac("protect", path.name, engine.device_key())
    try:
        # Verify an actual user-presence operation before activating on startup.
        if _recover(path.name, wrapped) != engine.device_key():
            raise ValueError("系统返回的密钥不匹配")
        _write(path, automatic, wrapped)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        if sys.platform == "win32":
            hello.remove(path.name)
        raise


def set_automatic(salt, automatic):
    path = _record(salt)
    _write(path, automatic, path.read_bytes()[1:])


def unlock(header):
    path = _record(header.salt)
    data = path.read_bytes()
    if data[:1] not in (b"0", b"1"):
        raise ValueError("本机快捷解锁凭据损坏")
    key = _recover(path.name, data[1:])
    return CryptoEngine.unlock_with_key(key, header.verifier)
