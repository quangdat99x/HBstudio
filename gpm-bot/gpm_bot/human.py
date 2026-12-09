"""Hành vi giống người: mọi độ trễ đều ngẫu nhiên và đều dừng được khi người dùng bấm Dừng."""
from __future__ import annotations

import random
import threading
import time


class Cancelled(Exception):
    """Người dùng bấm Dừng."""


class Human:
    def __init__(self, cfg: dict, cancel: threading.Event | None = None):
        self.cfg = cfg
        self.cancel = cancel or threading.Event()
        self.rng = random.Random()

    # --- nghỉ ---
    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    def sleep(self, seconds: float) -> None:
        if self.cancel.wait(max(0.0, seconds)):
            raise Cancelled()

    def pause(self, lo: float, hi: float) -> float:
        s = self.rng.uniform(lo, hi)
        self.sleep(s)
        return s

    # --- cuộn ---
    def scroll(self, page, pixels: float) -> None:
        """Cuộn bằng bánh xe chuột, chia thành nhiều nấc nhỏ không đều."""
        left = pixels
        while left > 1:
            step = min(left, self.rng.uniform(60, 140))
            page.mouse.wheel(0, step)
            left -= step
            self.sleep(self.rng.uniform(0.02, 0.09))

    def glance(self, page) -> None:
        """Cuộn nhẹ một hai lần sau khi trang tải xong."""
        for _ in range(self.rng.randint(1, 2)):
            self.pause(0.8, 1.8)
            self.scroll(page, self.rng.uniform(150, 420))

    def read_article(self, page) -> float:
        """Ở lại bài 10–20 giây, cuộn 4 lần (300–700px), nghỉ 3–5 giây giữa các lần.

        Trả về số giây thực tế đã ở lại (luôn >= cận dưới).
        """
        h = self.cfg["human"]
        lo, hi = h["read_seconds"]
        p_lo, p_hi = h["scroll_pause"]
        times = int(h["scroll_times"])
        t0 = time.monotonic()
        target = self.rng.uniform(lo + 0.5, hi - 0.5)
        try:  # đưa chuột vào vùng nội dung để bánh xe cuộn đúng trang
            vp = page.viewport_size or {"width": 1200, "height": 700}
            page.mouse.move(vp["width"] * self.rng.uniform(0.3, 0.6),
                            vp["height"] * self.rng.uniform(0.35, 0.65),
                            steps=self.rng.randint(6, 14))
        except Exception:
            pass
        self.pause(0.8, 1.6)
        for i in range(times):
            self.scroll(page, self.rng.uniform(*h["scroll_pixels"]))
            if i < times - 1:
                gap = self.rng.uniform(p_lo, p_hi)
                # không để tổng thời gian vượt cận trên: chừa chỗ cho các lần nghỉ còn lại
                room = (hi - 1.0) - (time.monotonic() - t0) - (times - 2 - i) * p_lo
                self.sleep(max(1.0, min(gap, room)))
        rest = target - (time.monotonic() - t0)
        if rest > 0:
            self.sleep(rest)
        short = lo - (time.monotonic() - t0)
        if short > 0:
            self.sleep(short + 0.2)
        return time.monotonic() - t0

    def chance(self, percent: float) -> bool:
        return self.rng.uniform(0, 100) < percent

    # --- gõ ---
    def type_text(self, page, text: str) -> None:
        lo, hi = self.cfg["human"]["typing_delay_ms"]
        for ch in text:
            self.check()
            if ch == "\n":
                page.keyboard.press("Enter")
            else:
                page.keyboard.type(ch)
            time.sleep(self.rng.uniform(lo, hi) / 1000)
