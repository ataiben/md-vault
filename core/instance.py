"""Keep a single desktop window per local data directory. No vault data in the signal."""
from __future__ import annotations

import errno
import os
import sys
import threading
from pathlib import Path
from typing import Callable
from uuid import NAMESPACE_URL, uuid5

from watchfiles import watch


class DesktopInstance:
    def __init__(self, runtime: Path, data_root: Path):
        name = uuid5(NAMESPACE_URL, os.path.normcase(str(data_root.resolve()))).hex
        self.directory = runtime / name
        self.signal = self.directory / "show"
        self.handle = None
        self.stop = threading.Event()
        self.thread = None

    def acquire(self) -> bool:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle = (self.directory / "instance.lock").open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            self.signal.touch()
            return False
        self.handle = handle
        return True

    def listen(self, activate: Callable[[], None]) -> None:
        def receive():
            # A second launch can have signalled us before the WebView was ready.
            for _ in watch(self.directory, recursive=False, stop_event=self.stop,
                           debounce=100, rust_timeout=1000, yield_on_timeout=True):
                try:
                    self.signal.unlink()
                except FileNotFoundError:
                    continue
                activate()

        self.thread = threading.Thread(target=receive, name="MD-Vault window activation", daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)
        if self.handle:
            self.handle.close()
