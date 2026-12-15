"""轻量级屏幕与前台窗口感知工具（不依赖 pywin32，内存开销极低）。"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import io

import mss
from PIL import Image
import psutil


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD

_version = ctypes.WinDLL("version", use_last_error=True)
_version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
_version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
_version.GetFileVersionInfoW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
]
_version.GetFileVersionInfoW.restype = wintypes.BOOL
_version.VerQueryValueW.argtypes = [
    wintypes.LPCVOID,
    wintypes.LPCWSTR,
    ctypes.POINTER(wintypes.LPVOID),
    ctypes.POINTER(wintypes.UINT),
]
_version.VerQueryValueW.restype = wintypes.BOOL

_PE_META_CACHE: dict[str, tuple[str, str, str]] = {}


@dataclass(frozen=True)
class ActiveWindowInfo:
    title: str
    process_name: str
    pid: int
    exe_path: str = ""
    file_description: str = ""
    product_name: str = ""
    company_name: str = ""


def _read_pe_version_info(exe_path: str) -> tuple[str, str, str]:
    """通过 Windows version.dll 读取可执行文件的 FileDescription/ProductName/CompanyName（带内存缓存）。"""
    if not exe_path:
        return "", "", ""
    key = exe_path.lower()
    if key in _PE_META_CACHE:
        return _PE_META_CACHE[key]

    result = ("", "", "")
    try:
        dummy = wintypes.DWORD(0)
        size = _version.GetFileVersionInfoSizeW(exe_path, ctypes.byref(dummy))
        if size > 0:
            buf = ctypes.create_string_buffer(size)
            if _version.GetFileVersionInfoW(exe_path, 0, size, buf):
                # 先读取 Translation 表获取语言代码页
                trans_ptr = wintypes.LPVOID()
                trans_len = wintypes.UINT(0)
                lang_cp_candidates = ["040904b0", "080404b0", "040904e4", "000004b0"]
                if _version.VerQueryValueW(
                    buf,
                    r"\VarFileInfo\Translation",
                    ctypes.byref(trans_ptr),
                    ctypes.byref(trans_len),
                ) and trans_len.value >= 4 and trans_ptr.value:
                    arr = ctypes.cast(
                        trans_ptr.value, ctypes.POINTER(ctypes.c_ushort)
                    )
                    lang_cp = f"{arr[0]:04x}{arr[1]:04x}"
                    lang_cp_candidates.insert(0, lang_cp)

                def _query_field(field: str) -> str:
                    for lcp in lang_cp_candidates:
                        val_ptr = wintypes.LPVOID()
                        val_len = wintypes.UINT(0)
                        sub_block = f"\\StringFileInfo\\{lcp}\\{field}"
                        if (
                            _version.VerQueryValueW(
                                buf,
                                sub_block,
                                ctypes.byref(val_ptr),
                                ctypes.byref(val_len),
                            )
                            and val_ptr.value
                            and val_len.value > 0
                        ):
                            text = ctypes.wstring_at(val_ptr.value).strip()
                            if text:
                                return text
                    return ""

                result = (
                    _query_field("FileDescription"),
                    _query_field("ProductName"),
                    _query_field("CompanyName"),
                )
    except Exception:
        result = ("", "", "")

    _PE_META_CACHE[key] = result
    return result


def get_active_window() -> ActiveWindowInfo:
    """获取当前前台活动窗口标题、进程名与软件元数据。"""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return ActiveWindowInfo(title="", process_name="", pid=0)

    length = _user32.GetWindowTextLengthW(hwnd)
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()

    pid_val = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
    pid = int(pid_val.value)
    proc_name = ""
    exe_path = ""
    if pid > 0:
        try:
            proc = psutil.Process(pid)
            proc_name = proc.name()
            try:
                exe_path = proc.exe()
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                exe_path = ""
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            proc_name = ""

    file_desc, prod_name, company = _read_pe_version_info(exe_path)
    return ActiveWindowInfo(
        title=title,
        process_name=proc_name,
        pid=pid,
        exe_path=exe_path,
        file_description=file_desc,
        product_name=prod_name,
        company_name=company,
    )


def compute_dhash(image: Image.Image, hash_size: int = 8) -> int:
    """计算 64-bit 差异哈希（dHash），用于低开销检测画面是否变化。"""
    resized = image.convert("L").resize(
        (hash_size + 1, hash_size), Image.Resampling.BILINEAR
    )
    pixels = list(resized.getdata())
    bits = 0
    for row in range(hash_size):
        offset = row * (hash_size + 1)
        for col in range(hash_size):
            bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
    return bits


def hamming_distance(h1: int, h2: int) -> int:
    """计算两个 dHash 的汉明距离（0~64）。"""
    return (h1 ^ h2).bit_count()


def capture_screen_image(monitor_index: int = 1, max_width: int = 960) -> Image.Image:
    """截取主屏幕并按比例缩放到指定最大宽度。"""
    with mss.mss() as sct:
        monitors = sct.monitors
        idx = monitor_index if 0 < monitor_index < len(monitors) else 1
        raw = sct.grab(monitors[idx])
        img = Image.frombytes("RGB", raw.size, raw.rgb)

    if max_width > 0 and img.width > max_width:
        ratio = max_width / img.width
        new_size = (max_width, max(1, int(img.height * ratio)))
        img = img.resize(new_size, Image.Resampling.LANCZOS)
    return img


def image_to_jpeg_base64(image: Image.Image, quality: int = 80) -> str:
    """将 PIL 图片压缩为 JPEG 并编码为 Base64 字符串。"""
    buf = io.BytesIO()
    rgb = image.convert("RGB")
    rgb.save(buf, format="JPEG", quality=quality, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def capture_screen_base64(
    monitor_index: int = 1,
    max_width: int = 960,
    quality: int = 80,
) -> tuple[str, tuple[int, int], int]:
    """截屏并返回 (base64_jpeg, (width, height), dhash)。"""
    img = capture_screen_image(monitor_index=monitor_index, max_width=max_width)
    dhash = compute_dhash(img)
    b64 = image_to_jpeg_base64(img, quality=quality)
    return b64, img.size, dhash
