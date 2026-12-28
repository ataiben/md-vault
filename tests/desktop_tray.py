"""Run separately on a Windows desktop with Ctrl+Alt+K free: pytest tests/desktop_tray.py."""
import ctypes
import json
import secrets
import sys
import time
from concurrent.futures import Future
from pathlib import Path

import pytest

from core.api import VaultApi


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows Forms and the notification area")
def test_close_to_tray_and_hotkey(tmp_path: Path):
    import webview

    api = VaultApi(tmp_path)
    api._storage.set_auto_check_updates(False)
    master = secrets.token_urlsafe(24) + "Aa4!"
    assert api.create_vault(master, "Tray test", False)["ok"]
    assert api.save_entry({"title": "Sample", "url": "https://site.test", "password": secrets.token_urlsafe()})["ok"]
    api.lock_vault()
    page = Path(__file__).resolve().parents[1] / "ui" / "index.html"
    window = webview.create_window(
        "Tray test", str(page), js_api=api, hidden=True, focus=False, x=-16000, y=-16000,
    )
    api._bind_window(window)
    outcome = Future()

    def exercise():
        from System import Action

        user = ctypes.WinDLL("user32", use_last_error=True)
        user.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        user.IsWindowVisible.argtypes = [ctypes.c_void_p]
        js = window.evaluate_js

        def wait(predicate, label):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if predicate():
                    return
                time.sleep(0.05)
            raise AssertionError(label)

        def unlock():
            js("el('unlock-password').value=" + json.dumps(master) + "; el('unlock-form').requestSubmit()")
            wait(lambda: js("!!el('btn-detail-fav')"), "unlock")

        def close_button():
            # SC_CLOSE follows the title-bar X path. Bare WM_CLOSE is TaskManagerClosing.
            assert user.PostMessageW(hwnd, 0x0112, 0xF060, 0)
            wait(lambda: not user.IsWindowVisible(hwnd), "hide")
            assert not window.events.closed.is_set()
            assert shortcut.thread.is_alive() and shortcut.tray.Visible

        def invoke_shortcut():
            # Send WM_HOTKEY to our registered thread without typing in the user's apps.
            assert user.PostThreadMessageW(shortcut.thread.native_id, 0x0312, 1, 0)
            wait(lambda: user.IsWindowVisible(hwnd), "hotkey restore")

        def menu(index):
            window.native.Invoke(Action(lambda: shortcut.menu.Items[index].PerformClick()))

        try:
            assert window.events.loaded.wait(15)
            hwnd = window.native.Handle.ToInt64()
            js("window.el=id=>document.getElementById(id); void 0")
            wait(lambda: js("el('quick-key').textContent.length > 0"), "startup")
            window.show()
            unlock()
            js("el('btn-quick-key').click(); el('global-search-enabled').click(); el('modal-footer').lastChild.click()")
            wait(lambda: js("!el('btn-quit-app').classList.contains('hidden')"), "enable global shortcut")
            shortcut = api._global_search
            assert shortcut.tray.Visible
            assert api._storage.global_search_enabled
            reveal = "document.querySelector('.reveal-trigger[data-field-key=password]')"
            js(reveal + ".click()")
            wait(lambda: js(reveal + ".getAttribute('aria-pressed')==='true'"), "reveal")
            assert api._open_site_search("https://site.test")
            js("el('quick-query').value='Sample'; el('quick-query').dispatchEvent(new Event('input'))")
            window.minimize()
            wait(lambda: js(reveal + ".getAttribute('aria-pressed')==='false'"), "mask on minimize")
            window.restore()
            assert js("el('quick-query').value==='Sample' && el('quick-results').firstChild.matches('.active')")
            close_button()
            wait(lambda: js("!el('quick-query')"), "dismiss site search on tray close")
            assert api.get_status()["is_unlocked"]
            invoke_shortcut()
            wait(lambda: js("el('quick-results')?.children.length===1"), "search")
            js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))")
            wait(lambda: not user.IsWindowVisible(hwnd), "return to tray")
            menu(0)
            wait(lambda: user.IsWindowVisible(hwnd), "tray menu restore")
            assert not js("!!el('quick-query')")
            api.set_auto_lock_prefs(15, True)
            close_button()
            wait(lambda: js("!el('auth-screen').classList.contains('hidden')"), "lock on hide")
            assert not api.get_status()["is_unlocked"]
            invoke_shortcut()
            wait(lambda: js("document.activeElement.id==='unlock-password'"), "prompt to unlock")
            unlock()
            wait(lambda: js("!!el('quick-query')"), "search after unlock")
            js("el('quick-results').firstChild.click()")
            assert js("!el('quick-query') && el('detail-view').textContent.includes('Sample')")
            menu(1)
            wait(lambda: not api.get_status()["is_unlocked"], "tray menu lock")
            assert api.set_quick_search_shortcut("K", False)["ok"]
            assert not shortcut.thread.is_alive() and shortcut.tray is None
            assert api.set_quick_search_shortcut("K", True)["ok"]
            shortcut = api._global_search
            close_button()
            menu(3)
            assert window.events.closed.wait(8)
            assert not shortcut.thread.is_alive() and shortcut.tray is None
            outcome.set_result(True)
        except BaseException as exc:
            outcome.set_exception(exc)
            if not window.events.closed.is_set():
                api.quit_app()

    webview.start(exercise, private_mode=True)
    api._shutdown()
    assert outcome.result(timeout=10)
