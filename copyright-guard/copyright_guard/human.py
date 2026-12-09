"""Thao tác chuột theo nhịp của người thật, gửi qua kết nối tối thiểu trong cdp.py.

Mọi cú bấm trong tool đều đi qua lớp này: con trỏ di theo đường cong với tốc độ thay đổi,
dừng một nhịp trên nút rồi mới nhấn, giữ chuột một khoảng ngắn, và nghỉ ngẫu nhiên giữa các bước.
Không có cú bấm nào được gửi thẳng vào phần tử bằng JavaScript.

"finder" là mã nguồn một hàm JS `(arg) => Element|null`, được dùng các hàm trong cdp.PRELUDE.
"""
import math
import random
import time

_RECT_JS = """(a) => {
  const el = (%s)(a);
  if (!el || !vis(el)) return null;
  const r = el.getBoundingClientRect();
  return {x: r.x, y: r.y, w: r.width, h: r.height};
}"""

_HIT_JS = """(a) => {
  const el = (%s)(a.arg);
  if (!el) return false;
  let t = document.elementFromPoint(a.x, a.y);
  if (!t) return false;
  while (t.shadowRoot) {
    const d = t.shadowRoot.elementFromPoint(a.x, a.y);
    if (!d || d === t) break;
    t = d;
  }
  const up = n => n.parentNode || n.host;
  for (let n = t; n; n = up(n)) if (n === el) return true;
  for (let n = el; n; n = up(n)) if (n === t) return true;
  return false;
}"""

_SCROLL_JS = "(a) => { const el = (%s)(a); if (el) el.scrollIntoView({block: 'center'}); return !!el; }"


class HumanError(Exception):
    pass


class Human:
    def __init__(self, tab):
        self.tab = tab
        vp = self.viewport()
        self.x = random.uniform(vp["width"] * 0.35, vp["width"] * 0.65)
        self.y = random.uniform(vp["height"] * 0.35, vp["height"] * 0.65)

    # ---------- nhịp nghỉ ----------
    @staticmethod
    def pause(lo=0.4, hi=1.1):
        time.sleep(random.uniform(lo, hi))

    def think(self):
        """Khoảng dừng dài hơn, như lúc người ta đọc nội dung vừa hiện ra."""
        self.pause(1.2, 3.2)

    def viewport(self):
        return self.tab.evaluate("() => ({width: innerWidth, height: innerHeight})") or {"width": 1200, "height": 800}

    # ---------- di chuột ----------
    def move_to(self, x, y, direct=False):
        """direct=True: đi gần như thẳng, dùng khi phải giữ chuột trong vùng tooltip/menu đang mở."""
        sx, sy = self.x, self.y
        dist = math.hypot(x - sx, y - sy)
        if dist < 2:
            return
        steps = int(min(70, max(8, dist / random.uniform(9, 16))))
        spread = min(6, dist * 0.05) if direct else min(140, dist * 0.28)
        c1 = (sx + (x - sx) * 0.3 + random.uniform(-spread, spread),
              sy + (y - sy) * 0.3 + random.uniform(-spread, spread))
        c2 = (sx + (x - sx) * 0.7 + random.uniform(-spread, spread),
              sy + (y - sy) * 0.7 + random.uniform(-spread, spread))
        duration = random.uniform(0.38, 0.9) * (0.6 + dist / 900)
        for i in range(1, steps + 1):
            t = i / steps
            e = t * t * (3 - 2 * t)  # chậm ở đầu và cuối, nhanh ở giữa
            a, b, c, d = (1 - e) ** 3, 3 * (1 - e) ** 2 * e, 3 * (1 - e) * e ** 2, e ** 3
            px = a * sx + b * c1[0] + c * c2[0] + d * x
            py = a * sy + b * c1[1] + c * c2[1] + d * y
            if i < steps:
                px += random.uniform(-0.8, 0.8)
                py += random.uniform(-0.8, 0.8)
            self.tab.mouse("mouseMoved", round(px, 1), round(py, 1), button="none", buttons=0)
            time.sleep(duration / steps * random.uniform(0.55, 1.5))
        self.x, self.y = x, y

    def wheel(self, dy):
        """Cuộn trang bằng bánh xe chuột, chia thành vài nấc không đều."""
        left = dy
        while abs(left) > 4:
            notch = math.copysign(min(abs(left), random.uniform(90, 160)), left)
            self.tab.mouse("mouseWheel", round(self.x, 1), round(self.y, 1), deltaX=0, deltaY=round(notch))
            left -= notch
            time.sleep(random.uniform(0.035, 0.11))
        self.pause(0.25, 0.6)

    def rect(self, finder, arg=None):
        return self.tab.evaluate(_RECT_JS % finder, arg)

    def _box_in_view(self, finder, arg, what="nút cần bấm"):
        """Đưa phần tử vào giữa màn hình bằng cách cuộn chuột, trả về khung của nó."""
        vp = self.viewport()
        last_y = None
        for _ in range(10):
            box = self.rect(finder, arg)
            if not box or box["w"] < 1 or box["h"] < 1:
                time.sleep(0.3)
                continue
            cy = box["y"] + box["h"] / 2
            if 70 < cy < vp["height"] - 50:
                return box
            if last_y is not None and abs(cy - last_y) < 2:
                break  # cuộn chuột không làm phần tử nhúc nhích: nó nằm trong khung cuộn khác
            last_y = cy
            self.wheel(max(-650, min(650, cy - vp["height"] / 2)) * random.uniform(0.75, 1.0))
        self.tab.evaluate(_SCROLL_JS % finder, arg)
        self.pause(0.3, 0.6)
        box = self.rect(finder, arg)
        if not box:
            raise HumanError(f"Không định vị được {what} trên màn hình (nó vừa biến mất hoặc bị ẩn).")
        return box

    def _aim(self, finder, arg, what="nút cần bấm"):
        box = self._box_in_view(finder, arg, what)
        return (box["x"] + box["w"] * random.uniform(0.3, 0.7),
                box["y"] + box["h"] * random.uniform(0.3, 0.7))

    def wait_visible(self, finder, arg=None, timeout=30, what="phần tử"):
        if not self.tab.wait_for(_RECT_JS % finder, arg, timeout=timeout):
            raise HumanError(f"Chờ quá lâu mà không thấy {what}.")

    def hover(self, finder, arg=None, timeout=30, what="phần tử"):
        self.wait_visible(finder, arg, timeout, what)
        x, y = self._aim(finder, arg, what)
        self.move_to(x, y)
        self.pause(0.5, 1.0)

    def click(self, finder, arg=None, timeout=30, what="nút cần bấm", direct=False):
        """Rê chuột tới phần tử rồi nhấn. Chỉ nhấn khi điểm dưới con trỏ đúng là phần tử đó."""
        self.wait_visible(finder, arg, timeout, what)
        for _ in range(4):
            x, y = self._aim(finder, arg, what)
            self.move_to(x, y, direct=direct)
            self.pause(0.12, 0.45)
            if self.tab.evaluate(_HIT_JS % finder, {"arg": arg, "x": x, "y": y}):
                pt = {"x": round(x, 1), "y": round(y, 1), "button": "left", "clickCount": 1}
                self.tab.mouse("mousePressed", buttons=1, **pt)
                time.sleep(random.uniform(0.055, 0.14))
                self.tab.mouse("mouseReleased", buttons=0, **pt)
                self.pause(0.3, 0.8)
                return
            self.pause(0.5, 1.0)  # nút đang bị che hoặc còn chuyển động, ngắm lại
        raise HumanError(f"Không bấm được {what}: đang bị phần tử khác che.")
