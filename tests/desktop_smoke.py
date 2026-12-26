"""Explicit desktop check: python -m pytest -q tests/desktop_smoke.py (requires a GUI)."""
import base64
import json
import secrets
import time
from concurrent.futures import Future
from datetime import date, timedelta
from pathlib import Path

import webview
import zxingcpp
from PIL import Image

from core.api import VaultApi


def test_desktop_workflow(tmp_path: Path):
    api = VaultApi(tmp_path)
    api._storage.set_auto_check_updates(False)
    master = secrets.token_urlsafe(24) + "aB5!"
    assert api.create_vault(master, "Desktop test", False)["ok"]
    assert api.import_csv_content(
        "title,recovery_email,url,password\nImported,demo@example.org,http://site.test," + secrets.token_urlsafe(),
        default_category="未分类",
    )["ok"]
    for n, url in enumerate(("https://site.test.evil.test", "https://site.test:8443", "https://sub.site.test")):
        assert api.save_entry({"title": f"Extra {n}", "url": url, "recovery_email": "demo@example.org"})["ok"]
    assert api.save_entry({
        "title": "Sample", "username": "demo@example.org", "password": secrets.token_urlsafe(),
        "phone": "+1 (202) 555-0101", "recovery_email": "DEMO@example.org", "url": "https://SITE.test:443/login",
    })["ok"]
    assert api.save_entry({
        "title": "Second", "recovery_email": "demo@example.org", "phone": "+12025550101",
        "url": "https://other@site.test",
    })["ok"]
    api.lock_vault()
    page = Path(__file__).resolve().parents[1] / "ui" / "index.html"
    window = webview.create_window("Desktop test", str(page), js_api=api, hidden=True, width=940, height=600)
    api._bind_window(window)
    outcome = Future()

    def exercise():
        js = window.evaluate_js

        def wait_for(expression):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if js(expression):
                    return
                time.sleep(0.05)
            raise AssertionError(f"UI timed out waiting for {expression}")

        try:
            assert window.events.loaded.wait(20)
            js("window.el = id => document.getElementById(id); void 0")
            wait_for("el('quick-key').textContent.length > 0")
            assert not js("window.onBrowserSearch('https://site.test')")
            js("window.onGlobalSearch()")
            assert not js("!!el('quick-query')")
            js("el('unlock-password').value = " + json.dumps(master) + "; el('unlock-form').requestSubmit()")
            wait_for("!!el('quick-query')")
            assert js("el('quick-results').children.length") == 6
            assert js("document.querySelector('.quick-action').disabled")
            js("el('quick-query').dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown'}))")
            assert not js("document.querySelector('.quick-action').disabled")
            assert js("el('modal-card').clientHeight <= innerHeight")
            js("el('quick-query').dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}))")
            assert js("el('detail-view').textContent.includes('Sample')")
            assert js("el('detail-view').textContent.includes('密码变更时间')")
            js("el('btn-quick-search').click()")
            assert js("el('quick-results').firstChild.textContent.includes('Sample')")
            assert not js("window.onBrowserSearch('https://site.test')")
            js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
            assert js("window.onBrowserSearch('https://site.test')")
            assert js("el('site-origin').textContent.includes('https://site.test')")
            assert js("el('quick-results').children.length===1 && el('quick-results').textContent.includes('Sample')")
            js("el('quick-query').value='Extra'; el('quick-query').dispatchEvent(new Event('input'))")
            assert js("!el('quick-results').children.length && document.querySelector('.quick-action').disabled")
            js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
            assert js("window.onBrowserSearch('https://site.test:8443')")
            assert js("el('quick-results').children.length===1 && el('quick-results').textContent.includes('Extra 1')")
            js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
            assert not js("!!el('quick-query')")
            assert js("window.onBrowserSearch('https://new.test:9443')")
            assert js("!!el('site-empty') && !el('site-entry') && !el('quick-query')")
            js("el('modal-footer').querySelector('.btn-primary').click()")
            assert js("el('field-url').value === 'https://new.test:9443' && !el('field-id').value")
            js("el('btn-cancel-edit').click()")
            assert js("window.onBrowserSearch('https://new.test:9443')")
            js("window.onWindowHidden()")
            assert not js("!!el('site-origin')")
            js("el('btn-detail-edit').click()")
            wait_for("!el('entry-editor').classList.contains('hidden')")
            js("el('btn-add-private').click()")
            js("document.querySelector('.private-name').value = 'Extra'")
            js("document.querySelector('.private-value').value = 'sample-value'")
            js("el('field-private-notes').value = 'sample-note'")
            js("el('btn-quick-search').click(); el('btn-modal-close').click()")
            assert js("el('field-private-notes').value === 'sample-note'")
            js("el('entry-editor').requestSubmit()")
            wait_for("!!document.querySelector('[data-field-key=\"private:Extra\"]')")
            assert js("!el('detail-view').textContent.includes('sample-value')")
            assert js("!el('field-private-notes').value && !el('private-rows').children.length")
            js("document.querySelector('[data-field-key=\"private:Extra\"].reveal-trigger').click()")
            wait_for("el('detail-view').textContent.includes('sample-value')")
            js("document.querySelector('[data-field-key=\"private:Extra\"].reveal-trigger').click()")
            assert js("!el('detail-view').textContent.includes('sample-value')")
            js("el('btn-detail-history').click()")
            wait_for("!!document.querySelector('.preview-snapshot')")
            js("document.querySelector('.preview-snapshot').click()")
            wait_for("!!document.querySelector('.restore-entry')")
            assert js("el('snapshot-changes').textContent.includes('私密字段')")
            assert js("!el('snapshot-changes').textContent.includes('sample-value')")
            js("document.querySelector('.restore-entry').click(); el('modal-footer').lastChild.click()")
            wait_for("!el('restore-confirm') && !document.querySelector('[data-field-key=\"private:Extra\"]')")
            js("el('btn-bindings').click()")
            assert js("el('contact-list').children.length") == 2
            assert js("el('binding-list').children.length") == 6
            assert js("el('binding-list').textContent.includes('登录邮箱 · 辅助邮箱')")
            assert js("el('binding-title').clientHeight >= el('binding-title').scrollHeight")
            assert js("el('modal-card').clientHeight <= innerHeight")
            assert js("el('bindings').scrollWidth <= el('bindings').clientWidth")
            js("el('binding-list').querySelector('input').click()")
            assert js("el('binding-progress').textContent.includes('已处理 1 个')")
            js("el('contact-query').value = '(202) 555-0101'; el('contact-query').dispatchEvent(new Event('input'))")
            assert js("el('contact-list').children.length") == 1
            assert js("el('binding-list').children.length") == 2
            assert not js("el('binding-list').querySelector('input').checked")
            js("el('contact-list').firstChild.click(); el('binding-list').querySelector('button').click()")
            assert js("el('detail-view').textContent.includes('Second')")
            js("el('btn-bindings').click()")
            assert js("el('binding-list').textContent.includes('绑定手机')")
            js("el('contact-list').firstChild.click()")
            assert js("el('binding-list').querySelector('input').checked")
            js("el('btn-lock-vault').click()")
            wait_for("el('app-workspace').classList.contains('hidden')")
            assert not js("!!el('binding-list')")
            js("el('unlock-password').value = " + json.dumps(master) + "; el('unlock-form').requestSubmit()")
            wait_for("!el('app-workspace').classList.contains('hidden')")
            js("el('btn-bindings').click()")
            assert not js("el('binding-list').querySelector('input').checked")
            js("el('btn-modal-close').click(); el('btn-import-export').click()")
            assert js("!!el('btn-ie-do-import')")
            assert js("el('modal-card').getBoundingClientRect().top >= 0")
            assert js("el('modal-footer').getBoundingClientRect().bottom <= innerHeight")
            js("el('btn-modal-close').click(); document.querySelector('[data-filter-type=health]').click()")
            wait_for("el('health-view').textContent.includes('1 个账号的改密时间未知')")
            js("document.querySelector('[data-filter-type=all]').click(); el('btn-detail-edit').click()")
            wait_for("!el('entry-editor').classList.contains('hidden')")
            current_id = js("el('field-id').value")
            external = VaultApi(tmp_path)
            assert external.unlock_vault(master)["ok"]
            entry = external.get_entry_for_edit(current_id)["entry"]
            entry["notes"] = "disk revision"
            assert external.save_entry(entry)["ok"]
            external._storage.stop_watching()
            js("el('field-notes').value='my draft'; el('entry-editor').requestSubmit()")
            wait_for("el('modal-title').textContent.includes('外部文件修改冲突')")
            js("el('modal-footer').lastChild.click()")
            wait_for("!!el('merge-choices')")
            assert js("el('merge-choices').textContent.includes('my draft')")
            assert js("el('merge-choices').textContent.includes('disk revision')")
            js("el('merge-choices').querySelector('[value=remote]').click(); el('modal-footer').lastChild.click()")
            wait_for("el('detail-view').textContent.includes('disk revision')")
            js("el('btn-batch').click(); el('batch-all').click(); el('batch-add').value='checked'")
            js("el('modal-footer').lastChild.click()")
            wait_for("!el('batch-rows') && el('detail-view').textContent.includes('checked')")
            assert all("checked" in e["tags"] for e in api.get_vault_data()["entries"])
            # Supply only the file selection. The WebView bridge reads, previews and commits the file.
            file = tmp_path / "sample.csv"
            file.write_text("title,username,password\nCSV demo,person,"
                            + secrets.token_urlsafe(), encoding="utf-8")
            picker = window.create_file_dialog
            window.create_file_dialog = lambda *args, **kwargs: [str(file)]
            try:
                js("el('btn-import-export').click(); el('btn-ie-do-import').click()")
                wait_for("!!el('csv-preview')")
                assert js("el('csv-rows').textContent.includes('CSV demo')")
                assert len(api.get_vault_data()["entries"]) == 6
                js("el('modal-footer').lastChild.click()")
                wait_for("!el('csv-preview') && el('detail-view').textContent.includes('CSV demo')")
                assert len(api.get_vault_data()["entries"]) == 7
            finally:
                window.create_file_dialog = picker
            assert js("window.onBrowserSearch('https://new.test:9443')")
            assert js("el('site-entry').options.length === 2 && el('site-link').disabled")
            js("el('site-entry').selectedIndex=1; el('site-entry').dispatchEvent(new Event('change'))")
            js("el('site-link').click()")
            wait_for("el('field-title').value === 'CSV demo' && el('field-url').value === 'https://new.test:9443'")
            assert not api.get_entry_for_edit(js("el('field-id').value"))["entry"]["url"]
            js("el('entry-editor').requestSubmit()")
            wait_for("el('entry-editor').classList.contains('hidden')")
            assert js("window.onBrowserSearch('https://new.test:9443')")
            assert js("el('quick-results').children.length === 1 && el('quick-results').textContent.includes('CSV demo')")
            js("el('btn-modal-close').click()")
            js("el('btn-detail-edit').click()")
            wait_for("!el('entry-editor').classList.contains('hidden')")
            uri = "otpauth://totp/Temporary?secret=" + base64.b32encode(secrets.token_bytes(20)).decode()
            barcode = zxingcpp.create_barcode(uri, zxingcpp.BarcodeFormat.QRCode)
            image_path = tmp_path / "authentication.png"
            Image.fromarray(zxingcpp.write_barcode_to_image(barcode)).save(image_path)
            window.create_file_dialog = lambda *args, **kwargs: [str(image_path)]
            try:
                js("el('btn-totp-qr').click()")
                wait_for("el('totp-editor-preview').textContent.includes('已识别 TOTP')")
                assert js("el('field-2fa').value") == uri
            finally:
                window.create_file_dialog = picker
            js("el('btn-recovery-codes').click()")
            code = secrets.token_urlsafe(16)
            js("el('recovery-input').value=" + json.dumps(code + "\n" + code))
            js("el('modal-footer').lastChild.click(); el('entry-editor').requestSubmit()")
            wait_for("el('recovery-count')?.textContent.includes('1 / 1')")
            assert code not in js("el('detail-view').textContent")
            js("document.querySelector('.reveal-trigger[data-field-key^=recovery]').click()")
            wait_for("el('detail-view').textContent.includes(" + json.dumps(code) + ")")
            js("document.querySelector('.mark-recovery').click()")
            wait_for("el('recovery-count')?.textContent.includes('0 / 1')")
            assert code not in js("el('detail-view').textContent")
            assert not js("!!document.querySelector('.secret-copy-trigger[data-field-key^=recovery]')")
            js("document.querySelector('.mark-recovery').click()")
            wait_for("el('recovery-count')?.textContent.includes('1 / 1')")
            js("el('btn-detail-edit').click()")
            wait_for("!el('entry-editor').classList.contains('hidden')")
            apply_template = "el('private-template').value='api'; el('private-template').dispatchEvent(new Event('change'))"
            js(apply_template)
            credential = secrets.token_urlsafe(24)
            js("document.querySelector('.private-value').value=" + json.dumps(credential))
            js(apply_template)
            assert js("el('private-rows').children.length") == 3
            assert js("document.querySelector('.private-value').value") == credential
            js("el('field-login-via').value='Sample · demo@example.org'")
            today = date.today()
            js("el('field-expires').value=" + json.dumps(today.isoformat()))
            js("el('entry-editor').requestSubmit()")
            wait_for("el('count-expiry').textContent==='1' && !!el('view-provider')")
            assert credential not in api._storage.vault_path.read_text(encoding="utf-8")
            assert js("el('detail-view').textContent.includes('今天到期')")
            assert not js("el('detail-view').textContent.includes('API Secret')")
            js("el('view-provider').click()")
            assert js("el('binding-list').textContent.includes('登录来源')")
            assert js("el('binding-list').textContent.includes('第三方登录')")
            assert js("el('binding-list').children.length===2")
            js("el('modal-footer').lastChild.click()")
            for offset in (-1, 30, 31):
                title = "Due " + str(offset)
                js("el('btn-new-entry').click()")
                js("el('field-title').value=" + json.dumps(title))
                js("el('field-expires').value=" + json.dumps((today + timedelta(days=offset)).isoformat()))
                js("el('entry-editor').requestSubmit()")
                wait_for("el('detail-view').textContent.includes(" + json.dumps(title) + ")")
            js("document.querySelector('[data-filter-type=expiry]').click()")
            assert js("el('count-expiry').textContent==='3'")
            assert js("Array.from(document.querySelectorAll('.account-card .expiry-status'), e=>e.textContent)") == [
                "已过期 1 天", "今天到期", "还有 30 天到期",
            ]
            # Delay delivery of a real, committed write. Neither the result nor the lock is simulated.
            js("""
              window.delayFavorite = () => {
                const bridge = window.pywebview.api;
                const toggle = bridge.toggle_favorite;
                window.releaseFavorite = null;
                bridge.toggle_favorite = async (...args) => {
                  const response = await toggle(...args);
                  bridge.toggle_favorite = toggle;
                  await new Promise(resolve => window.releaseFavorite = resolve);
                  return response;
                };
                el('btn-detail-fav').click();
              };
              window.delayFavorite();
            """)
            wait_for("!!window.releaseFavorite")
            assert js("window.onBrowserSearch('https://site.test')")
            js("el('btn-lock-vault').click()")
            wait_for("!el('auth-screen').classList.contains('hidden')")
            js("window.releaseFavorite()")
            assert not api.get_status()["is_unlocked"]
            assert js("el('app-workspace').classList.contains('hidden') && !el('account-list').children.length")
            assert not js("!!el('site-origin') || !!el('quick-results')")
            assert not js("window.onBrowserSearch('https://site.test')")
            js("el('unlock-password').value=" + json.dumps(master) + "; el('unlock-form').requestSubmit()")
            wait_for("!!el('btn-detail-fav')")
            js("window.delayFavorite()")
            wait_for("!!window.releaseFavorite")
            second = VaultApi(tmp_path / "second")
            assert second.create_vault(master, "Second vault", False)["ok"]
            assert second.save_entry({"title": "Only here"})["ok"]
            second._storage.stop_watching()
            window.create_file_dialog = lambda *args, **kwargs: [str(second._storage.vault_path)]
            try:
                js("el('btn-switch-vault').click(); el('modal-footer').lastChild.click()")
                wait_for("el('unlock-vault-name').textContent==='Second vault'")
            finally:
                window.create_file_dialog = picker
            js("el('unlock-password').value=" + json.dumps(master) + "; el('unlock-form').requestSubmit()")
            wait_for("el('detail-view').textContent.includes('Only here')")
            js("window.releaseFavorite()")
            assert js("el('account-list').children.length===1 && el('detail-view').textContent.includes('Only here')")
            api.lock_vault()
            js("window.onBackendAutoLocked('Test lock'); void 0")
            wait_for("!el('auth-screen').classList.contains('hidden')")
            assert js("!el('account-list').children.length && !el('detail-view').textContent")
            outcome.set_result(None)
        except BaseException as exc:
            outcome.set_exception(exc)
        finally:
            window.destroy()

    webview.start(exercise, private_mode=True)
    api._storage.stop_watching()
    outcome.result(timeout=1)
