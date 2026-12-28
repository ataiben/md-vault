"""One opt-in system hotkey. No keyboard hook or background input capture."""
from __future__ import annotations

import ctypes
import sys
import threading
from concurrent.futures import Future
from typing import Any, Callable

from core.desktop import on_mac_main_thread


def register(window: Any, on_background: Callable):
    if sys.platform == "win32":
        return _WindowsShortcut(window, on_background)
    if sys.platform == "darwin":
        return _MacShortcut(window)
    raise OSError("系统快捷键仅支持 Windows 和 macOS")


class _WindowsShortcut:
    def __init__(self, window: Any, on_background: Callable):
        self.window = window
        self.on_background = on_background
        self.previous = None
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.user.GetForegroundWindow.restype = ctypes.c_void_p
        self.user.IsIconic.argtypes = [ctypes.c_void_p]
        self.user.IsWindowVisible.argtypes = [ctypes.c_void_p]
        self.user.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        self.ready = Future()
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self.thread.start()
        self.ready.result()

    def _listen(self):
        from ctypes import wintypes

        # RegisterHotKey and its message queue must belong to the same thread.
        msg = wintypes.MSG()
        self.user.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        if not self.user.RegisterHotKey(None, 1, 0x4000 | 0x0002 | 0x0001, ord("K")):
            self.ready.set_exception(ctypes.WinError(ctypes.get_last_error()))
            return
        self.ready.set_result(None)
        try:
            while self.user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0312 and msg.wParam == 1:  # WM_HOTKEY
                    self._activate()
        finally:
            self.user.UnregisterHotKey(None, 1)

    def _activate(self):
        hwnd = self.window.native.Handle.ToInt64()
        foreground = self.user.GetForegroundWindow()
        minimized = bool(self.user.IsIconic(hwnd))
        hidden = not self.user.IsWindowVisible(hwnd)
        if foreground != hwnd or hidden:
            self.previous = (foreground, minimized, hidden)
        if minimized:
            self.window.restore()
        self.window.show()
        self.user.SetForegroundWindow(hwnd)
        self.window.evaluate_js("window.onGlobalSearch(); void 0")

    def finish(self, return_focus: bool):
        previous, self.previous = self.previous, None
        if previous and return_focus:
            hwnd, minimized, hidden = previous
            if hidden:
                self.window.hide()
                threading.Thread(target=self.on_background, daemon=True).start()
            elif minimized:
                self.window.minimize()
            if hwnd:
                self.user.SetForegroundWindow(hwnd)

    def close(self):
        if self.thread.is_alive():
            if not self.user.PostThreadMessageW(self.thread.native_id, 0x0012, 0, 0):  # WM_QUIT
                raise ctypes.WinError(ctypes.get_last_error())
            self.thread.join()


class _MacShortcut:
    """Register Command-Option-K with the application event loop on macOS."""

    class _Pair(ctypes.Structure):
        _fields_ = [("kind", ctypes.c_uint32), ("value", ctypes.c_uint32)]

    def __init__(self, window: Any):
        self.window = window
        self.previous = None
        self.carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
        self.hotkey = ctypes.c_void_p()
        self.handler = ctypes.c_void_p()
        pointer = ctypes.c_void_p
        callback_type = ctypes.CFUNCTYPE(ctypes.c_int32, pointer, pointer, pointer)
        self.callback = callback_type(self._pressed)
        self.carbon.GetApplicationEventTarget.restype = pointer
        self.carbon.InstallEventHandler.argtypes = [
            pointer, callback_type, ctypes.c_uint32, ctypes.POINTER(self._Pair), pointer, pointer,
        ]
        self.carbon.RegisterEventHotKey.argtypes = [
            ctypes.c_uint32, ctypes.c_uint32, self._Pair, pointer, ctypes.c_uint32, pointer,
        ]
        on_mac_main_thread(self._register)

    def _register(self):
        target = self.carbon.GetApplicationEventTarget()
        event = self._Pair(int.from_bytes(b"keyb", "big"), 5)  # kEventHotKeyPressed
        status = self.carbon.RegisterEventHotKey(
            40, (1 << 8) | (1 << 11), self._Pair(int.from_bytes(b"MDVT", "big"), 1),
            target, 0, ctypes.byref(self.hotkey),
        )
        if status:
            raise OSError(f"RegisterEventHotKey 返回 {status}")
        status = self.carbon.InstallEventHandler(
            target, self.callback, 1, ctypes.byref(event), None, ctypes.byref(self.handler),
        )
        if status:
            self.carbon.UnregisterEventHotKey(self.hotkey)
            raise OSError(f"InstallEventHandler 返回 {status}")

    def _pressed(self, _next, _event, _data):
        from AppKit import NSWorkspace

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app and not self.window.native.isKeyWindow():
            self.previous = (app, self.window.native.isMiniaturized())
        if self.window.native.isMiniaturized():
            self.window.native.deminiaturize_(None)
        self.window.show()
        # evaluate_js waits for WebKit, so it must not block the Cocoa event loop.
        threading.Thread(
            target=self.window.evaluate_js, args=("window.onGlobalSearch(); void 0",), daemon=True
        ).start()
        return 0

    def finish(self, return_focus: bool):
        previous, self.previous = self.previous, None
        if previous and return_focus:
            from AppKit import NSApplicationActivateIgnoringOtherApps

            app, minimized = previous
            if minimized:
                self.window.minimize()
            on_mac_main_thread(lambda: app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps))

    def close(self):
        def unregister():
            status = self.carbon.UnregisterEventHotKey(self.hotkey)
            if status:
                raise OSError(f"UnregisterEventHotKey 返回 {status}")
            self.carbon.RemoveEventHandler(self.handler)

        on_mac_main_thread(unregister)
