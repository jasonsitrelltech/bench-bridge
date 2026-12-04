# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""Windows' own per-user protection for the bench token (DPAPI), through ctypes.

`protect` encrypts bytes so that only the same Windows user on the same
computer can read them back; `unprotect` reverses it. Nothing is installed and
no key is kept by this program: Windows holds the key with the user's sign-in.

Only available on Windows. `available()` says whether it can be used; the
token store falls back to a plain file readable by the user alone elsewhere
(development and tests).
"""

import sys

_DESCRIPTION = "bench bridge token"
_UI_FORBIDDEN = 0x01     # CRYPTPROTECT_UI_FORBIDDEN: never show a prompt


def available() -> bool:
    return sys.platform == "win32"


if available():
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_Blob), wintypes.LPCWSTR, ctypes.POINTER(_Blob), ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_Blob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_Blob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    def _blob(data: bytes):
        buffer = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer

    def _take(blob) -> bytes:
        try:
            return ctypes.string_at(blob.pbData, blob.cbData)
        finally:
            _kernel32.LocalFree(blob.pbData)

    def protect(data: bytes) -> bytes:
        source, _keep = _blob(data)
        out = _Blob()
        ok = _crypt32.CryptProtectData(ctypes.byref(source), _DESCRIPTION, None, None, None,
                                       _UI_FORBIDDEN, ctypes.byref(out))
        if not ok:
            raise OSError(ctypes.get_last_error(), "Windows could not protect the token")
        return _take(out)

    def unprotect(data: bytes) -> bytes:
        source, _keep = _blob(data)
        out = _Blob()
        ok = _crypt32.CryptUnprotectData(ctypes.byref(source), None, None, None, None,
                                         _UI_FORBIDDEN, ctypes.byref(out))
        if not ok:
            raise OSError(ctypes.get_last_error(),
                          "Windows could not read the token back: it was saved by another "
                          "Windows user or on another computer. Run setup again.")
        return _take(out)

else:   # pragma: no cover - exercised only off Windows

    def protect(data: bytes) -> bytes:
        raise OSError("Windows data protection is only available on Windows")

    def unprotect(data: bytes) -> bytes:
        raise OSError("Windows data protection is only available on Windows")
