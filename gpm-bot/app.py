"""Mở GPM Bot trong cửa sổ riêng (webview), không cần Chrome, không hiện cửa sổ cmd.

Bấm đúp shortcut "GPM Bot" (hoặc chạy: pythonw app.py). Đóng cửa sổ là thoát tool.
Mở lần hai khi tool đang chạy thì chỉ đưa cửa sổ đang mở lên trước.
Tham số: --server  chỉ chạy máy chủ giao diện, không mở cửa sổ (dùng khi gỡ lỗi).
         --port N  dùng cổng khác với cổng trong settings.
"""
import ctypes
import logging
import sys
import threading
import traceback
from pathlib import Path

TITLE = "GPM Bot"
ICON = Path(__file__).resolve().parent / "gpm_bot" / "static" / "icon.ico"


def _fatal(msg: str) -> None:
    """Không có console nên báo lỗi khởi động bằng hộp thoại Windows."""
    try:
        # Tiêu đề phải khác TITLE để _find_window không nhầm hộp thoại này với cửa sổ chính
        ctypes.windll.user32.MessageBoxW(0, msg, "GPM Bot - Lỗi", 0x10)
    except Exception:
        pass


def _find_window() -> int:
    return ctypes.windll.user32.FindWindowW(None, TITLE)


def _focus_existing() -> bool:
    """Đưa cửa sổ GPM Bot đang mở lên trước. Trả về False nếu không tìm thấy cửa sổ nào."""
    u = ctypes.windll.user32
    hwnd = _find_window()
    if not hwnd:
        return False
    u.ShowWindow(hwnd, 9)  # SW_RESTORE: bung lại nếu đang thu nhỏ
    u.SetForegroundWindow(hwnd)
    return True


def _set_icon() -> None:
    """Gắn icon của tool cho cửa sổ (mặc định là icon của Python)."""
    try:
        u = ctypes.windll.user32
        u.LoadImageW.restype = ctypes.c_void_p
        u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        hwnd = _find_window()
        for which, size in ((0, 16), (1, 32)):  # ICON_SMALL, ICON_BIG
            h = u.LoadImageW(None, str(ICON), 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
            if hwnd and h:
                u.SendMessageW(hwnd, 0x80, which, h)  # WM_SETICON
    except Exception:
        pass


def main() -> None:
    from gpm_bot.logger import get_logger
    from gpm_bot.webui import make_server, manager

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    log = get_logger()
    try:
        port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else None
        server, url = make_server(port)
    except OSError:
        if not _focus_existing():  # đã mở sẵn thì chỉ cần đưa cửa sổ đó lên trước
            _fatal("GPM Bot đang chạy ngầm nhưng không có cửa sổ, hoặc cổng giao diện đang bị chương trình khác dùng.\n\n"
                   "Mở Task Manager, tắt các tiến trình pythonw.exe rồi mở lại GPM Bot.")
        return
    threading.Thread(target=server.serve_forever, daemon=True, name="ui").start()

    def shutdown() -> None:
        if manager.busy:  # dừng tử tế để các profile được stop
            log.warning("Đóng cửa sổ khi đang chạy: dừng lượt chạy và stop các profile")
            manager.stop()
            threading.Thread(target=manager.wait, daemon=True).start()
            for t in threading.enumerate():
                if t.name.startswith("profile"):
                    t.join(timeout=40)
        server.shutdown()

    if "--server" in sys.argv:
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            shutdown()
        return

    try:
        import webview
    except ImportError:
        _fatal("Thiếu thư viện pywebview. Hãy chạy Cai-dat.bat rồi mở lại.")
        server.shutdown()
        return
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True  # link Google Sheet mở bằng trình duyệt mặc định
    window = webview.create_window(TITLE, url, width=1320, height=880, min_size=(960, 640))
    window.events.shown += _set_icon
    webview.start()  # chặn cho tới khi đóng cửa sổ
    shutdown()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        try:
            from gpm_bot.logger import get_logger
            get_logger().error(traceback.format_exc())
        except Exception:
            pass
        _fatal("GPM Bot gặp lỗi khi khởi động:\n\n" + traceback.format_exc()[-600:])
