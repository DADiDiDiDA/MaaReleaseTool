# -*- coding: utf-8 -*-
"""Token 的安全存储（Windows DPAPI）。

config.json 里不再出现明文 Token，而是保存 `dpapi:v1:<base64>`：
DPAPI 使用「当前 Windows 用户」的凭据加密，密文复制到其他机器 / 其他用户
都无法解密，所以即使整个目录被分享出去，也不会泄露 Token。

非 Windows 或加密不可用时，protect() 返回 None —— 调用方应选择「不落盘」，
即 Token 只在本次会话内有效，避免退回明文存储。
"""

import base64
import ctypes
import os

PREFIX = "dpapi:v1:"

# CRYPTPROTECT_UI_FORBIDDEN：加密时不弹任何对话框（后台/窗口化程序必须）
_UI_FORBIDDEN = 0x01


class _Blob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _crypt32():
    if os.name != "nt":
        return None
    try:
        lib = ctypes.WinDLL("crypt32", use_last_error=True)
    except Exception:
        return None
    lib.CryptProtectData.argtypes = [
        ctypes.POINTER(_Blob), ctypes.c_wchar_p, ctypes.POINTER(_Blob),
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_Blob),
    ]
    lib.CryptProtectData.restype = ctypes.c_int
    lib.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_Blob),
    ]
    lib.CryptUnprotectData.restype = ctypes.c_int
    return lib


def _make_blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    # 返回 buf 一起持有，防止底层内存被回收
    return blob, buf


def _take_blob(lib, blob):
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        try:
            ctypes.WinDLL("kernel32", use_last_error=True).LocalFree(blob.pbData)
        except Exception:
            pass


def available():
    """当前环境是否支持加密存储。"""
    return _crypt32() is not None


def protect(text):
    """明文 -> `dpapi:v1:<base64>`；失败或不可用时返回 None。"""
    if not text:
        return None
    lib = _crypt32()
    if lib is None:
        return None
    try:
        raw = text.encode("utf-8")
        blobin, _buf = _make_blob(raw)
        blobout = _Blob()
        ok = lib.CryptProtectData(
            ctypes.byref(blobin), None, None, None, None, _UI_FORBIDDEN,
            ctypes.byref(blobout),
        )
        if not ok:
            return None
        data = _take_blob(lib, blobout)
        return PREFIX + base64.b64encode(data).decode("ascii")
    except Exception:
        return None


def unprotect(token):
    """`dpapi:v1:<base64>` -> 明文；格式不符 / 解密失败（换了用户或机器）返回 None。"""
    if not isinstance(token, str) or not token.startswith(PREFIX):
        return None
    lib = _crypt32()
    if lib is None:
        return None
    try:
        raw = base64.b64decode(token[len(PREFIX):], validate=True)
    except Exception:
        return None
    try:
        blobin, _buf = _make_blob(raw)
        blobout = _Blob()
        ok = lib.CryptUnprotectData(
            ctypes.byref(blobin), None, None, None, None, _UI_FORBIDDEN,
            ctypes.byref(blobout),
        )
        if not ok:
            return None
        return _take_blob(lib, blobout).decode("utf-8")
    except Exception:
        return None
