"""Chạy hàng loạt theo config/jobs.csv, không cần giao diện.

  python run.py                 chạy mọi dòng đang bật trong config/jobs.csv
  python run.py --dry-run       chạy đủ các bước đọc, KHÔNG ghi/gửi/đăng/xóa
  python run.py --threads 3     số profile chạy cùng lúc (mặc định lấy trong settings.yaml)
  python run.py --real          cho phép tác vụ có hậu quả thật (gửi mail, đăng bài...) chạy thật
"""
import argparse
import sys
from pathlib import Path

from gpm_bot import config
from gpm_bot.gpm_api import GpmClient, GpmError
from gpm_bot.logger import get_logger
from gpm_bot.runner import RunManager, read_jobs, resolve_jobs
from gpm_bot.telegram import TelegramBot
from tasks import load_tasks


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Chạy tác vụ trên các profile GPM Login theo jobs.csv")
    ap.add_argument("--jobs", default=str(config.JOBS_PATH), help="đường dẫn file jobs (.csv)")
    ap.add_argument("--dry-run", action="store_true", help="không thực hiện thao tác ghi/gửi/đăng/xóa")
    ap.add_argument("--real", action="store_true", help="chạy thật cả tác vụ mặc định là chạy thử")
    ap.add_argument("--threads", type=int, help="số profile chạy cùng lúc")
    a = ap.parse_args()

    log = get_logger()
    cfg = config.load()
    rows = read_jobs(Path(a.jobs))
    if not rows:
        log.error(f"Không có job nào trong {a.jobs}. Tạo file này bằng giao diện (nút 'Lưu vào jobs.csv') "
                  "hoặc chép từ config/jobs.example.csv")
        return 1
    try:
        profiles = GpmClient(cfg["gpm"]["api_url"], timeout=15).list_profiles()
    except GpmError as e:
        log.error(str(e))
        return 1
    jobs, warns = resolve_jobs(rows, profiles)
    for w in warns:
        log.warning(w)
    if not jobs:
        log.error("Không có job hợp lệ nào để chạy")
        return 1

    tasks = load_tasks()
    risky = sorted({j["task"] for j in jobs if j["task"] in tasks and tasks[j["task"]].default_dry_run})
    dry = a.dry_run
    if risky and not a.real and not dry:
        dry = True
        log.warning(f"Tác vụ có hậu quả thật ({', '.join(risky)}) nên lượt này tự chuyển sang CHẠY THỬ. "
                    "Thêm --real để chạy thật.")

    mgr = RunManager()
    TelegramBot(mgr, poll=False).configure(cfg)   # chỉ gửi thông báo; nhận lệnh Telegram cần mở giao diện
    try:
        mgr.start(jobs, dry, a.threads)
    except ValueError as e:
        log.error(str(e))
        return 1
    try:
        mgr.wait()
    except KeyboardInterrupt:
        mgr.stop()
        mgr.wait()
    snap = mgr.snapshot()
    for j in snap["jobs"]:
        r = j["result"] or {}
        extra = r.get("sheet_url") or r.get("summary") or j["error"]
        print(f"  {j['status']:<10} {j['profile_name']:<20} {extra}")
    return 0 if all(j["status"] == "done" for j in snap["jobs"]) else 1


if __name__ == "__main__":
    sys.exit(main())
