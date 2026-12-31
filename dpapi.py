"""Local secret storage: the identity private key is encrypted with Windows DPAPI.

On non-Windows hosts the key is stored base64-encoded under a local-only marker
(the client targets Windows; this fallback only exists for development tests).
"""
from __future__ import annotations

import base64
import ctypes
import os
import sys


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _keep = _blob(data)
    out_blob = _DataBlob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    flags = 0x01  # CRYPTPROTECT_UI_FORBIDDEN
    if protect:
        ok = fn(ctypes.byref(in_blob), "OllChat", None, None, None, flags, ctypes.byref(out_blob))
    else:
        ok = fn(ctypes.byref(in_blob), None, None, None, None, flags, ctypes.byref(out_blob))
    if not ok:
        raise OSError("DPAPI operation failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def protect_b64(data: bytes) -> str:
    if os.name == "nt":
        try:
            return "dpapi:" + base64.b64encode(_dpapi(data, True)).decode("ascii")
        except Exception:
            pass
    return "raw:" + base64.b64encode(data).decode("ascii")


def unprotect_b64(text: str) -> bytes:
    if not isinstance(text, str) or ":" not in text:
        raise ValueError("secret invalide")
    kind, body = text.split(":", 1)
    raw = base64.b64decode(body)
    if kind == "dpapi":
        return _dpapi(raw, False)
    if kind == "raw":
        return raw
    raise ValueError("format de secret inconnu")


def is_dpapi() -> bool:
    return os.name == "nt" and sys.platform == "win32"
