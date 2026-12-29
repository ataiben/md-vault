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


def _exercise_visible_account(js, wait_for, clipboard, sample_secret):
    js("document.querySelector('.reveal-trigger[data-field-key=password]').click()")
    wait_for("document.querySelector('.reveal-trigger[data-field-key=password]').getAttribute('aria-pressed')==='true'")
    assert sample_secret in js("el('detail-view').textContent")
    js("el('sidebar-tag-cloud').querySelector('.tag-pill').click()")
    assert js("document.querySelector('.detail-title').textContent==='Imported'")
    assert sample_secret not in js("el('detail-view').textContent")
    assert js("document.querySelector('.reveal-trigger[data-field-key=password]').getAttribute('aria-pressed')==='false'")
    js("el('search-input').value='missing';el('search-input').dispatchEvent(new Event('input'))")
    assert js("!!el('reset-list') && !el('detail-view').children.length")
    js("el('reset-list').click(); el('search-input').value='demo Sample';el('search-input').dispatchEvent(new Event('input'))")
    assert js("el('account-list').children.length===1 && document.querySelector('.detail-title').textContent==='Sample'")
    assert js("el('btn-detail-duplicate').textContent.includes('创建副本')")
    js("el('btn-copy-username').click()")
    wait_for("el('btn-copy-username').classList.contains('did-copy')")
    assert clipboard == {"value": "demo@example.org", "sensitive": True}
    js("document.querySelector('.secret-copy-trigger[data-field-key=password]').click()")
    wait_for("document.querySelector('.secret-copy-trigger[data-field-key=password]').classList.contains('did-copy')")
    assert js("document.querySelectorAll('.did-copy').length===1 && el('toast-container').children.length===1")
    assert clipboard["sensitive"] and clipboard["value"] == sample_secret
    js("el('search-input').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))")
    assert js("!el('search-input').value && document.activeElement===el('search-input')")
    js("window.onGlobalSearch(); document.querySelector('.quick-action[data-key=U]').click()")
    wait_for("!el('quick-query')")
    assert clipboard == {"value": "demo@example.org", "sensitive": True}


def _exercise_generator(js, wait_for, api):
    js("el('btn-detail-edit').click()")
    wait_for("!!el('field-password').value")
    entry_id = js("el('field-id').value")
    original = api.get_entry_for_edit(entry_id)["entry"]["password"]
    js("el('btn-inline-gen-pwd').click()")
    wait_for("el('modal-pw-output').textContent.length===18")
    js("el('btn-modal-close').click()")
    assert js("el('field-password').value") == original
    js("el('btn-inline-gen-pwd').click(); ['upper','lower','digits','symbols'].forEach(s=>el('m-pw-'+s).click())")
    assert js("!el('modal-pw-output').textContent && el('modal-footer').lastChild.disabled")
    js("el('m-pw-digits').click(); el('modal-pw-len').value=26; el('modal-pw-len').dispatchEvent(new Event('input'))")
    wait_for("el('modal-pw-output').textContent.length===26")
    generated = js("el('modal-pw-output').textContent")
    assert generated.isdigit()
    js("el('modal-footer').lastChild.click()")
    wait_for("!el('modal-pw-output') && el('field-password').readOnly")
    assert js("el('field-password').value") == generated
    assert api.reveal_entry_secret(entry_id, "pending_password")["value"] == generated
    assert js("el('field-password').type==='password' && !el('modal-pw-output')")
    assert api.get_entry_for_edit(entry_id)["entry"]["password"] == original
    js("el('btn-cancel-edit').click(); el('modal-footer').querySelector('.btn-danger-ghost').click()")
    assert js("el('entry-editor').classList.contains('hidden')")


def _exercise_editor_navigation(js, wait_for, api):
    js("document.querySelector('[data-filter-type=all]').click(); el('btn-new-entry').click()")
    js("el('field-title').value='Unique draft'; el('field-title').dispatchEvent(new Event('input',{bubbles:true}))")
    for action in [
        "el('account-list').firstChild.click()",
        "document.querySelector('[data-filter-type=favorite]').click()",
        "el('btn-new-entry').click()",
        "el('btn-cancel-edit').click()",
    ]:
        js(action)
        assert js("!!el('unsaved-editor')")
        js("el('modal-footer').firstChild.click()")
        assert js("el('field-title').value==='Unique draft' && !el('entry-editor').classList.contains('hidden')")

    js("el('btn-new-entry').click(); el('modal-footer').lastChild.click()")
    wait_for("!el('field-title').value && !el('entry-editor').classList.contains('hidden')")
    assert sum(e["title"] == "Unique draft" for e in api.get_vault_data()["entries"]) == 1
    # Two submissions before the first API call returns must represent one new entry.
    js("el('field-title').value='Double submit'; el('entry-editor').requestSubmit(); el('entry-editor').requestSubmit()")
    wait_for("el('detail-view').textContent.includes('Double submit')")
    assert sum(e["title"] == "Double submit" for e in api.get_vault_data()["entries"]) == 1
    js("el('search-input').value='Double submit'; el('search-input').dispatchEvent(new Event('input'))")
    js("el('btn-detail-edit').click()")
    wait_for("el('field-title').value==='Double submit' && !el('entry-editor').classList.contains('hidden')")
    js("el('field-title').value='Edited title'; el('field-expires').type='text'; el('field-expires').value='invalid'")
    js("el('entry-editor').requestSubmit()")
    wait_for("document.activeElement===el('field-expires') && !el('btn-save-entry').disabled")
    assert js("el('field-title').value==='Edited title'")
    js("el('field-expires').value=''; el('entry-editor').requestSubmit()")
    wait_for("el('detail-view').textContent.includes('Edited title')")
    assert js("!el('search-input').value && el('account-list').querySelector('.active').textContent.includes('Edited title')")
    js("el('btn-new-entry').click(); el('field-title').value='Discard me'")
    js("el('field-title').dispatchEvent(new Event('input',{bubbles:true})); el('btn-cancel-edit').click()")
    js("el('modal-footer').querySelector('.btn-danger-ghost').click()")
    assert js("el('entry-editor').classList.contains('hidden')")
    assert all(e["title"] != "Discard me" for e in api.get_vault_data()["entries"])


def _exercise_delayed_results(js, wait_for):
    # Hold delivery only after pywebview returns real data or commits a change.
    js("""
      window.deferResponse = name => {
        const bridge = window.pywebview.api;
        const original = bridge[name];
        window.releaseResult = null;
        bridge[name] = async (...args) => {
          const result = await original(...args);
          bridge[name] = original;
          await new Promise(resolve => window.releaseResult = resolve);
          return result;
        };
      };
      window.delayFavorite = () => {
        window.deferResponse('toggle_favorite');
        el('btn-detail-fav').click();
      };
      window.deferResponse('get_entry_for_edit');
      el('btn-detail-edit').click();
    """)
    wait_for("!!window.releaseResult")
    js("document.querySelector('[data-filter-type=health]').click(); window.releaseResult()")
    assert js("!el('health-view').classList.contains('hidden') && el('entry-editor').classList.contains('hidden')")
    js("document.querySelector('[data-filter-type=all]').click(); window.deferResponse('batch_update_entries')")
    js("el('btn-batch').click(); el('batch-all').click(); el('batch-add').value='late'; el('modal-footer').lastChild.click()")
    wait_for("!!window.releaseResult")
    js("el('btn-modal-close').click(); el('btn-new-entry').click(); el('field-title').value='Batch draft'")
    js("el('field-title').dispatchEvent(new Event('input',{bubbles:true})); el('btn-quick-search').click()")
    js("el('quick-results').children[1].click(); window.releaseResult()")
    wait_for("el('sidebar-tag-cloud').textContent.includes('late')")
    assert js("el('quick-results').children[1].matches('.active') && el('field-title').value==='Batch draft'")
    js("el('quick-query').value='late'; el('quick-query').dispatchEvent(new Event('input'))")
    assert js("el('quick-results').children.length===el('account-list').children.length")
    js("el('btn-modal-close').click(); el('btn-cancel-edit').click(); el('modal-footer').querySelector('.btn-danger-ghost').click()")

    js("window.delayFavorite()")
    wait_for("!!window.releaseResult")
    previous = js("el('count-fav').textContent")
    js("el('btn-new-entry').click(); el('field-title').value='Keep draft'")
    js("el('field-title').dispatchEvent(new Event('input',{bubbles:true})); window.releaseResult()")
    wait_for("el('count-fav').textContent!==" + json.dumps(previous))
    assert js("!el('entry-editor').classList.contains('hidden') && el('field-title').value==='Keep draft'")
    js("el('btn-cancel-edit').click(); el('modal-footer').querySelector('.btn-danger-ghost').click()")


def test_desktop_workflow(tmp_path: Path):
    api = VaultApi(tmp_path)
    api._storage.set_auto_check_updates(False)
    # Exercise the real bridge, decryption and copy timer. Only isolate the final clipboard I/O
    # from the interactive desktop. OS privacy flags have their own opt-in Windows test.
    clipboard = {}

    def write_text(value, sensitive=False):
        clipboard.update(value=value, sensitive=sensitive)

    api._set_clipboard_text = write_text
    api._get_clipboard_text = lambda: clipboard["value"]
    master = secrets.token_urlsafe(24) + "aB5!"
    assert api.create_vault(master, "Desktop test", False)["ok"]
    assert api.import_csv_content(
        "title,tags,recovery_email,url,password\nImported,focus,demo@example.org,http://site.test," + secrets.token_urlsafe(),
        default_category="未分类",
    )["ok"]
    for n, url in enumerate(("https://site.test.evil.test", "https://site.test:8443", "https://sub.site.test")):
        assert api.save_entry({"title": f"Extra {n}", "url": url, "recovery_email": "demo@example.org"})["ok"]
    sample_secret = secrets.token_urlsafe()
    assert api.save_entry({
        "title": "Sample", "username": "demo@example.org", "password": sample_secret,
        "phone": "+1 (202) 555-0101", "recovery_email": "DEMO@example.org", "url": "https://SITE.test:443/login",
    })["ok"]
    assert api.save_entry({
        "title": "Second", "recovery_email": "demo@example.org", "phone": "+12025550101",
        "url": "https://other@site.test",
    })["ok"]
    api.lock_vault()
    page = Path(__file__).resolve().parents[1] / "ui" / "index.html"
    window = webview.create_window("Desktop test", page.as_uri(), js_api=api, hidden=True, width=940, height=600)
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
            assert js("window.onBrowserSearch('https://site.test')")
            assert js("!el('quick-query') && el('pending-site').textContent.includes('site.test')")
            js("el('cancel-site').click()")
            assert js("el('pending-site').classList.contains('hidden') && !el('pending-site').querySelector('bdi').textContent")
            js("document.querySelector('[data-target=unlock-password]').click()")
            assert js("el('unlock-password').type==='text'")
            js("el('unlock-password').value='incorrect'; el('unlock-form').requestSubmit()")
            wait_for("!el('unlock-error').classList.contains('hidden')")
            assert js("el('unlock-password').type==='password' && document.activeElement===el('unlock-password')")
            assert js("el('unlock-password').selectionStart===0 && el('unlock-password').selectionEnd===9")
            js("window.onGlobalSearch()")
            assert not js("!!el('quick-query')")
            js("document.querySelector('[data-target=unlock-password]').click()")
            js("el('unlock-password').value = " + json.dumps(master) + "; el('unlock-form').requestSubmit()")
            wait_for("!!el('quick-query')")
            assert js("el('quick-results').children.length") == 6
            assert js("document.querySelector('.quick-action[data-key=Enter]').disabled")
            js("el('quick-query').dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowDown'}))")
            assert not js("document.querySelector('.quick-action[data-key=Enter]').disabled")
            assert js("el('modal-card').clientHeight <= innerHeight")
            js("el('quick-query').dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}))")
            assert js("el('detail-view').textContent.includes('Sample')")
            assert js("el('detail-view').textContent.includes('密码变更时间')")
            _exercise_visible_account(js, wait_for, clipboard, sample_secret)
            _exercise_generator(js, wait_for, api)
            js("el('btn-quick-search').focus(); el('btn-quick-search').click(); el('search-input').focus()")
            assert js("document.activeElement===el('quick-query') && el('modal-card').getAttribute('aria-modal')==='true'")
            assert js("el('quick-results').firstChild.textContent.includes('Sample')")
            assert not js("window.onBrowserSearch('https://site.test')")
            js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
            assert js("document.activeElement===el('btn-quick-search')")
            assert js("window.onBrowserSearch('https://site.test')")
            assert js("el('site-origin').textContent.includes('https://site.test')")
            assert js("el('quick-results').children.length===1 && el('quick-results').textContent.includes('Sample')")
            js("el('quick-query').value='Sample'; el('quick-query').dispatchEvent(new Event('input'))")
            js("el('quick-results').firstChild.click(); document.querySelector('.quick-action[data-key=U]').click()")
            wait_for("el('quick-status')?.textContent.includes('账号已复制')")
            assert clipboard == {"value": "demo@example.org", "sensitive": True}
            assert js("window.onBrowserSearch('https://site.test')")
            assert js("el('quick-query').value==='Sample' && document.activeElement===el('quick-query')")
            js("document.querySelector('.quick-action[data-key=Enter]').click()")
            wait_for("el('quick-status')?.textContent.includes('密码已复制')")
            assert clipboard["sensitive"] and clipboard["value"] == sample_secret
            assert sample_secret not in js("el('modal-card').textContent")
            assert js("el('quick-results').firstChild.matches('.active[aria-selected=true]')")
            assert js("document.querySelector('.quick-action[data-key=T]').disabled")
            js("document.querySelector('.quick-action[data-key=O]').focus()")
            js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'Tab',bubbles:true}))")
            assert js("document.activeElement===el('btn-modal-close')")
            js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'Tab',shiftKey:true,bubbles:true}))")
            assert js("document.activeElement.matches('.quick-action[data-key=O]')")
            js("el('quick-query').value='Extra'; el('quick-query').dispatchEvent(new Event('input'))")
            assert js("!el('quick-results').children.length && document.querySelector('.quick-action[data-key=Enter]').disabled")
            js("el('quick-clear').click()")
            assert js("!el('quick-query').value && el('quick-results').children.length===1")
            assert js("window.onBrowserSearch('https://site.test:8443')")
            assert js("!el('quick-results').textContent.includes('Sample') && !el('quick-status').className")
            assert js("el('quick-results').children.length===1 && el('quick-results').textContent.includes('Extra 1')")
            js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
            assert not js("!!el('quick-query')")
            assert js("window.onBrowserSearch('https://new.test:9443')")
            assert js("!!el('site-empty') && !!el('site-entry') && !el('quick-query')")
            js("el('site-account-filter').value='Sample'; el('site-account-filter').dispatchEvent(new Event('input'))")
            assert js("el('site-entry').options.length===2 && el('site-entry').options[1].textContent.includes('Sample')")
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
            js("document.dispatchEvent(new KeyboardEvent('keydown', {key:'l', ctrlKey:true}))")
            wait_for("!el('auth-screen').classList.contains('hidden')")
            assert not js("!!el('binding-list')")
            assert js("!el('auth-screen').inert && el('unlock-password').type==='password' && !el('unlock-password').value")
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
            js("el('site-account-filter').value='CSV demo'; el('site-account-filter').dispatchEvent(new Event('input'))")
            assert js("el('site-entry').options.length === 2 && el('site-link').disabled")
            js("el('site-entry').selectedIndex=1; el('site-entry').dispatchEvent(new Event('change'))")
            js("el('site-link').click()")
            wait_for("el('field-title').value === 'CSV demo' && el('field-url').value === 'https://new.test:9443'")
            assert not api.get_entry_for_edit(js("el('field-id').value"))["entry"]["url"]
            js("el('entry-editor').requestSubmit()")
            wait_for("el('entry-editor').classList.contains('hidden')")
            assert js("window.onBrowserSearch('https://new.test:9443')")
            assert js("el('quick-results').children.length === 1 && el('quick-results').textContent.includes('CSV demo')")
            js("el('quick-detail').click()")
            assert js("!el('quick-query') && el('detail-view').textContent.includes('CSV demo')")
            js("el('btn-detail-edit').click()")
            wait_for("!el('entry-editor').classList.contains('hidden')")
            uri = "otpauth://totp/Temporary?period=10&secret=" + base64.b32encode(secrets.token_bytes(20)).decode()
            barcode = zxingcpp.create_barcode(uri, zxingcpp.BarcodeFormat.QRCode)
            image_path = tmp_path / "authentication.png"
            Image.fromarray(zxingcpp.write_barcode_to_image(barcode)).save(image_path)
            window.create_file_dialog = lambda *args, **kwargs: [str(image_path)]
            try:
                js("el('btn-totp-qr').click()")
                wait_for("el('totp-editor-preview').textContent.includes('已识别 TOTP')")
                assert js("el('field-2fa').value") == uri
                countdown = js("el('totp-preview-clock').textContent")
                wait_for("el('totp-preview-clock')?.textContent && el('totp-preview-clock').textContent!==" + json.dumps(countdown))
            finally:
                window.create_file_dialog = picker
            js("el('btn-recovery-codes').click()")
            code = secrets.token_urlsafe(16)
            js("el('recovery-input').value=" + json.dumps(code + "\n" + code))
            js("el('modal-footer').lastChild.click(); el('entry-editor').requestSubmit()")
            wait_for("el('recovery-count')?.textContent.includes('1 / 1')")
            assert code not in js("el('detail-view').textContent")
            assert js("window.onBrowserSearch('https://new.test:9443')")
            deadline = time.monotonic() + 13
            while api.preview_totp_secret(uri)["remaining"] != 4:
                assert time.monotonic() < deadline
                time.sleep(0.06)
            old_clipboard = dict(clipboard)
            js("document.querySelector('.quick-action[data-key=T]').click()")
            wait_for("el('code-dialog').open")
            assert clipboard == old_clipboard
            js("el('code-cancel').click()")
            wait_for("!document.querySelector('.quick-action[data-key=T]').disabled")
            assert clipboard == old_clipboard
            js("document.querySelector('.quick-action[data-key=T]').click()")
            wait_for("el('code-dialog').open")
            wait_for("el('quick-status')?.textContent.includes('动态码已复制')")
            assert clipboard["sensitive"] and clipboard["value"] == api.preview_totp_secret(uri)["code"]
            assert uri not in js("el('modal-body').textContent")
            js("el('btn-modal-close').click()")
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
            _exercise_editor_navigation(js, wait_for, api)
            _exercise_delayed_results(js, wait_for)
            js("window.delayFavorite()")
            wait_for("!!window.releaseResult")
            assert js("window.onBrowserSearch('https://site.test')")
            js("el('btn-lock-vault').click()")
            wait_for("!el('auth-screen').classList.contains('hidden')")
            js("window.releaseResult()")
            assert not api.get_status()["is_unlocked"]
            assert js("el('app-workspace').classList.contains('hidden') && !el('account-list').children.length")
            assert not js("!!el('site-origin') || !!el('quick-results')")
            assert js("window.onBrowserSearch('https://site.test')")
            assert js("!el('quick-results') && !el('account-list').children.length")
            js("el('unlock-password').value=" + json.dumps(master) + "; el('unlock-form').requestSubmit()")
            wait_for("!!el('btn-detail-fav') && !!el('site-origin')")
            js("el('btn-modal-close').click()")
            js("window.delayFavorite()")
            wait_for("!!window.releaseResult")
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
            js("window.releaseResult()")
            assert js("el('account-list').children.length===1 && el('detail-view').textContent.includes('Only here')")
            api.lock_vault()
            js("window.onBackendAutoLocked('Test lock'); void 0")
            wait_for("!el('auth-screen').classList.contains('hidden')")
            assert js("!el('account-list').children.length && !el('detail-view').textContent")
            outcome.set_result(None)
        except BaseException as exc:
            outcome.set_exception(exc)
        finally:
            api.quit_app()

    webview.start(exercise, private_mode=True)
    if api._clipboard_timer:
        api._clipboard_timer.cancel()
    api._storage.stop_watching()
    outcome.result(timeout=1)
