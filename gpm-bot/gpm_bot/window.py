"""Đưa cửa sổ trình duyệt của profile sang màn hình phụ (mặc định: màn hình phụ nằm bên trái).

Toạ độ màn hình đọc bằng Win32 (EnumDisplayMonitors) ở chế độ per-monitor DPI của RIÊNG luồng gọi,
nên không ảnh hưởng giao diện tool. Chrome dùng toạ độ DIP, nên đổi px -> DIP theo tỉ lệ của màn hình đích.
"""
from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes

_lock = threading.Lock()
_slot = 0  # mỗi cửa sổ lệch nhau một chút để không đè khít lên nhau


def monitors() -> list[dict]:
    """[{left, top, right, bottom (vùng làm việc, px thật), scale, primary}] của mọi màn hình."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.windll.user32
    old = None
    try:  # per-monitor DPI v2 chỉ cho luồng này
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        old = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    out: list[dict] = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
                              ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(hmon, _hdc, _rc, _lp):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            dpi_x, dpi_y = wintypes.UINT(96), wintypes.UINT(96)
            try:
                ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
            except Exception:
                pass
            w = mi.rcWork
            out.append({"left": w.left, "top": w.top, "right": w.right, "bottom": w.bottom,
                        "mon_left": mi.rcMonitor.left, "mon_right": mi.rcMonitor.right,
                        "scale": (dpi_x.value or 96) / 96, "primary": bool(mi.dwFlags & 1)})
        return 1

    try:
        user32.EnumDisplayMonitors(None, None, proc(cb), 0)
    finally:
        if old:
            try:
                user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))
            except Exception:
                pass
    return out


def target_monitor(which: str = "left") -> dict | None:
    """Màn hình phụ cần đặt cửa sổ. left/right = màn hình phụ ngoài cùng bên trái/phải; primary = màn hình chính."""
    mons = monitors()
    if which == "primary":
        return next((m for m in mons if m["primary"]), None)
    others = [m for m in mons if not m["primary"]]
    if not others:
        return None
    return min(others, key=lambda m: m["mon_left"]) if which != "right" else max(others, key=lambda m: m["mon_left"])


def _dip_rect(m: dict) -> dict:
    """Vùng làm việc của màn hình theo DIP như Chrome hiểu.

    Chrome giữ cạnh tiếp giáp với màn hình chính: màn hình nằm bên trái màn hình chính có cạnh phải ở x=0,
    bên phải thì cạnh trái ở x=0 (theo DIP của màn hình chính). Ngoài hai trường hợp đó chia thẳng theo tỉ lệ.
    """
    s = m["scale"] or 1.0
    w, h = (m["right"] - m["left"]) / s, (m["bottom"] - m["top"]) / s
    if m["mon_right"] <= 0:  # nằm bên trái màn hình chính: neo theo cạnh phải
        left = m["mon_right"] / s - (m["mon_right"] - m["left"]) / s
    else:
        left = m["left"] / s
    return {"left": int(left), "top": int(m["top"] / s), "width": int(w), "height": int(h)}


def launch_arg(cfg: dict) -> str:
    """Tham số Chrome để cửa sổ mở ngay ở màn hình đích (sau đó place() đặt lại cho chắc)."""
    conf = cfg.get("window") or {}
    if not conf.get("enabled", True):
        return ""
    m = target_monitor(conf.get("monitor", "left"))
    if not m:
        return ""
    r = _dip_rect(m)
    return f"--window-position={r['left'] + 20},{r['top'] + 20}"


def place(context, cfg: dict, log) -> None:
    """Chuyển cửa sổ của profile sang màn hình đích bằng CDP. Lỗi thì chỉ cảnh báo, không làm hỏng tác vụ."""
    global _slot
    conf = cfg.get("window") or {}
    if not conf.get("enabled", True):
        return
    try:
        m = target_monitor(conf.get("monitor", "left"))
        if not m:  # chỉ có một màn hình: giữ nguyên vị trí
            return
        r = _dip_rect(m)
        page = context.pages[0] if context.pages else context.new_page()
        cdp = context.new_cdp_session(page)
        try:
            win = cdp.send("Browser.getWindowForTarget")
            wid, cur = win["windowId"], win["bounds"]
            cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "normal"}})
            if conf.get("maximize", True):
                cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {
                    "left": r["left"] + 50, "top": r["top"] + 50, "width": 800, "height": 600}})
                cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "maximized"}})
            else:
                with _lock:
                    off = (_slot % 6) * 30
                    _slot += 1
                width = min(cur.get("width") or 1280, r["width"])
                height = min(cur.get("height") or 800, r["height"])
                left = r["left"] + min(off, max(0, r["width"] - width))
                top = r["top"] + min(off, max(0, r["height"] - height))
                cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {
                    "left": left, "top": top, "width": width, "height": height}})
        finally:
            try:
                cdp.detach()
            except Exception:
                pass
    except Exception as e:
        log.warning(f"Không chuyển được cửa sổ sang màn hình phụ: {str(e).splitlines()[0][:120]}")
