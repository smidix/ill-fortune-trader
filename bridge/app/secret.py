"""Encrypt saved MT5 passwords at rest.

On Windows this uses DPAPI (CryptProtectData), tied to the Windows user, so the stored
blob is useless if the database file is copied elsewhere. On other systems (local mock
development only) it falls back to base64, which is NOT encryption.
"""
from __future__ import annotations

import base64
import sys

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _to_blob(data: bytes) -> _Blob:
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    def _from_blob(b: _Blob) -> bytes:
        out = ctypes.string_at(b.pbData, b.cbData)
        ctypes.windll.kernel32.LocalFree(b.pbData)
        return out

    def protect(text: str) -> bytes:
        src, dst = _to_blob(text.encode("utf-8")), _Blob()
        if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(dst)):
            raise OSError("CryptProtectData failed")
        return _from_blob(dst)

    def unprotect(blob: bytes) -> str:
        src, dst = _to_blob(blob), _Blob()
        if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(dst)):
            raise OSError("CryptUnprotectData failed")
        return _from_blob(dst).decode("utf-8")
else:
    def protect(text: str) -> bytes:
        return base64.b64encode(text.encode("utf-8"))

    def unprotect(blob: bytes) -> str:
        return base64.b64decode(blob).decode("utf-8")
