"""Шифрование секретов (например, MTProto-прокси) через Windows DPAPI."""

from __future__ import annotations

import base64
import ctypes
import os
from ctypes import wintypes

PREFIX = "dpapi:"
_ENTROPY = b"ZapretManager.secret.v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _make_blob(data: bytes) -> tuple[_DATA_BLOB, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, max(1, len(data)))
    blob = _DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    return blob, buffer


def _setup() -> tuple[ctypes.WinDLL, ctypes.WinDLL]:
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    return crypt32, kernel32


def protect(text: str, entropy: bytes = _ENTROPY) -> str:
    """Шифрует строку для текущего пользователя Windows (DPAPI)."""
    text = str(text or "")
    if not text:
        return ""
    if os.name != "nt":
        # На не-Windows оставляем как есть (приложение только для Windows).
        return text
    crypt32, kernel32 = _setup()
    data_in, _keep_in = _make_blob(text.encode("utf-8"))
    entropy_blob, _keep_entropy = _make_blob(entropy) if entropy else (None, None)
    data_out = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(data_in),
        "ZapretManager",
        ctypes.byref(entropy_blob) if entropy_blob is not None else None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(data_out),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptProtectData failed")
    try:
        encrypted = ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(data_out.pbData, wintypes.HLOCAL))
    return PREFIX + base64.b64encode(encrypted).decode("ascii")


def unprotect(value: str, entropy: bytes = _ENTROPY) -> str:
    """Расшифровывает dpapi:-строку; обычный текст возвращает как есть."""
    raw = str(value or "")
    if not raw:
        return ""
    if not raw.startswith(PREFIX):
        return raw  # старая версия config.json с открытым текстом
    if os.name != "nt":
        return ""
    try:
        encrypted = base64.b64decode(raw[len(PREFIX):], validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("повреждённая dpapi-строка") from exc
    crypt32, kernel32 = _setup()
    data_in, _keep_in = _make_blob(encrypted)
    entropy_blob, _keep_entropy = _make_blob(entropy) if entropy else (None, None)
    data_out = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(data_in),
        None,
        ctypes.byref(entropy_blob) if entropy_blob is not None else None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(data_out),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed")
    try:
        plain = ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(data_out.pbData, wintypes.HLOCAL))
    return plain.decode("utf-8", errors="replace")
