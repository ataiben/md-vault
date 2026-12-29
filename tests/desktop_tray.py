"""Run separately on a Windows desktop with Ctrl+Alt+K free: pytest tests/desktop_tray.py."""
import ctypes
import json
import os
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
    # On a hosted desktop exercise the actual focusable window. Off-screen,
    # non-activating windows do not reproduce foreground restoration on Windows.
    local = not os.getenv("GITHUB_ACTIONS")
    window = webview.create_window(
        "Tray test", page.as_uri(), js_api=api, hidden=local, focus=not local,
        x=-16000 if local else None, y=-16000 if local else None,
    )
    native_closes = []
    window.events.closing += lambda: native_closes.append(time.monotonic())
    api._bind_window(window)
    outcome = Future()

    def exercise():
        from System import Action

        user = ctypes.WinDLL("user32", use_last_error=True)
        user.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        user.IsWindowVisible.argtypes = [ctypes.c_void_p]
        user.IsWindowEnabled.argtypes = [ctypes.c_void_p]
        user.GetForegroundWindow.restype = ctypes.c_void_p
        user.GetSystemMenu.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user.GetSystemMenu.restype = ctypes.c_void_p
        user.GetMenuState.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
        user.SendMessageTimeoutW.argtypes = [
            *user.PostMessageW.argtypes, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_size_t),
        ]
        js = window.evaluate_js

        def wait(predicate, label):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if predicate():
                    return
                time.sleep(0.05)
            state = js("[document.visibilityState, el('close-dialog').open, document.activeElement?.id, "
                       "window.dialogTransitions]")
            menu_state = user.GetMenuState(user.GetSystemMenu(hwnd, False), 0xF060, 0)
            raise AssertionError(f"{label} (visible={user.IsWindowVisible(hwnd)}, "
                                 f"enabled={user.IsWindowEnabled(hwnd)}, foreground={user.GetForegroundWindow()==hwnd}, "
                                 f"menu={menu_state}, closes={len(native_closes)}, webview={state})")

        def unlock():
            js("el('unlock-password').value=" + json.dumps(master) + "; el('unlock-form').requestSubmit()")
            wait(lambda: js("!!el('btn-detail-fav')"), "unlock")

        def close_button():
            # SC_CLOSE follows the title-bar X and Alt+F4 path.
            assert user.PostMessageW(hwnd, 0x0112, 0xF060, 0)

        def ask(label="close prompt", *, sent=False):
            if sent:
                # The title bar sends WM_SYSCOMMAND synchronously; also exercise
                # the posted form of the same request on every round.
                result = ctypes.c_size_t()
                assert user.SendMessageTimeoutW(hwnd, 0x0112, 0xF060, 0, 0x0002, 3000, ctypes.byref(result))
            else:
                close_button()
            wait(lambda: js("el('close-dialog').open"), label)
            assert user.IsWindowVisible(hwnd)

        def hidden():
            wait(lambda: not user.IsWindowVisible(hwnd), "hide")
            assert not window.events.closed.is_set()
            assert controls.tray.Visible
            if api._global_search:
                assert api._global_search.thread.is_alive()

        def invoke_shortcut():
            # Send WM_HOTKEY to our registered thread without typing in the user's apps.
            assert user.PostThreadMessageW(shortcut.thread.native_id, 0x0312, 1, 0)
            wait(lambda: user.IsWindowVisible(hwnd), "hotkey restore")

        def menu(index):
            window.native.Invoke(Action(lambda: controls.menu.Items[index].PerformClick()))

        try:
            assert window.events.loaded.wait(15)
            hwnd = window.native.Handle.ToInt64()
            js("window.el=id=>document.getElementById(id); void 0")
            wait(lambda: js("el('quick-key').textContent.length > 0"), "startup")
            js("""window.dialogTransitions = [];
                new MutationObserver(() => dialogTransitions.push(el('close-dialog').open))
                  .observe(el('close-dialog'), {attributes:true, attributeFilter:['open']}); void 0""")
            controls = api._window_controls
            assert controls and api._global_search is None
            window.show()
            ask()
            js("el('close-remember').click(); el('close-cancel').click()")
            assert api._storage.close_action == "ask"
            unlock()
            assert js("!el('btn-quit-app').classList.contains('hidden')")
            js("el('btn-quick-search').click(); el('quick-query').value='Sample'")
            ask()
            assert js("!el('close-remember').checked")
            assert not api._open_site_search("https://site.test")
            js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))")
            assert js("!el('close-dialog').open && el('quick-query').value==='Sample'")
            js("el('btn-modal-close').click()")
            # Restore as soon as the window disappears. A new close must work even
            # while the previous background request is returning through WebView.
            for index in range(4):
                ask(f"close prompt on round {index + 1}")
                js("el('close-background').click()")
                hidden()
                assert api._storage.close_action == "ask" and api._global_search is None
                menu(0)
                wait(lambda: user.IsWindowVisible(hwnd), "tray restore without shortcut")
                ask(f"immediate title close after restore {index + 1}", sent=True)
                js("el('close-cancel').click()")
                assert not js("el('close-dialog').open")

            # A registration conflict must not disable the independent close handler.
            assert user.RegisterHotKey(None, 97, 0x4003, ord("K"))
            try:
                assert not api.set_quick_search_shortcut("K", True)["ok"]
                ask()
                js("el('close-remember').click(); el('close-background').click()")
                hidden()
                assert api._storage.close_action == "background"
                menu(0)
            finally:
                assert user.UnregisterHotKey(None, 97)
            wait(lambda: user.IsWindowVisible(hwnd), "restore after hotkey conflict")
            js("el('btn-quick-key').click(); el('global-search-enabled').click(); el('modal-footer').lastChild.click()")
            wait(lambda: js("!el('global-search-enabled')"), "enable global shortcut")
            shortcut = api._global_search
            assert shortcut.thread.is_alive() and controls.tray.Visible
            assert api._storage.global_search_enabled and api._storage.close_action == "background"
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
            hidden()
            wait(lambda: js("!el('quick-query')"), "dismiss site search on tray close")
            assert api.get_status()["is_unlocked"]
            invoke_shortcut()
            wait(lambda: js("el('quick-results')?.children.length===1"), "search")
            js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))")
            wait(lambda: not user.IsWindowVisible(hwnd), "return to tray")
            menu(0)
            wait(lambda: user.IsWindowVisible(hwnd), "tray menu restore")
            assert not js("!!el('quick-query')")
            js("el('btn-close-settings').click(); document.querySelector('[name=close-action][value=ask]').click()")
            js("el('modal-footer').lastChild.click()")
            wait(lambda: js("!document.querySelector('[name=close-action]')"), "reset to ask")
            assert api._storage.close_action == "ask" and api._storage.global_search_enabled
            js("el('btn-new-entry').click(); el('field-title').value='Draft'")
            js("el('field-title').dispatchEvent(new Event('input',{bubbles:true}))")
            ask()
            js("el('close-remember').click(); el('close-quit').click()")
            assert js("!!el('unsaved-editor')")
            js("el('modal-footer').firstChild.click()")
            assert js("el('field-title').value==='Draft'") and api._storage.close_action == "ask"
            js("el('btn-cancel-edit').click(); el('modal-footer').querySelector('.btn-danger-ghost').click()")
            api.set_auto_lock_prefs(15, True)
            ask()
            js("el('close-remember').click(); el('close-background').click()")
            hidden()
            wait(lambda: js("!el('auth-screen').classList.contains('hidden')"), "lock on hide")
            assert not api.get_status()["is_unlocked"]
            assert api._open_site_search("https://site.test")
            wait(lambda: user.IsWindowVisible(hwnd), "locked site lookup wakes tray")
            assert js("!!el('pending-site').querySelector('bdi').textContent && !el('quick-query')")
            unlock()
            wait(lambda: js("el('quick-results')?.children.length===1 && !!el('site-origin')"), "continue site search")
            js("el('btn-modal-close').click()")
            close_button()
            hidden()
            wait(lambda: not api.get_status()["is_unlocked"], "relock")
            invoke_shortcut()
            wait(lambda: js("document.activeElement.id==='unlock-password'"), "prompt to unlock")
            unlock()
            wait(lambda: js("!!el('quick-query')"), "search after unlock")
            js("el('quick-results').firstChild.click()")
            assert js("!el('quick-query') && el('detail-view').textContent.includes('Sample')")
            menu(1)
            wait(lambda: not api.get_status()["is_unlocked"], "tray menu lock")
            assert api.set_quick_search_shortcut("K", False)["ok"]
            assert not shortcut.thread.is_alive() and controls.tray.Visible
            close_button()
            hidden()
            menu(0)
            wait(lambda: user.IsWindowVisible(hwnd), "restore after disabling shortcut")
            assert api.set_quick_search_shortcut("K", True)["ok"]
            shortcut = api._global_search
            close_button()
            hidden()
            menu(3)
            assert window.events.closed.wait(8)
            assert not shortcut.thread.is_alive() and controls.tray is None
            outcome.set_result(True)
        except BaseException as exc:
            outcome.set_exception(exc)
            if not window.events.closed.is_set():
                api.quit_app()

    webview.start(exercise, private_mode=True)
    api._shutdown()
    assert outcome.result(timeout=10)
