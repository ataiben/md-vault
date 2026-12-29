"""Local, one-way site lookup. No vault object, credentials or URLs with paths cross this bridge."""
from __future__ import annotations

import json
import os
import re
import struct
import sys
import threading
from ipaddress import IPv6Address
from multiprocessing.connection import Client, Listener
from pathlib import Path
from typing import BinaryIO, Callable, Optional
from urllib.parse import urlsplit


HOST = "io.github.ataiben.mdvault"
EXTENSION = re.compile(r"chrome-extension://([a-p]{32})/")
ORIGIN = re.compile(r"https://(?:[a-z0-9._-]+|\[[0-9a-f:]+\])(?::\d{1,5})?")
MAX_REQUEST = 1024
RESULTS = {"connected", "opened", "unavailable", "unpaired", "invalid"}


def local_root() -> Path:
    base = (Path(os.environ["LOCALAPPDATA"]) if sys.platform == "win32"
            else Path.home() / "Library" / "Application Support")
    return base / "MD-Vault" / "Browser"


def valid_origin(origin: object) -> bool:
    # Browser URL.origin is ASCII and never includes credentials, a path or a query.
    if not isinstance(origin, str) or not ORIGIN.fullmatch(origin):
        return False
    try:
        parts = urlsplit(origin)
        # Older Python builds split bracketed hosts without validating the IPv6 address.
        if parts.netloc.startswith("["):
            IPv6Address(parts.hostname)
        return bool(parts.hostname) and parts.port not in (0, 443)
    except ValueError:
        return False


def validate_origins(values: object) -> list[str]:
    if not isinstance(values, list) or not all(valid_origin(value) for value in values):
        raise ValueError("关联站点必须是准确的 HTTPS 来源，例如 https://login.example.com")
    return list(dict.fromkeys(values))


def forward(root: Path, caller: str, origin: Optional[str]) -> str:
    """Only send bytes over a local named pipe / Unix socket. Never unpickle IPC data."""
    try:
        address = (root / "desktop.ipc").read_text(encoding="utf-8")
        if sys.platform == "win32" and not address.startswith("\\\\.\\pipe\\"):
            return "unavailable"
        with Client(address) as conn:
            conn.send_bytes(json.dumps([caller, origin]).encode("ascii"))
            if not conn.poll(4):
                return "unavailable"
            status = conn.recv_bytes(32).decode("ascii")
            return status if status in RESULTS else "unavailable"
    except (OSError, EOFError, UnicodeError):
        return "unavailable"


def native_request(caller: str, source: BinaryIO, sink: BinaryIO, root: Path) -> None:
    """Read exactly one Chromium Native Messaging frame, reply with status only."""
    status = "invalid"
    try:
        header = source.read(4)
        if len(header) == 4 and EXTENSION.fullmatch(caller):
            length, = struct.unpack("=I", header)
            if 0 < length <= MAX_REQUEST:
                payload = source.read(length)
                if len(payload) == length:
                    request = json.loads(payload.decode("utf-8"))
                    if request == {"action": "ping"}:
                        # Only an explicit, site-free connection check may omit the origin.
                        status = forward(root, caller, None)
                    elif isinstance(request, dict) and request.keys() == {"origin"} and valid_origin(request["origin"]):
                        status = forward(root, caller, request["origin"])
    except (ValueError, RecursionError):
        status = "invalid"
    response = json.dumps({"status": status}).encode("ascii")
    sink.write(struct.pack("=I", len(response)) + response)
    sink.flush()


def native_main(caller: str) -> None:
    if sys.platform == "win32":
        # A windowed PyInstaller executable has no sys.stdin/sys.stdout wrappers.
        import ctypes
        import msvcrt

        handle = ctypes.WinDLL("kernel32", use_last_error=True).GetStdHandle
        handle.argtypes = [ctypes.c_ulong]
        handle.restype = ctypes.c_void_p
        incoming = msvcrt.open_osfhandle(handle(-10), os.O_RDONLY | os.O_BINARY)
        outgoing = msvcrt.open_osfhandle(handle(-11), os.O_WRONLY | os.O_BINARY)
        with os.fdopen(incoming, "rb") as source, os.fdopen(outgoing, "wb") as sink:
            native_request(caller, source, sink, local_root())
    else:
        native_request(caller, sys.stdin.buffer, sys.stdout.buffer, local_root())


class SiteListener:
    def __init__(self, root: Path, lookup: Callable[[str, Optional[str]], str]):
        self._lookup = lookup
        self._endpoint = root / "desktop.ipc"
        self._listener = Listener(family="AF_PIPE" if sys.platform == "win32" else "AF_UNIX")
        self._address = self._listener.address
        self._closing = threading.Event()
        try:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._endpoint.write_text(self._address, encoding="utf-8")
        except OSError:
            self._listener.close()
            raise
        self._thread = threading.Thread(target=self._serve, name="MD-Vault site lookup", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._closing.is_set():
            with self._listener.accept() as conn:
                if self._closing.is_set():
                    break
                try:
                    if not conn.poll(2):
                        continue
                    payload = conn.recv_bytes(MAX_REQUEST + 128)
                    request = json.loads(payload.decode("ascii"))
                    if (not isinstance(request, list) or len(request) != 2 or not isinstance(request[0], str)
                            or not EXTENSION.fullmatch(request[0])
                            or (request[1] is not None and not valid_origin(request[1]))):
                        conn.send_bytes(b"invalid")
                        continue
                    status = self._lookup(*request)
                    conn.send_bytes(status.encode("ascii"))
                except (OSError, EOFError, ValueError, RecursionError):
                    # A malformed or disconnected sender must not prevent the next lookup.
                    continue

    def close(self) -> None:
        self._closing.set()
        if self._endpoint.exists() and self._endpoint.read_text(encoding="utf-8") == self._address:
            self._endpoint.unlink()
        if self._thread.is_alive():
            with Client(self._address):
                pass
            self._thread.join(timeout=3)
        self._listener.close()
