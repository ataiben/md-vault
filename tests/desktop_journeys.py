"""Explicit WebView desktop journeys with an isolated vault, never the personal clipboard."""
from __future__ import annotations

import json
import secrets
import sys
import time
from concurrent.futures import Future
from pathlib import Path

import webview

from core.api import VaultApi


def _login(js, wait, api, clipboard, login):
    js("el('btn-quick-key').click(); el('continuous-login').click(); el('modal-footer').lastChild.click()")
    wait("!el('continuous-login')")
    assert api.get_status()["continuous_login"]
    js("window.onGlobalSearch(); el('quick-query').value='Sample'; el('quick-query').dispatchEvent(new Event('input'))")
    js("document.querySelector('.quick-action[data-key=U]').click()")
    wait("!el('quick-query')")
    assert clipboard[-1] == "demo@example.org"
    js("window.onGlobalSearch()")
    assert js("el('quick-query').value==='Sample' && el('quick-status').textContent.includes('下一步复制密码')")
    js("document.querySelector('.quick-action[data-key=Enter]').click()")
    wait("!el('quick-query')")
    assert clipboard[-1] == login
    js("window.onGlobalSearch()")
    assert js("!el('quick-query').value")
    js("el('btn-modal-close').click()")
    assert js("window.onBrowserSearch('https://login.example.org')")
    js("el('site-entry').selectedIndex=1; el('site-entry').dispatchEvent(new Event('change')); el('site-link').click()")
    wait("el('origin-list').children.length===1")
    assert js("el('field-url').value==='https://example.org/signin' && !!el('origin-upgrade').textContent")
    js("el('entry-editor').requestSubmit()")
    wait("el('quick-results')?.children.length===1")
    assert js("el('site-origin').textContent.includes('login.example.org')")
    assert api.get_vault_data()["entries"][0]["origins"] == ["https://login.example.org"]
    window = api._window
    if sys.platform == "win32":
        original = window.native.Bounds
    js("el('quick-pin').click()")
    wait("!el('quick-pin').disabled && innerWidth<560")
    if sys.platform == "win32":
        assert window.native.TopMost and window.native.Width < original.Width
    assert js("document.body.classList.contains('login-mini')")
    assert js("el('modal-card').scrollWidth<=innerWidth && el('modal-footer').getBoundingClientRect().bottom<=innerHeight+1")
    js("document.querySelector('.quick-action[data-key=U]').click()")
    wait("el('quick-status').textContent.includes('账号已复制')")
    js("el('quick-pin').click()")
    wait("!el('quick-pin').disabled && el('quick-pin').getAttribute('aria-pressed')==='false'")
    if sys.platform == "win32":
        assert not window.native.TopMost and window.native.Bounds.Equals(original)
        # WebView2 applies the second size change on the next visible frame.
        window.move(-16000, -16000)
        window.show()
    wait("!el('quick-pin').disabled && innerWidth>800")
    assert js("el('quick-results').children.length===1")
    js("el('btn-modal-close').click()")


def _password_change(js, wait, api, clipboard, login, unlock):
    eid = api.get_vault_data()["entries"][0]["id"]
    js("el('btn-rotate').click()")
    wait("el('modal-pw-output').textContent.length===20")
    proposed = js("el('modal-pw-output').textContent")
    js("el('modal-footer').lastChild.click()")
    wait("!!el('rotation-actions') && el('toast-container').textContent.includes('暂存并复制')")
    assert clipboard[-1] == proposed
    assert api.reveal_entry_secret(eid, "password")["value"] == login
    js("el('btn-lock-vault').click()")
    wait("!el('auth-screen').classList.contains('hidden')")
    assert not js("!!el('rotation-actions') || !!el('modal-pw-output')")
    unlock()
    assert js("!el('nav-pending').classList.contains('hidden') && el('count-pending').textContent==='1'")
    js("el('nav-pending').click(); el('btn-rotate').click()")
    assert js("!!el('rotation-actions')")
    assert proposed not in js("document.body.innerText")
    js("el('modal-footer').lastChild.click()")
    wait("!el('rotation-actions') && el('count-pending').textContent==='0'")
    assert api.reveal_entry_secret(eid, "password")["value"] == proposed
    js("el('btn-rotate').click()")
    wait("el('modal-pw-output').textContent.length===20")
    js("el('modal-footer').lastChild.click()")
    wait("!!el('rotation-actions')")
    js("el('modal-footer').querySelector('.btn-danger-ghost').click()")
    assert js("el('modal-title').textContent.includes('放弃')")
    js("el('modal-footer').lastChild.click()")
    wait("el('count-pending').textContent==='0' && !el('modal-body').textContent")
    assert api.reveal_entry_secret(eid, "password")["value"] == proposed
    js("document.querySelector('[data-filter-type=health]').click()")
    wait("!!document.querySelector('[data-topic=\"2fa\"]')")
    js("document.querySelector('[data-topic=\"2fa\"]').click()")
    wait("document.activeElement===el('field-2fa')")
    js("el('field-2fa').value='Temporary recovery note'; el('entry-editor').requestSubmit()")
    wait("!el('health-view').classList.contains('hidden') && el('entry-editor').classList.contains('hidden')")
    assert api.get_entry_for_edit(eid)["entry"]["two_fa_recovery"] == "Temporary recovery note"
    js("document.querySelector('[data-filter-type=all]').click()")


def _organize(js, wait, api):
    js("el('btn-new-entry').click(); el('field-title').value='支付宝'; el('field-aliases').value='钱包, 常用付款'")
    js("el('field-username').value='demo@example.org';el('field-url').value='https://example.org/other'")
    js("el('entry-editor').requestSubmit()")
    wait("el('count-all').textContent==='2' && el('duplicate-count').textContent==='1'")
    for word in ("zfb", "zhifubao", "钱包", "cyfk"):
        js("el('search-input').value="+json.dumps(word)+";el('search-input').dispatchEvent(new Event('input'))")
        assert js("el('account-list').children.length===1 && el('account-list').textContent.includes('支付宝')")
    js("el('btn-clear-search').click();el('btn-organize').click()")
    assert js("el('organize-rows').textContent.includes('支付宝')")
    js("el('organize-rows').querySelector('button').click()")
    wait("!!el('merge-options')")
    assert js("el('merge-options').textContent.includes('隐藏内容')")
    js("el('modal-footer').lastChild.click()")
    wait("el('count-all').textContent==='1' && el('inactive-count').textContent==='1'")
    assert js("el('account-list').textContent.includes('支付宝')")
    js("document.querySelector('.toast-action').click()")
    wait("el('count-all').textContent==='2' && el('inactive-count').textContent==='0'")
    js("el('btn-detail-archive').click(); el('modal-footer').lastChild.click()")
    wait("el('inactive-count').textContent==='1'")
    js("el('btn-inactive').click()")
    assert js("el('organize-rows').textContent.includes('支付宝')")
    js("el('organize-rows').querySelector('button').click()")
    wait("el('inactive-count').textContent==='0'")
    js("el('btn-detail-delete').click(); el('modal-footer').lastChild.click()")
    wait("el('inactive-count').textContent==='1'")
    js("el('btn-inactive').click()")
    assert js("el('organize-rows').textContent.includes('永久删除')")
    js("el('organize-rows').querySelector('.btn-danger-ghost').click()")
    js("el('modal-footer').lastChild.click()")
    wait("el('inactive-count').textContent==='0'")
    assert len(api.get_vault_data()["entries"]) == 1


def _transfer(js, wait, api, master, unlock, tmp_path):
    source = api._storage.vault_path
    backup = tmp_path / "independent.md"
    restored = tmp_path / "recovered.md"
    files = iter([str(backup), [str(backup)], str(restored)])
    api._window.create_file_dialog = lambda *args, **kwargs: next(files)
    before = source.read_bytes()
    js("el('btn-transfer').click()")
    wait("!!el('backup-overview')")
    js("el('modal-footer').lastChild.click()")
    wait("el('backup-overview')?.textContent.includes('independent.md')")
    assert source.read_bytes() == before and backup.is_file()
    js("el('backup-snapshots').click()")
    wait("!!document.querySelector('.backup-item')")
    assert js("el('modal-title').textContent.includes('历史快照')")
    js("el('btn-modal-close').click()")

    moved = tmp_path / "old-library.md"
    source.rename(moved)
    js("el('btn-lock-vault').click()")
    wait("!el('auth-screen').classList.contains('hidden') && !el('vault-recovery').classList.contains('hidden')")
    assert js("el('create-form').classList.contains('hidden')")
    js("el('btn-auth-recover').click()")
    wait("!!el('backup-check')")
    js("el('backup-key').value=" + json.dumps(secrets.token_urlsafe()) + ";el('backup-check').requestSubmit()")
    wait("!!el('backup-error').textContent")
    assert js("!el('backup-key').value && document.activeElement===el('backup-key')")
    js("el('backup-key').value=" + json.dumps(master) + ";el('backup-check').requestSubmit()")
    wait("el('backup-preview')?.textContent.includes('整份文件的校验值相符')")
    assert not restored.exists() and not api.get_status()["is_unlocked"]
    js("el('modal-footer').lastChild.click()")
    wait("el('auth-vault-path').textContent.includes('recovered.md') && !el('unlock-form').classList.contains('hidden')")
    assert moved.read_bytes() == before and restored.is_file()
    unlock()
    assert api.get_vault_data()["entries"][0]["origins"] == ["https://login.example.org"]
    assert js("el('account-list').textContent.includes('Sample')")


def test_user_journeys(tmp_path):
    api = VaultApi(tmp_path)
    api._storage.set_auto_check_updates(False)
    master = secrets.token_urlsafe(27) + "uH6!"
    login = secrets.token_urlsafe()
    assert api.create_vault(master, "Journey", False)["ok"]
    assert api.save_entry(dict(title="Sample", username="demo@example.org", url="https://example.org/signin",
                               password=login))["ok"]
    api.lock_vault()
    clipboard = []
    api._set_clipboard_text = lambda value, sensitive: clipboard.append(value)
    api._get_clipboard_text = lambda: clipboard[-1]
    page = Path(__file__).resolve().parents[1] / "ui" / "index.html"
    # WebKit needs a window on a real screen to apply floating window bounds.
    window = webview.create_window("Journey", page.as_uri(), js_api=api, hidden=sys.platform != "darwin",
                                   focus=sys.platform == "darwin", width=940, height=600, min_size=(940, 600))
    api._bind_window(window)
    result = Future()

    def exercise():
        js = window.evaluate_js

        def wait(expr):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if js(expr):
                    return
                time.sleep(0.06)
            raise AssertionError(f"UI timed out waiting for {expr}")

        def unlock():
            js("el('unlock-password').value=" + json.dumps(master) + ";el('unlock-form').requestSubmit()")
            wait("!!el('btn-detail-edit')")

        try:
            if sys.platform == "darwin":
                from core.desktop import on_mac_main_thread

                assert window.events.shown.wait(15), "Cocoa window was not shown"
                if not window.events.loaded.wait(15):
                    def webkit_state():
                        view = window.gui.BrowserView.instances[window.uid].webview
                        return (view.isLoading(), view.estimatedProgress(), bool(view.URL()),
                                window.events.before_load.is_set())
                    first = on_mac_main_thread(webkit_state)
                    # Preserve the failed deadline and distinguish a slow first launch from a stalled renderer.
                    start = time.monotonic()
                    late = window.events.loaded.wait(30)
                    elapsed = round(time.monotonic() - start, 1)
                    raise AssertionError(f"WebKit startup timed out (loading, progress, URL, bridge) {first}; "
                                         f"after {elapsed}s loaded={late}, {on_mac_main_thread(webkit_state)}")
            else:
                assert window.events.loaded.wait(15)
            js("window.el=id=>document.getElementById(id);void 0")
            wait("el('quick-key').textContent.length>0")
            if sys.platform == "darwin":
                assert api._window_controls is not None
                on_mac_main_thread(lambda: api._window_controls.button.performClick_(None))
                wait("el('close-dialog').open")
                js("el('close-cancel').click()")
                assert not js("el('close-dialog').open")
            unlock()
            _login(js, wait, api, clipboard, login)
            _password_change(js, wait, api, clipboard, login, unlock)
            _organize(js, wait, api)
            _transfer(js, wait, api, master, unlock, tmp_path)
            result.set_result(True)
        except BaseException as exc:
            result.set_exception(exc)
        finally:
            api.quit_app()

    webview.start(exercise, private_mode=True)
    api._shutdown()
    assert result.result(timeout=2)
