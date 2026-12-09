"""Log ra file logs/<ngày>.log, ra console, và giữ một bộ đệm trong RAM cho giao diện."""
from __future__ import annotations

import logging
import sys
import threading
from collections import deque
from datetime import datetime

from .config import LOG_DIR

_FMT = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S")


class MemoryHandler(logging.Handler):
    """Bộ đệm vòng để giao diện đọc log mới theo số thứ tự."""

    def __init__(self, capacity: int = 3000):
        super().__init__()
        self.buf: deque[tuple[int, str, str]] = deque(maxlen=capacity)
        self.seq = 0
        self._l = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        with self._l:
            self.seq += 1
            self.buf.append((self.seq, record.levelname, self.format(record)))

    def since(self, seq: int) -> list[dict]:
        with self._l:
            return [{"seq": s, "level": lv, "text": t} for s, lv, t in self.buf if s > seq]


memory = MemoryHandler()
memory.setFormatter(_FMT)
_ready = False


def get_logger() -> logging.Logger:
    global _ready
    log = logging.getLogger("gpm_bot")
    if not _ready:
        LOG_DIR.mkdir(exist_ok=True)
        log.setLevel(logging.DEBUG)  # file nhận cả DEBUG (traceback); console và giao diện từ INFO
        fh = logging.FileHandler(LOG_DIR / f"{datetime.now():%Y-%m-%d}.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        sh = logging.StreamHandler()
        sh.setFormatter(_FMT)
        sh.setLevel(logging.INFO)
        memory.setLevel(logging.INFO)
        handlers = [fh, memory]
        if sys.stderr is not None:  # chạy bằng pythonw (ẩn cửa sổ cmd) thì không có console
            handlers.append(sh)
        for h in handlers:
            log.addHandler(h)
        log.propagate = False
        _ready = True
    return log


class Prefixed(logging.LoggerAdapter):
    """Gắn tên profile vào đầu mỗi dòng log."""

    def process(self, msg, kwargs):
        return f"[{self.extra['who']}] {msg}", kwargs


def for_profile(name: str) -> Prefixed:
    return Prefixed(get_logger(), {"who": name})
