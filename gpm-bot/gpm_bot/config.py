"""Đọc/ghi cấu hình. Mọi giá trị mặc định nằm ở DEFAULTS; settings.yaml chỉ cần ghi phần khác mặc định."""
from __future__ import annotations

import copy
import threading
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
SETTINGS_PATH = CONFIG_DIR / "settings.yaml"
JOBS_PATH = CONFIG_DIR / "jobs.csv"
OUTPUT_DIR = ROOT / "output"
LOG_DIR = ROOT / "logs"

DEFAULTS: dict = {
    "gpm": {
        "api_url": "http://127.0.0.1:9495",
        # Profile đang được mở sẵn (do người dùng mở tay) thì chạy xong KHÔNG tắt.
        "keep_open_if_already_running": True,
    },
    "run": {
        "concurrency": 2,            # số profile chạy cùng lúc
        "stagger_seconds": [2, 6],   # nghỉ ngẫu nhiên trước khi mở profile kế tiếp
        "proxy_retries": 2,          # proxy chết/quá chậm: đổi proxy Webshare rồi chạy lại tối đa bấy nhiêu lần
    },
    "human": {
        "read_seconds": [10, 20],    # tổng thời gian ở lại mỗi bài
        "scroll_times": 4,
        "scroll_pixels": [300, 700],
        "scroll_pause": [3, 5],
        "between_articles": [2, 4],
        "typing_delay_ms": [30, 120],
    },
    "ai": {
        "provider": "claude_cli",    # claude_cli | anthropic | openai | none
        "anthropic": {"api_key": "", "model": "claude-opus-5-5"},
        # Claude Code CLI: dùng tài khoản Claude đang đăng nhập trên máy, không cần API key.
        # path trống = tự tìm; model trống = model mặc định của tài khoản (hoặc haiku / sonnet / opus).
        "claude_cli": {"path": "", "model": ""},
        "openai": {"api_key": "", "model": "gpt-5-mini"},
    },
    "sheets": {
        "mode": "browser",           # browser = Cách A (trong profile) | api = Cách B (gspread)
        "service_account_file": "config/service_account.json",
        "share_with": "",            # (Cách B) email được share file sau khi tạo
        "column_widths": {"D": 300, "E": 500, "F": 220},
    },
    "news_digest": {
        "paywall_sources": [
            "WSJ", "The Wall Street Journal", "Financial Times", "The Economist",
            "The New York Times", "Bloomberg",
        ],
        "dedupe_similar_titles": True,
        "max_chars": 6000,
    },
    "gmail": {
        # Pool địa chỉ: mọi thao tác gửi / đọc / trả lời / đánh sao chỉ diễn ra giữa các địa chỉ này.
        "pool": [],
        "content_mode": "auto",      # auto = AI nếu có key, không thì dùng mẫu | template | ai
        "language": "English",       # ngôn ngữ AI dùng khi viết thư
        "allow_self": False,         # cho phép gửi cho chính mình (chỉ để thử nghiệm)
        "subjects": [
            "Quick question", "Following up", "Thoughts on this?", "Catching up",
            "About next week", "Small update", "Checking in", "One more thing",
        ],
        "bodies": [
            "Hi,\n\nHope your week is going well. Do you have a few minutes sometime this week to talk? Nothing urgent, just want to sync up.\n\nThanks!",
            "Hey,\n\nJust a quick note to say I got your last message. I will look into it and get back to you in a day or two.\n\nTalk soon.",
            "Hi there,\n\nI was thinking about what we discussed earlier. I think the plan makes sense, but let me know if anything changed on your side.\n\nBest,",
            "Hello,\n\nSorry for the slow reply, things have been busy here. How is everything going with you?\n\nCheers",
            "Hi,\n\nSharing a small update: everything is on track so far. I will send more details once I have them.\n\nHave a good one.",
        ],
        "replies": [
            "Thanks for letting me know! Sounds good to me.",
            "Got it, thank you. I will get back to you soon.",
            "Sure, that works for me. Talk soon!",
            "Thanks for the update, really appreciate it.",
            "No worries at all. Let's catch up later this week.",
            "Okay, noted. Thanks!",
        ],
    },
    "telegram": {
        "enabled": False,
        "bot_token": "",
        "chat_ids": [],              # chỉ các chat id này được điều khiển tool và nhận thông báo
        "receive_commands": True,    # False = chỉ gửi thông báo (bot dùng chung với tool khác)
        "notify_each_profile": True, # báo kết quả từng profile; tắt thì chỉ báo khi cả lượt xong
        "api_base": "https://api.telegram.org",
    },
    "webshare": {
        "enabled": False,            # tự thay proxy chết bằng proxy Webshare
        "api_key": "",
        "mode": "backbone",          # backbone = residential | direct = datacenter / ISP
        "country": "VN",             # dùng khi proxy cũ không ghi nước; proxy dạng user-VN-123 thì giữ đúng nước đó
        "plan_id": "",               # để trống = gói mặc định của tài khoản
        "api_base": "https://proxy.webshare.io",
        "max_latency_ms": 2500,      # proxy thay thế phải phản hồi nhanh hơn mức này (tránh lấy phải proxy chậm)
    },
    "data_saver": {
        "persist_cache": True,       # giữ cache Chrome của từng profile trong thư mục cache/
        "cache_mb": 150,             # giới hạn cache mỗi profile
        "block_news_media": True,    # chặn ảnh/font/video/quảng cáo khi đọc báo (không áp dụng Gmail, Sheets)
    },
    "window": {
        "enabled": True,             # đưa cửa sổ trình duyệt do tool mở sang màn hình phụ
        "monitor": "left",           # left = màn hình phụ bên trái | right | primary
        "maximize": True,            # phóng to kín màn hình đó
    },
    "ui": {"host": "127.0.0.1", "port": 8765},
}

_lock = threading.Lock()


def _merge(base: dict, extra: dict) -> dict:
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    with _lock:
        if SETTINGS_PATH.exists():
            _merge(cfg, yaml.safe_load(SETTINGS_PATH.read_text(encoding="utf-8")) or {})
    return cfg


def save(cfg: dict) -> None:
    CONFIG_DIR.mkdir(exist_ok=True)
    with _lock:
        SETTINGS_PATH.write_text(
            yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )


def update(patch: dict) -> dict:
    cfg = load()
    _merge(cfg, patch)
    save(cfg)
    return cfg
