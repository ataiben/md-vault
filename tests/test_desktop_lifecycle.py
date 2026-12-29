import stat
import subprocess
import sys
import threading

import pytest

from core.api import VaultApi
from core.instance import DesktopInstance


def test_second_process_wakes_owner_then_can_restart(tmp_path):
    runtime = tmp_path / "runtime"
    owner = DesktopInstance(runtime, tmp_path)
    assert owner.acquire()
    wake = threading.Event()
    owner.listen(wake.set)
    try:
        # Use the platform's real interprocess lock and file notification.
        second = """from pathlib import Path
import sys
from core.instance import DesktopInstance
root = Path(sys.argv[1])
instance = DesktopInstance(root / "runtime", root)
assert not instance.acquire()
instance.close()
"""
        subprocess.run([sys.executable, "-c", second, str(tmp_path)], timeout=15, check=True)
        assert wake.wait(6)
        other = DesktopInstance(runtime, tmp_path / "different")
        assert other.acquire()
        other.close()
    finally:
        owner.close()
    restarted = DesktopInstance(runtime, tmp_path)
    assert restarted.acquire()
    restarted.close()


def test_save_preferences_refuses_corrupt_settings(tmp_path):
    api = VaultApi(tmp_path)
    path = tmp_path / ".vault_prefs.json"
    try:
        path.write_text("{", encoding="utf-8")
        for result in (api.set_auto_lock_prefs(5, True), api.set_auto_check_updates(False)):
            assert not result["ok"] and path.name in result["error"]
        assert path.read_text(encoding="utf-8") == "{"
    finally:
        api._shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows read-only attribute prevents replacement")
def test_readonly_preferences_keep_old_lock_policy(tmp_path):
    api = VaultApi(tmp_path)
    path = tmp_path / ".vault_prefs.json"
    try:
        assert api.set_auto_lock_prefs(0, False)["ok"]
        path.chmod(stat.S_IREAD)
        result = api.set_auto_lock_prefs(1, True)
        assert not result["ok"] and path.name in result["error"]
        assert api.get_status()["auto_lock_minutes"] == 0
        assert not api.get_status()["lock_on_minimize"]
        assert not list(tmp_path.glob(".prefs-*"))
    finally:
        path.chmod(stat.S_IREAD | stat.S_IWRITE)
        api._shutdown()


def test_clipboard_shutdown_respects_replacement(tmp_path):
    api = VaultApi(tmp_path)
    # Isolate I/O only. Tests in test_storage_and_security also cover real Windows ownership.
    contents = []
    api._set_clipboard_text = lambda value, sensitive: contents.append(value)
    api._get_clipboard_text = lambda: contents[-1]
    assert api.copy_to_clipboard("first", 30, True)["ok"]
    first = api._clipboard_timer
    assert api.copy_to_clipboard("second", 30, True)["ok"]
    first.function()
    assert contents == ["first", "second"]
    contents.append("external")
    api._shutdown()
    assert contents[-1] == "external"
    assert api.copy_to_clipboard("third", 30, True)["ok"]
    api._shutdown()
    assert contents[-1] == "" and api._clipboard_timer is None
