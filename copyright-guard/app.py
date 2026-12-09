"""Canh Bản Quyền YouTube.

Chạy trong Tool Manager (thẻ "Canh Bản Quyền", cổng 5015): Tool Manager nạp `app` qua _tool_server.py,
chạy nền, không có cửa sổ cmd. Profile đang theo dõi lúc tool tắt sẽ được theo dõi tiếp khi tool chạy lại.

Chạy riêng không qua Tool Manager: `pythonw app.py` (cửa sổ riêng, không cmd), hoặc
`python app.py --browser` / `--no-window`.
"""
import argparse
import sys
import threading
import time
import webbrowser

from copyright_guard.monitor import Manager
from copyright_guard.server import create_app

TITLE = "Canh Bản Quyền YouTube"

mgr = Manager()
app = create_app(mgr)


def main():
    for stream in (sys.stdout, sys.stderr):  # console Windows cũ không in được tiếng Việt; pythonw thì không có
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--browser", action="store_true", help="mở bằng trình duyệt thay vì cửa sổ riêng")
    parser.add_argument("--no-window", action="store_true", help="chỉ chạy máy chủ, không mở giao diện")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    port = args.port or int(mgr.cfg.get("port", 5015))
    url = f"http://127.0.0.1:{port}/"
    server = threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False),
        daemon=True, name="web")
    server.start()
    time.sleep(0.8)
    if not server.is_alive():
        sys.exit(f"Không mở được cổng {port}. Có thể tool đang chạy sẵn (trong Tool Manager?) ở {url}")
    print(f"{TITLE} đang chạy tại {url}")

    try:
        if args.no_window:
            while True:
                time.sleep(3600)
        elif args.browser:
            webbrowser.open(url)
            while True:
                time.sleep(3600)
        else:
            try:
                import webview
                webview.create_window(TITLE, url, width=1360, height=880, min_size=(980, 640))
                webview.start()
            except Exception as e:  # noqa: BLE001 - thiếu pywebview / WebView2 thì quay về trình duyệt
                print(f"Không mở được cửa sổ riêng ({type(e).__name__}), chuyển sang trình duyệt.")
                webbrowser.open(url)
                while True:
                    time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        print("Đang dừng theo dõi và lưu trạng thái...")
        mgr.shutdown()


if __name__ == "__main__":
    main()
