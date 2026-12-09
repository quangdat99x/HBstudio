"""Điều phối một lượt chạy: nhiều profile, song song có giới hạn, dừng được, mỗi profile độc lập."""
from __future__ import annotations

import csv
import random
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from tasks import TaskContext, clean_params, load_tasks

from . import config
from .browser import open_profile
from .gpm_api import GpmClient, GpmError, ProxyCheckFailed
from .human import Cancelled, Human
from .logger import for_profile, get_logger
from .saver import launch_args
from .webshare import ProxyDead, ProxyError, ProxySlow, replace_proxy
from .window import launch_arg as window_arg


class RunManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._stagger = threading.Lock()
        self._first = True
        self._thread: threading.Thread | None = None
        self.run: dict | None = None
        self.listeners: list = []   # hàm (event, data): run_started | job_finished | run_finished

    def _emit(self, event: str, data: dict) -> None:
        for fn in self.listeners:
            try:
                fn(event, data)
            except Exception as e:
                get_logger().warning(f"Listener lỗi: {e}")

    # ------------------------------------------------------------------ API
    @property
    def busy(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, jobs: list[dict], dry_run: bool, concurrency: int | None = None) -> dict:
        """jobs: [{profile_id, profile_name, task, params}]"""
        with self._lock:
            if self.busy:
                raise RuntimeError("Đang có một lượt chạy khác")
            cfg = config.load()
            tasks = load_tasks()
            conc = max(1, min(int(concurrency or cfg["run"]["concurrency"]), 10))
            prepared = []
            for j in jobs:
                spec = tasks.get(j["task"])
                if not spec:
                    raise ValueError(f"Không có tác vụ '{j['task']}'")
                prepared.append({
                    "profile_id": j["profile_id"], "profile_name": j.get("profile_name") or j["profile_id"][:8],
                    "task": spec.name, "params": clean_params(spec, j.get("params")),
                    "status": "queued", "step": "Đang chờ", "done": 0, "total": 0,
                    "started_at": None, "finished_at": None, "error": "", "result": None,
                })
            if not prepared:
                raise ValueError("Chưa chọn profile nào")
            for name in {j["task"] for j in prepared}:
                problem = tasks[name].precheck(cfg) if tasks[name].precheck else ""
                if problem:
                    get_logger().warning(f"Không chạy: {problem}")
                    raise ValueError(problem)
            self._cancel.clear()
            self._first = True
            self.run = {
                "id": datetime.now().strftime("%Y%m%d-%H%M%S"), "dry_run": bool(dry_run), "concurrency": conc,
                "started_at": time.time(), "finished_at": None, "jobs": prepared,
            }
            self._thread = threading.Thread(target=self._supervise, args=(cfg, tasks, conc), daemon=True)
            self._thread.start()
            return self.snapshot()

    def stop(self) -> None:
        if self.busy:
            get_logger().warning("Người dùng bấm Dừng: các profile sẽ dừng ở bước gần nhất rồi được stop")
            self._cancel.set()

    def wait(self) -> None:
        if self._thread:
            self._thread.join()

    def snapshot(self) -> dict | None:
        if not self.run:
            return None
        r = dict(self.run)
        r["jobs"] = [dict(j) for j in self.run["jobs"]]
        r["running"] = self.busy
        return r

    # ------------------------------------------------------------- nội bộ
    def _supervise(self, cfg: dict, tasks: dict, conc: int) -> None:
        log = get_logger()
        run = self.run
        log.info(f"=== Bắt đầu lượt {run['id']}: {len(run['jobs'])} profile, song song {conc}"
                 + (", CHẠY THỬ (không ghi/gửi)" if run["dry_run"] else "") + " ===")
        self._emit("run_started", run)
        gpm = GpmClient(cfg["gpm"]["api_url"])
        with ThreadPoolExecutor(max_workers=conc, thread_name_prefix="profile") as pool:
            for job in run["jobs"]:
                pool.submit(self._work, job, cfg, tasks, gpm, run["dry_run"])
        run["finished_at"] = time.time()
        c = {s: sum(1 for j in run["jobs"] if j["status"] == s) for s in ("done", "error", "cancelled")}
        log.info(f"=== Xong lượt {run['id']}: {c['done']} thành công, {c['error']} lỗi, {c['cancelled']} bị dừng ===")
        self._emit("run_finished", run)

    def _work(self, job: dict, cfg: dict, tasks: dict, gpm: GpmClient, dry_run: bool) -> None:
        log = for_profile(job["profile_name"])
        human = Human(cfg, self._cancel)
        try:
            # Giãn cách thời điểm mở các profile, không mở dồn cùng một giây
            with self._stagger:
                human.check()
                if not self._first:
                    human.pause(*cfg["run"]["stagger_seconds"])
                self._first = False
            job.update(status="running", step="Mở profile", started_at=time.time())

            def progress(step: str, done: int | None = None, total: int | None = None) -> None:
                job["step"] = step
                if done is not None:
                    job["done"] = done
                if total is not None:
                    job["total"] = total

            spec = tasks[job["task"]]
            retries = max(0, int(cfg["run"].get("proxy_retries", 2)))
            args = " ".join(a for a in (launch_args(cfg, job["profile_id"]), window_arg(cfg)) if a)
            for attempt in range(retries + 1):
                state: dict = {}
                try:
                    with open_profile(gpm, job["profile_id"], log, cfg["gpm"]["keep_open_if_already_running"], state,
                                      args, cfg) as bctx:
                        ctx = TaskContext(
                            context=bctx, human=human, cfg=cfg, log=log, params=job["params"], dry_run=dry_run,
                            profile={"id": job["profile_id"], "name": job["profile_name"]},
                            out_dir=config.OUTPUT_DIR / datetime.now().strftime("%Y-%m-%d"), progress=progress,
                        )
                        job["result"] = spec.run(ctx)
                    break
                except (ProxyCheckFailed, ProxyDead) as e:  # mọi loại đều xảy ra trước khi tác vụ gửi/ghi bất cứ gì
                    if attempt >= retries or not cfg["webshare"]["enabled"]:
                        raise
                    self._new_proxy(job, cfg, gpm, log, human, dry_run, state, e, attempt + 1, retries)
            job.update(status="done", step="Hoàn tất")
        except Cancelled:
            job.update(status="cancelled", step="Đã dừng")
            log.warning("Đã dừng theo yêu cầu")
        except Exception as e:  # một profile lỗi không làm hỏng các profile khác
            msg = str(e).splitlines()[0][:300] if str(e) else type(e).__name__
            job.update(status="error", step="Lỗi", error=msg)
            log.error(f"Lỗi: {msg}")
            get_logger().debug(traceback.format_exc())
        finally:
            job["finished_at"] = time.time()
            self._emit("job_finished", job)


    @staticmethod
    def _new_proxy(job, cfg, gpm, log, human, dry_run, state, cause, n=1, total=1) -> None:
        """Thay proxy rồi để vòng lặp chạy lại profile. Không thay được thì ném lỗi kèm lý do."""
        if dry_run:
            raise RuntimeError(f"{cause}. Đang chạy thử nên không đổi proxy")
        if state.get("opened_by_user"):
            raise RuntimeError(f"{cause}. Profile đang mở sẵn nên không đổi proxy")
        job["step"] = f"Tìm proxy Webshare thay thế (lần {n}/{total})"
        log.warning(f"{cause} -> đổi proxy và chạy lại (lần {n}/{total})")
        try:
            new = replace_proxy(gpm, cfg, {"id": job["profile_id"], "name": job["profile_name"]}, log, human.check,
                                slow=isinstance(cause, ProxySlow))
        except (ProxyError, GpmError) as e:
            raise RuntimeError(f"Proxy lỗi, chưa thay được: {e}") from None
        job["proxy_changed"] = new
        job["step"] = "Mở lại profile với proxy mới"


# ---------------------------------------------------------------- jobs.csv
FIXED = ["profile", "task", "bat"]


def read_jobs(path=None) -> list[dict]:
    """Đọc config/jobs.csv: mỗi dòng một profile (tên hoặc id), tác vụ, bật/tắt và các cột tham số."""
    path = path or config.JOBS_PATH
    if not path.exists():
        return []
    out = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            prof = (row.get("profile") or "").strip()
            if not prof:
                continue
            out.append({
                "profile": prof, "task": (row.get("task") or "news_digest").strip(),
                "enabled": (row.get("bat") or "1").strip().lower() not in ("0", "", "no", "false", "tat", "tắt"),
                "params": {k: v.strip() for k, v in row.items() if k and k not in FIXED and v and v.strip()},
            })
    return out


def write_jobs(jobs: list[dict], path=None) -> None:
    path = path or config.JOBS_PATH
    path.parent.mkdir(exist_ok=True)
    keys: list[str] = []
    for j in jobs:
        for k in j.get("params", {}):
            if k not in keys:
                keys.append(k)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(FIXED + keys)
        for j in jobs:
            w.writerow([j["profile"], j["task"], "1" if j.get("enabled", True) else "0"]
                       + [j.get("params", {}).get(k, "") for k in keys])


def resolve_jobs(jobs: list[dict], profiles: list[dict]) -> tuple[list[dict], list[str]]:
    """Đổi tên/id profile trong jobs.csv thành job chạy được. Trả về (jobs, danh sách cảnh báo)."""
    by_id = {p["id"]: p for p in profiles}
    by_name = {p["name"].lower(): p for p in profiles}
    out, warns = [], []
    for j in jobs:
        if not j["enabled"]:
            continue
        p = by_id.get(j["profile"]) or by_name.get(j["profile"].lower())
        if not p:
            warns.append(f"Không tìm thấy profile '{j['profile']}' trong GPM Login")
            continue
        out.append({"profile_id": p["id"], "profile_name": p["name"], "task": j["task"], "params": j["params"]})
    return out, warns
