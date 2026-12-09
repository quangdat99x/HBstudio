"""Đọc/ghi cấu hình và trạng thái lưu lại giữa các lần chạy.

Cả hai là của riêng từng máy, không đi qua Git: `config.local.json` (có token Telegram, khớp `*.local.json`
trong .gitignore) và `data/` (trạng thái theo dõi, ảnh chụp lỗi).
"""
import copy
import json
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.local.json"
DATA_DIR = ROOT / "data"
STATE_PATH = DATA_DIR / "state.json"
DEBUG_DIR = DATA_DIR / "debug"

DEFAULTS = {
    "gpm_api": "http://127.0.0.1:9495",
    "port": 5015,  # cổng khi chạy riêng; trong Tool Manager thì Tool Manager đặt (cũng 5015)
    "telegram": {"bot_token": "", "chat_id": ""},
    "interval_minutes": 5,
    # Tự cắt đoạn bị nhận bản quyền. Tắt đi thì tool chỉ báo, không đụng vào video.
    "auto_trim": True,
    # Chạy thử: đi tới hộp thoại cắt rồi bấm Hủy, không lưu thay đổi nào.
    "dry_run": False,
    "max_parallel": 2,
    # Khi dừng theo dõi, đóng những profile do tool tự mở.
    "close_profile_when_stopped": True,
    # Quá số giờ này mà YouTube chưa xử lý xong một lần cắt thì báo.
    "processing_alert_hours": 6,
}

_lock = threading.RLock()


def _merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config():
    with _lock:
        data = {}
        if CONFIG_PATH.exists():
            try:
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                data = {}
        cfg = _merge(DEFAULTS, data)
        if not CONFIG_PATH.exists():
            save_config(cfg)
        return cfg


def save_config(cfg):
    with _lock:
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def load_state():
    with _lock:
        if STATE_PATH.exists():
            try:
                return json.loads(STATE_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return {"profiles": {}, "events": []}


def save_state(state):
    with _lock:
        DATA_DIR.mkdir(exist_ok=True)
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        tmp.replace(STATE_PATH)
