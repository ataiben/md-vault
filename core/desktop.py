"""Native title-bar behavior, independent of global keyboard shortcut registration."""
from __future__ import annotations

import sys
import threading
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable


def install(window: Any, on_background: Callable, quit_app: Callable):
    if sys.platform == "win32":
        return _WindowsControls(window, on_background, quit_app)
    if sys.platform == "darwin":
        return _MacControls(window)
    return None


def _request_close(window):
    # The WebView must be free to process the JS callback on its own UI thread.
    threading.Thread(
        target=window.evaluate_js, args=("window.onWindowCloseRequested(); void 0",), daemon=True
    ).start()


class _WindowsControls:
    def __init__(self, window, on_background, quit_app):
        from System import Action

        self.window = window
        self.on_background = on_background
        self.quit_app = quit_app
        self.tray = None
        self.window.native.Invoke(Action(self._attach))

    def _attach(self):
        form = self.window.native
        form.FormClosing += self._on_closing
        form.FormClosed += self._on_closed

    def _on_closing(self, sender, event):
        from System.Windows.Forms import CloseReason

        if event.CloseReason == CloseReason.UserClosing:
            event.Cancel = True
            _request_close(self.window)

    def _create_tray(self):
        from System.Drawing import Icon
        from System.Windows.Forms import ContextMenuStrip, MouseButtons, NotifyIcon, ToolStripSeparator

        self.icon = Icon(str(Path(__file__).resolve().parents[1] / "ui" / "assets" / "icon.ico"))
        self.menu = ContextMenuStrip()
        self.menu.Items.Add("打开 MD-Vault").Click += self._show
        self.menu.Items.Add("锁定密码库").Click += self._lock
        self.menu.Items.Add(ToolStripSeparator())
        self.menu.Items.Add("退出 MD-Vault").Click += self._quit

        def on_click(sender, event):
            if event.Button == MouseButtons.Left:
                self._show(sender, event)

        tray = NotifyIcon()
        tray.Text = "MD-Vault · 单击打开，右键锁定或退出"
        tray.Icon = self.icon
        tray.ContextMenuStrip = self.menu
        tray.MouseClick += on_click
        tray.Visible = True
        self.tray = tray

    def _show(self, sender, event):
        from System.Windows.Forms import FormWindowState

        form = self.window.native
        if form.WindowState == FormWindowState.Minimized:
            form.WindowState = FormWindowState.Normal
        form.Show()
        form.Activate()

    def _lock(self, sender, event):
        threading.Thread(target=self.on_background, args=(True,), daemon=True).start()

    def _quit(self, sender, event):
        threading.Thread(target=self.quit_app, daemon=True).start()

    def background(self):
        from System import Action

        # Do not hide a window that the user cannot restore.
        def hide():
            if self.tray is None:
                self._create_tray()
            self.window.native.Hide()

        try:
            self.window.native.Invoke(Action(hide))
        except Exception as exc:
            raise OSError(f"无法将窗口收至系统托盘：{exc}") from exc
        self.on_background()

    def _on_closed(self, sender, event):
        self._dispose_tray()

    def _dispose_tray(self):
        if self.tray is not None:
            self.tray.Visible = False
            self.tray.Dispose()
            self.menu.Dispose()
            self.icon.Dispose()
            self.tray = None

    def _detach(self):
        form = self.window.native
        form.FormClosing -= self._on_closing
        form.FormClosed -= self._on_closed
        self._dispose_tray()

    def close(self):
        from System import Action

        self.window.native.Invoke(Action(self._detach))


def on_mac_main_thread(fn):
    if threading.current_thread() is threading.main_thread():
        return fn()
    from PyObjCTools import AppHelper

    result = Future()

    def run():
        try:
            result.set_result(fn())
        except Exception as exc:
            result.set_exception(exc)

    AppHelper.callAfter(run)
    return result.result()


class _MacControls:
    def __init__(self, window):
        self.window = window
        on_mac_main_thread(self._attach)

    def _attach(self):
        import objc
        from AppKit import NSWindowCloseButton
        from Foundation import NSObject

        class MDVaultCloseTarget(NSObject):
            @objc.IBAction
            def requestClose_(target, sender):
                _request_close(target.window)

        # Only redirect the red button. Command-Q and system termination still quit.
        self.button = self.window.native.standardWindowButton_(NSWindowCloseButton)
        self.old_target, self.old_action = self.button.target(), self.button.action()
        self.target = MDVaultCloseTarget.alloc().init()
        self.target.window = self.window
        self.button.setAction_(b"requestClose:")
        self.button.setTarget_(self.target)

    def background(self):
        self.window.minimize()

    def close(self):
        def detach():
            self.button.setTarget_(self.old_target)
            self.button.setAction_(self.old_action)

        on_mac_main_thread(detach)
