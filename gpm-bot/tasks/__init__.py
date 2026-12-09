"""Danh sách tác vụ. Thêm tác vụ mới = thêm một file trong thư mục này có biến `TASK` (xem README)."""
from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass
class Param:
    key: str
    label: str
    type: str = "text"          # text | int
    default: Any = ""
    min: int | None = None
    max: int | None = None
    help: str = ""


@dataclass
class TaskSpec:
    name: str
    label: str
    description: str
    params: list[Param]
    run: Callable[["TaskContext"], dict]
    # Mô tả thao tác có hậu quả thật (ghi/gửi/đăng/xóa). Chạy thử (--dry-run) sẽ bỏ qua bước này.
    side_effect: str = ""
    # True cho tác vụ nguy hiểm (gửi mail, đăng bài, xóa...): giao diện và run.py mặc định bật chạy thử.
    default_dry_run: bool = False
    # Kiểm tra cấu hình TRƯỚC khi mở profile: trả về câu báo lỗi, hoặc chuỗi rỗng nếu chạy được.
    precheck: Callable[[dict], str] | None = None


@dataclass
class TaskContext:
    context: Any                 # BrowserContext có sẵn của profile
    human: Any                   # gpm_bot.human.Human
    cfg: dict
    log: Any
    params: dict
    dry_run: bool
    profile: dict                # {id, name, ...}
    out_dir: Path                # output/<yyyy-mm-dd>/
    progress: Callable[[str, int | None, int | None], None] = field(default=lambda *a: None)


def load_tasks() -> dict[str, TaskSpec]:
    tasks: dict[str, TaskSpec] = {}
    for m in pkgutil.iter_modules(__path__):
        if m.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{__name__}.{m.name}")
        spec = getattr(mod, "TASK", None)
        if isinstance(spec, TaskSpec):
            tasks[spec.name] = spec
    return tasks


def clean_params(spec: TaskSpec, raw: dict) -> dict:
    """Điền mặc định và ép kiểu tham số do người dùng nhập."""
    out = {}
    for p in spec.params:
        v = (raw or {}).get(p.key, p.default)
        if p.type == "int":
            try:
                v = int(v)
            except (TypeError, ValueError):
                v = int(p.default)
            if p.min is not None:
                v = max(p.min, v)
            if p.max is not None:
                v = min(p.max, v)
        else:
            v = str(v if v is not None else "").strip() or str(p.default)
        out[p.key] = v
    return out
