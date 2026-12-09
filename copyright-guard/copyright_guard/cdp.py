"""Kết nối tối thiểu tới một tab của profile qua cổng DevTools.

Cố ý KHÔNG dùng Playwright: Playwright ép trang sang chế độ sáng (prefers-color-scheme: light)
và bật thêm các kênh giám sát mỗi lần kết nối, làm Studio đổi giao diện và tải lại trang.
Lớp này chỉ gửi đúng ba loại lệnh: đọc trang (Runtime.evaluate, không bật Runtime domain),
sự kiện chuột/phím (Input.*), và điều hướng (Page.navigate / Page.reload).
"""
import base64
import json
import time

import requests
from websockets.sync.client import connect as ws_connect

# Hàm tiện ích có sẵn trong mọi đoạn JS chạy qua Tab.evaluate.
PRELUDE = """
const vis = e => !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
const all = (sel, root) => [...(root || document).querySelectorAll(sel)].filter(vis);
const one = (sel, root) => all(sel, root)[0] || null;
const txt = e => e ? e.innerText.replace(/\\s+/g, ' ').trim() : '';
"""


class CdpError(Exception):
    pass


class Tab:
    def __init__(self, ws_url):
        try:
            self.ws = ws_connect(ws_url, max_size=None, open_timeout=20)
        except Exception as e:  # noqa: BLE001
            raise CdpError(f"Không kết nối được tab của profile: {type(e).__name__}") from e
        self._id = 0

    def close(self):
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass

    def send(self, method, params=None, timeout=60):
        self._id += 1
        mid = self._id
        try:
            self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            deadline = time.time() + timeout
            while True:
                left = deadline - time.time()
                if left <= 0:
                    raise CdpError(f"Trình duyệt không trả lời lệnh {method}.")
                msg = json.loads(self.ws.recv(timeout=left))
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise CdpError(f"{method}: {msg['error'].get('message')}")
                    return msg.get("result", {})
        except CdpError:
            raise
        except TimeoutError:
            raise CdpError(f"Trình duyệt không trả lời lệnh {method}.") from None
        except Exception as e:  # noqa: BLE001 - mất kết nối, profile bị đóng...
            raise CdpError(f"Mất kết nối với profile ({type(e).__name__}).") from e

    # ---------- đọc trang ----------
    def evaluate(self, fn, arg=None):
        """Chạy `fn` (mã nguồn một hàm JS nhận 1 tham số) trong trang, trả về giá trị JSON."""
        expr = f"(() => {{ {PRELUDE} return ({fn})({json.dumps(arg)}); }})()"
        res = self.send("Runtime.evaluate", {"expression": expr, "returnByValue": True})
        if "exceptionDetails" in res:
            d = res["exceptionDetails"]
            raise CdpError("Lỗi khi đọc trang: " + str((d.get("exception") or {}).get("description") or d.get("text"))[:200])
        return res.get("result", {}).get("value")

    def wait_for(self, fn, arg=None, timeout=30, poll=0.35):
        """Hỏi lại `fn` tới khi nó trả về giá trị đúng. Lỗi tạm thời lúc trang đang chuyển thì bỏ qua."""
        deadline = time.time() + timeout
        while True:
            try:
                val = self.evaluate(fn, arg)
                if val:
                    return val
            except CdpError as e:
                if "Mất kết nối" in str(e):
                    raise
            if time.time() >= deadline:
                return None
            time.sleep(poll)

    def url(self):
        return self.evaluate("() => location.href") or ""

    # ---------- chuột & phím ----------
    def mouse(self, kind, x, y, **extra):
        self.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, **extra})

    def key(self, key, code, vk):
        base = {"key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}
        self.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", **base})
        time.sleep(0.07)
        self.send("Input.dispatchKeyEvent", {"type": "keyUp", **base})

    # ---------- điều hướng ----------
    def navigate(self, url):
        res = self.send("Page.navigate", {"url": url}, timeout=90)
        if res.get("errorText"):
            raise CdpError(f"Không tải được trang (mạng hoặc proxy của profile): {res['errorText']}")

    def reload(self):
        self.send("Page.reload", timeout=90)

    def bring_to_front(self):
        self.send("Page.bringToFront")

    def screenshot(self, path):
        data = self.send("Page.captureScreenshot", {"format": "png"}).get("data")
        if data:
            with open(path, "wb") as f:
                f.write(base64.b64decode(data))


def open_tab(port, prefer="studio.youtube.com"):
    """Chọn tab Studio đang mở; không có thì dùng tab trống sẵn có, cuối cùng mới mở tab mới."""
    base = f"http://127.0.0.1:{port}"
    try:
        targets = [t for t in requests.get(f"{base}/json/list", timeout=10).json() if t.get("type") == "page"]
    except (requests.RequestException, ValueError) as e:
        raise CdpError("Không đọc được danh sách tab của profile.") from e
    pick = next((t for t in targets if prefer in t.get("url", "")), None)
    if not pick:
        pick = next((t for t in targets if t.get("url", "").startswith(("chrome://new-tab-page", "about:blank"))), None)
    if not pick:
        try:
            pick = requests.put(f"{base}/json/new?about:blank", timeout=10).json()
        except (requests.RequestException, ValueError) as e:
            raise CdpError("Không mở được tab mới trong profile.") from e
    return Tab(pick["webSocketDebuggerUrl"])
