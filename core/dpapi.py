# -*- coding: utf-8 -*-
"""Windows DPAPI current-user secret protection (CryptProtectData / CryptUnprotectData)."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import os

_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _to_blob(raw: bytes) -> tuple[_DATA_BLOB, ctypes.Array]:
    buf = ctypes.create_string_buffer(raw, len(raw))
    return _DATA_BLOB(len(raw), buf), buf


def protect_secret(secret: str) -> str:
    """Encrypt `secret` for the current Windows user; returns base64 ciphertext."""
    raw = str(secret or "").encode("utf-8")
    if not raw:
        return ""
    if os.name != "nt":
        raise OSError("DPAPI requires Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    in_blob, _keep = _to_blob(raw)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "ai-help-chat",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("DPAPI CryptProtectData failed")
    try:
        encrypted = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return base64.b64encode(encrypted).decode("ascii")
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def unprotect_secret(encoded: str) -> str:
    """Decrypt a base64 ciphertext produced by `protect_secret`."""
    text = str(encoded or "").strip()
    if not text:
        return ""
    raw = base64.b64decode(text.encode("ascii"), validate=True)
    if not raw:
        return ""
    if os.name != "nt":
        raise OSError("DPAPI requires Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    in_blob, _keep = _to_blob(raw)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("DPAPI CryptUnprotectData failed")
    try:
        plain = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return plain.decode("utf-8")
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))
