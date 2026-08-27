"""剪贴板工具：全格式快照与恢复、读取文本。

用途：程序通过"模拟 Ctrl+C"抓取鼠标选中的文本。为避免破坏用户
剪贴板里原有的内容（文本 / 图片 / 文件列表 / HTML 等），在模拟复制前
对所有 HGLOBAL 类剪贴板格式做字节级快照，抓取完成后原样恢复。

标准格式中少数格式的句柄不是 HGLOBAL（而是 GDI 句柄），无法按内存块
保存，见 _NON_HGLOBAL；这些格式在恢复时会被跳过（实际场景极少受损）。
"""

import ctypes
import time
from ctypes import wintypes

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GMEM_MOVEABLE = 0x0002
CF_UNICODETEXT = 13

# 句柄不是 HGLOBAL 的标准格式（CF_BITMAP / CF_PALETTE / METAFILE 等）
_NON_HGLOBAL = {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E}

_HG = ctypes.c_void_p

_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.argtypes = []
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.argtypes = []
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
_user32.EnumClipboardFormats.restype = wintypes.UINT
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.SetClipboardData.argtypes = [wintypes.UINT, _HG]
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.GetClipboardSequenceNumber.argtypes = []
_user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

_kernel32.GlobalLock.argtypes = [_HG]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [_HG]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalSize.argtypes = [_HG]
_kernel32.GlobalSize.restype = ctypes.c_size_t
_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = _HG


def _open_clipboard(retries=12, delay=0.01):
    """打开剪贴板。剪贴板可能被其他进程短暂占用，做小重试。"""
    for _ in range(retries):
        if _user32.OpenClipboard(None):
            return True
        time.sleep(delay)
    return False


def get_text():
    """读取剪贴板 Unicode 文本；无文本返回 None。"""
    if not _open_clipboard():
        return None
    try:
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            size = _kernel32.GlobalSize(handle)
            raw = ctypes.string_at(ptr, size)
        finally:
            _kernel32.GlobalUnlock(handle)
        text = raw.decode("utf-16-le", errors="ignore")
        return text.split("\x00", 1)[0]
    finally:
        _user32.CloseClipboard()


def set_text(text):
    """写入 Unicode 文本到剪贴板（测试与调试用）。"""
    data = text.encode("utf-16-le") + b"\x00\x00"
    if not _open_clipboard():
        return False
    try:
        _user32.EmptyClipboard()
        handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return False
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            _kernel32.GlobalUnlock(handle)
        return bool(_user32.SetClipboardData(CF_UNICODETEXT, handle))
    finally:
        _user32.CloseClipboard()


def sequence_number():
    """剪贴板序列号：任何一次剪贴板修改都会使其自增。"""
    return _user32.GetClipboardSequenceNumber()


def snapshot():
    """快照剪贴板中所有 HGLOBAL 类格式的原始字节。返回 dict{fmt: bytes}。

    在"模拟 Ctrl+C"之前调用。失败（无法打开等）返回空 dict。
    """
    data = {}
    if not _open_clipboard():
        return data
    try:
        formats = []
        fmt = _user32.EnumClipboardFormats(0)
        while fmt:
            formats.append(fmt)
            fmt = _user32.EnumClipboardFormats(fmt)

        for fmt in formats:
            if fmt in _NON_HGLOBAL:
                continue
            handle = _user32.GetClipboardData(fmt)
            if not handle:
                continue
            ptr = _kernel32.GlobalLock(handle)
            if not ptr:
                continue
            try:
                size = _kernel32.GlobalSize(handle)
                if size:
                    data[fmt] = ctypes.string_at(ptr, size)
            finally:
                _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()
    return data


def restore(data):
    """将 snapshot() 的结果写回剪贴板。data 为空 dict 时不动剪贴板。"""
    if not data:
        return
    if not _open_clipboard():
        return
    try:
        _user32.EmptyClipboard()
        for fmt, buf in data.items():
            handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(buf))
            if not handle:
                continue
            ptr = _kernel32.GlobalLock(handle)
            if not ptr:
                continue
            try:
                ctypes.memmove(ptr, buf, len(buf))
            finally:
                _kernel32.GlobalUnlock(handle)
            # 成功后内存所有权移交系统；失败则忽略该格式
            _user32.SetClipboardData(fmt, handle)
    finally:
        _user32.CloseClipboard()
