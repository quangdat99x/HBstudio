"""Điều khiển tool và nhận thông báo qua Telegram (Bot API, long polling, không cần mở cổng mạng).

Chỉ các chat id khai trong settings (telegram.chat_ids) mới ra lệnh được và mới nhận thông báo.
Người lạ nhắn bot chỉ nhận lại chat id của chính họ để chủ tool thêm vào Cài đặt nếu muốn.

Lệnh:
  /status                      lượt chạy hiện tại
  /tasks                       danh sách tác vụ
  /run                         chạy mọi dòng đang bật trong jobs.csv
  /run <tác vụ>                chạy tác vụ đó trên các profile trong jobs.csv
  /run <tác vụ> A, B           chạy trên các profile tên A và B (tham số mặc định)
  /dryrun ...                  như /run nhưng chạy thử, không ghi/gửi
  /stop                        dừng lượt đang chạy
"""
from __future__ import annotations

import threading
import time

import requests

from tasks import load_tasks

from . import config
from .gpm_api import GpmClient, GpmError
from .logger import get_logger
from .runner import RunManager, read_jobs, resolve_jobs

HELP = (
    "Lệnh điều khiển GPM Bot:\n"
    "/status - lượt chạy hiện tại\n"
    "/tasks - danh sách tác vụ\n"
    "/run - chạy các dòng đang bật trong jobs.csv\n"
    "/run <tác vụ> - chạy tác vụ đó trên các profile trong jobs.csv\n"
    "/run <tác vụ> A, B - chạy trên profile tên A và B\n"
    "/dryrun ... - như /run nhưng chạy thử, không ghi/gửi\n"
    "/stop - dừng lượt đang chạy"
)
STATUS = {"queued": "chờ", "running": "đang chạy", "done": "xong", "error": "LỖI", "cancelled": "đã dừng"}


def _job_line(j: dict) -> str:
    r = j.get("result") or {}
    tail = j["error"] if j["status"] == "error" else (r.get("summary") or j["step"])
    line = f"{j['profile_name']}: {STATUS[j['status']]} - {tail}"
    if j.get("proxy_changed"):
        line += f"\nĐã đổi proxy sang {j['proxy_changed']}"
    if r.get("sheet_url"):
        line += f"\n{r['sheet_url']}"
    return line


class TelegramBot:
    def __init__(self, manager: RunManager, poll: bool = True):
        self.manager = manager
        self.poll = poll         # False: chỉ gửi thông báo, không nhận lệnh (dùng cho run.py)
        self.log = get_logger()
        self.http = requests.Session()
        self._cfg: dict = {}
        self._gen = 0            # tăng mỗi lần đổi cấu hình để vòng lặp cũ tự thoát
        self._lock = threading.Lock()
        manager.listeners.append(self.on_event)

    # ------------------------------------------------------------ cấu hình
    @property
    def active(self) -> bool:
        return bool(self._cfg.get("enabled") and self._cfg.get("bot_token"))

    def _chats(self) -> list[str]:
        return [str(c).strip() for c in self._cfg.get("chat_ids") or [] if str(c).strip()]

    def configure(self, cfg: dict) -> None:
        """Nạp cấu hình mới; bật/tắt vòng nhận lệnh cho khớp."""
        with self._lock:
            new = dict(cfg.get("telegram") or {})
            # receive_commands: tắt khi bot dùng chung với tool khác (hai nơi cùng getUpdates sẽ giành tin của nhau)
            keys = ("enabled", "bot_token", "api_base", "receive_commands")
            changed = any(new.get(k) != self._cfg.get(k) for k in keys)
            self._cfg = new
            if not changed:
                return
            self._gen += 1
            if self.active and self.poll and new.get("receive_commands", True):
                threading.Thread(target=self._poll, args=(self._gen,), daemon=True, name="telegram").start()
                self.log.info("Telegram: đã bật nhận lệnh")

    # ------------------------------------------------------------ gọi API
    def _call(self, method: str, _http_timeout: float = 15, **params) -> dict:
        url = f"{self._cfg.get('api_base', 'https://api.telegram.org').rstrip('/')}/bot{self._cfg['bot_token']}/{method}"
        r = self.http.post(url, json=params, timeout=_http_timeout)
        d = r.json()
        if not d.get("ok"):
            raise RuntimeError(d.get("description") or f"HTTP {r.status_code}")
        return d

    def send(self, text: str, chat_id: str | None = None) -> None:
        if not self.active:
            return
        for cid in ([chat_id] if chat_id else self._chats()):
            try:
                self._call("sendMessage", chat_id=cid, text=text[:4000], disable_web_page_preview=True)
            except Exception as e:  # lỗi Telegram không được làm hỏng lượt chạy
                self.log.warning(f"Telegram: không gửi được tin ({str(e)[:100]})")

    def test(self) -> str:
        """Dùng cho nút 'Kiểm tra Telegram' trên giao diện."""
        if not self._cfg.get("bot_token"):
            raise RuntimeError("Chưa nhập bot token")
        me = self._call("getMe")["result"]
        if not self._chats():
            raise RuntimeError(f"Bot @{me.get('username')} hoạt động nhưng chưa có chat id. "
                               "Nhắn /start cho bot, bot sẽ trả lại chat id của bạn")
        for cid in self._chats():
            self._call("sendMessage", chat_id=cid, text="GPM Bot: kết nối Telegram thành công.")
        return me.get("username", "")

    # ------------------------------------------------------------ nhận lệnh
    def _poll(self, gen: int) -> None:
        offset = None
        try:  # bỏ qua các lệnh cũ gửi lúc tool đang tắt, tránh tự chạy lại khi vừa mở tool
            old = self._call("getUpdates", offset=-1)["result"]
            if old:
                offset = old[-1]["update_id"] + 1
        except Exception:
            pass
        while gen == self._gen and self.active:
            try:
                params = {"timeout": 25}
                if offset is not None:
                    params["offset"] = offset
                for up in self._call("getUpdates", _http_timeout=40, **params)["result"]:
                    offset = up["update_id"] + 1
                    msg = up.get("message") or {}
                    if msg.get("text") and gen == self._gen:
                        self._handle(str(msg["chat"]["id"]), msg["text"].strip())
            except Exception as e:
                self.log.debug(f"Telegram poll lỗi: {e}")
                time.sleep(5)

    def _handle(self, chat: str, text: str) -> None:
        if chat not in self._chats():
            self.send(f"Chat id của bạn là {chat}. Bạn chưa được cấp quyền điều khiển tool này.", chat)
            return
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        self.log.info(f"Telegram: nhận lệnh {cmd} {arg}".rstrip())
        try:
            if cmd in ("/start", "/help"):
                reply = HELP
            elif cmd == "/status":
                reply = self._status()
            elif cmd == "/tasks":
                reply = "\n".join(f"{t.name} - {t.label}" for t in load_tasks().values())
            elif cmd == "/stop":
                reply = "Đang dừng lượt chạy." if self.manager.busy else "Không có lượt nào đang chạy."
                self.manager.stop()
            elif cmd in ("/run", "/dryrun"):
                reply = self._run(arg.strip(), dry=cmd == "/dryrun")
            else:
                reply = "Không hiểu lệnh.\n\n" + HELP
        except Exception as e:
            reply = f"Lỗi: {str(e)[:300]}"
        if reply:
            self.send(reply, chat)

    def _status(self) -> str:
        run = self.manager.snapshot()
        if not run:
            return "Chưa có lượt chạy nào từ khi mở tool."
        head = ("Đang chạy" if run["running"] else "Đã xong") + f" lượt {run['id']}" + (" (chạy thử)" if run["dry_run"] else "")
        return head + "\n" + "\n".join(_job_line(j) for j in run["jobs"])

    def _run(self, arg: str, dry: bool) -> str:
        if self.manager.busy:
            return "Đang có một lượt chạy khác. Gửi /status để xem hoặc /stop để dừng."
        cfg = config.load()
        tasks = load_tasks()
        task, _, names = arg.partition(" ")
        if task and task not in tasks:
            return f"Không có tác vụ '{task}'. Gửi /tasks để xem danh sách."
        try:
            profiles = GpmClient(cfg["gpm"]["api_url"], timeout=15).list_profiles()
        except GpmError as e:
            return str(e)
        rows = read_jobs()
        if names.strip():      # /run <tác vụ> A, B
            rows = [{"profile": n.strip(), "task": task, "enabled": True, "params": {}}
                    for n in names.split(",") if n.strip()]
        elif task:             # /run <tác vụ>: lấy danh sách profile trong jobs.csv
            seen, picked = set(), []
            for r in rows:
                if r["enabled"] and r["profile"].lower() not in seen:
                    seen.add(r["profile"].lower())
                    picked.append({"profile": r["profile"], "task": task, "enabled": True,
                                   "params": r["params"] if r["task"] == task else {}})
            rows = picked
        if not rows:
            return "Chưa có danh sách profile. Bấm 'Lưu vào jobs.csv' trên giao diện, hoặc gửi /run <tác vụ> <tên profile>."
        jobs, warns = resolve_jobs(rows, profiles)
        if not jobs:
            return "Không có profile hợp lệ để chạy.\n" + "\n".join(warns)
        self.manager.start(jobs, dry)   # thông báo bắt đầu/kết thúc đi qua on_event
        return "\n".join(warns)

    # ------------------------------------------------------------ thông báo
    def on_event(self, event: str, data: dict) -> None:
        if not self.active:
            return
        if event == "run_started":
            kinds = ", ".join(sorted({j["task"] for j in data["jobs"]}))
            self.send(f"Bắt đầu lượt {data['id']}" + (" (chạy thử)" if data["dry_run"] else "")
                      + f": {len(data['jobs'])} profile, tác vụ {kinds}")
        elif event == "job_finished":
            if self._cfg.get("notify_each_profile", True) or data["status"] == "error":
                self.send(_job_line(data))
        elif event == "run_finished":
            c = {s: sum(1 for j in data["jobs"] if j["status"] == s) for s in ("done", "error", "cancelled")}
            mins = (data["finished_at"] - data["started_at"]) / 60
            self.send(f"Xong lượt {data['id']} sau {mins:.1f} phút: {c['done']} thành công, "
                      f"{c['error']} lỗi, {c['cancelled']} bị dừng")
