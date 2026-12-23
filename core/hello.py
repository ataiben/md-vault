"""Windows Hello RSA wrapping via the Microsoft Passport key storage provider."""
import ctypes as ct
from contextlib import contextmanager
from ctypes import byref, c_void_p, c_ulong, sizeof

_cng = ct.WinDLL("ncrypt")
_MISSING = {0x8009000D, 0x80090016, 0x80090011}
_PKCS1 = 2
_MANDATORY = 1


def _check(status):
    if status:
        raise OSError(f"Windows Hello (0x{status & 0xffffffff:08X})")


def _sid():
    # TOKEN_USER begins with the SID pointer. -4 is GetCurrentProcessToken().
    adv = ct.WinDLL("advapi32", use_last_error=True)
    buf = ct.create_string_buffer(256)
    size = c_ulong()
    if not adv.GetTokenInformation(c_void_p(-4), 1, buf, sizeof(buf), byref(size)):
        raise ct.WinError(ct.get_last_error())
    sid = ct.c_wchar_p()
    if not adv.ConvertSidToStringSidW(c_void_p.from_buffer(buf), byref(sid)):
        raise ct.WinError(ct.get_last_error())
    try:
        return sid.value
    finally:
        ct.windll.kernel32.LocalFree(sid)


def _set(handle, prop, value):
    _check(_cng.NCryptSetProperty(handle, prop, byref(value), sizeof(value), 0))


def _get(handle, prop):
    value, count = c_ulong(), c_ulong()
    _check(_cng.NCryptGetProperty(handle, prop, byref(value), sizeof(value), byref(count), 0))
    return value.value


@contextmanager
def _open(identity, create=False):
    provider, handle = c_void_p(), c_void_p()
    name = f"{_sid()}//MD-Vault/Unlock/{identity}"
    _check(_cng.NCryptOpenStorageProvider(
        byref(provider), "Microsoft Passport Key Storage Provider", 0
    ))
    try:
        if create:
            _check(_cng.NCryptCreatePersistedKey(provider, byref(handle), "RSA", name, 0, 0))
            _set(handle, "Length", c_ulong(2048))
            _set(handle, "Key Usage", c_ulong(1))  # Decrypt only, no key import.
            _set(handle, "NgcCacheType", c_ulong(_MANDATORY))
            _check(_cng.NCryptFinalizeKey(handle, 0))
        else:
            status = _cng.NCryptOpenKey(provider, byref(handle), name, 0, 0)
            if status & 0xffffffff in _MISSING:
                yield None
                return
            _check(status)
        yield handle
    finally:
        if handle.value:
            _cng.NCryptFreeObject(handle)
        _cng.NCryptFreeObject(provider)


def remove(identity):
    with _open(identity) as handle:
        if handle:
            _check(_cng.NCryptDeleteKey(handle, 0))
            handle.value = None  # NCryptDeleteKey also releases the handle.


def protect(identity, key):
    with _open(identity, create=True) as handle:
        out, count = ct.create_string_buffer(256), c_ulong()
        _check(_cng.NCryptEncrypt(
            handle, key, len(key), None, out, sizeof(out), byref(count), _PKCS1
        ))
        return out.raw[:count.value]


def recover(identity, wrapped):
    if len(wrapped) != 256:
        raise ValueError("Windows Hello 凭据损坏")
    with _open(identity) as handle:
        if not handle:
            raise OSError("未找到 Windows Hello 密钥")
        if _get(handle, "NgcCacheType") != _MANDATORY or _get(handle, "Key Usage") & 8:
            raise OSError("Windows Hello 密钥不符合验证策略")
        _set(handle, "PinCacheIsGestureRequired", c_ulong(1))
        _set(handle, "Use Context", ct.create_unicode_buffer("解锁 MD-Vault 密码库"))
        out, count = ct.create_string_buffer(256), c_ulong()
        _check(_cng.NCryptDecrypt(
            handle, wrapped, len(wrapped), None, out, sizeof(out), byref(count), _PKCS1
        ))
        return out.raw[:count.value]
