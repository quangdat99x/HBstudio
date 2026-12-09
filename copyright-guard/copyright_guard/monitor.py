"""Điều phối việc theo dõi: mỗi profile một luồng, quét định kỳ, cắt từng đoạn và báo Telegram."""
import random
import threading
import time

from . import cdp, config, gpm, studio, telegram
from .human import Human, HumanError
from .telegram import esc

MAX_EVENTS = 400
RETRY_UNAVAILABLE_SEC = 30 * 60
CLEAN_KEEP_SEC = 24 * 3600


def _video_link(vid, title):
    return f'<a href="https://youtu.be/{vid}">{esc(title or vid)}</a>'


class Manager:
    def __init__(self):
        self.lock = threading.RLock()
        self.cfg = config.load_config()
        saved = config.load_state()
        self.events = saved.get("events", [])[-MAX_EVENTS:]
        self.profiles_state = saved.get("profiles", {})
        # Profile đang "theo dõi" lúc tool tắt (Tool Manager dừng / khởi động lại tool, tắt máy...) thì theo dõi
        # tiếp. Profile chỉ "quét một lần" hoặc đã bấm dừng thì thôi.
        self._resume_ids = set()
        for pid, ps in self.profiles_state.items():
            if ps.get("mode") == "watch":
                self._resume_ids.add(pid)
                ps.update(status="queued", message="Chờ tiếp tục theo dõi sau khi tool khởi động lại", next_check=None)
            else:
                ps.update(mode=None, status="stopped", message="", next_check=None, opened_by_tool=False)
        self.watchers = {}
        self.sem = threading.BoundedSemaphore(max(1, int(self.cfg.get("max_parallel", 2))))
        self.gpm = gpm.GpmClient(self.cfg["gpm_api"])
        self._profiles_cache = (0, [], [])
        self.gpm_error = ""
        if self._resume_ids:
            threading.Thread(target=self._resume, daemon=True, name="resume").start()

    def _resume(self):
        """Chờ GPM Login sẵn sàng (có thể mở sau tool) rồi theo dõi tiếp các profile đã nhớ."""
        for _ in range(180):  # thử trong khoảng 30 phút
            if not self._resume_ids:
                return
            profs = self.profiles(force=True)[1]
            if profs:
                break
            time.sleep(10)
        else:
            return
        known = {p["id"] for p in profs}
        with self.lock:
            ids, self._resume_ids = list(self._resume_ids), set()
            for pid in ids:
                if pid not in known:  # profile đã bị xoá khỏi GPM
                    self.pstate(pid).update(mode=None, status="stopped", message="Không còn profile này trong GPM")
        self.start([pid for pid in ids if pid in known], "watch", resumed=True)

    # ---------- cấu hình ----------
    def settings_view(self):
        with self.lock:
            tg = self.cfg.get("telegram", {})
            return {
                "interval_minutes": self.cfg["interval_minutes"],
                "auto_trim": self.cfg["auto_trim"],
                "dry_run": self.cfg["dry_run"],
                "max_parallel": self.cfg["max_parallel"],
                "close_profile_when_stopped": self.cfg["close_profile_when_stopped"],
                "telegram_chat_id": tg.get("chat_id", ""),
                "telegram_token_set": bool(tg.get("bot_token")),
            }

    def update_settings(self, data):
        with self.lock:
            for key, cast in (("interval_minutes", int), ("max_parallel", int)):
                if key in data:
                    self.cfg[key] = max(1, min(cast(data[key]), 720 if key == "interval_minutes" else 6))
            for key in ("auto_trim", "dry_run", "close_profile_when_stopped"):
                if key in data:
                    self.cfg[key] = bool(data[key])
            tg = self.cfg.setdefault("telegram", {})
            if "telegram_chat_id" in data:
                tg["chat_id"] = str(data["telegram_chat_id"]).strip()
            if data.get("telegram_bot_token"):  # để trống = giữ token cũ
                tg["bot_token"] = str(data["telegram_bot_token"]).strip()
            config.save_config(self.cfg)

    def cfg_snapshot(self):
        with self.lock:
            return dict(self.cfg, telegram=dict(self.cfg.get("telegram", {})))

    # ---------- GPM ----------
    def profiles(self, force=False):
        ts, groups, profs = self._profiles_cache
        if force or time.time() - ts > 30:
            try:
                groups, profs = self.gpm.groups(), self.gpm.profiles()
                self._profiles_cache = (time.time(), groups, profs)
                self.gpm_error = ""
            except gpm.GpmError as e:
                self.gpm_error = str(e)
        return groups, profs

    def _profile_meta(self, pid):
        return next((p for p in self.profiles()[1] if p["id"] == pid), None)

    # ---------- trạng thái & nhật ký ----------
    def pstate(self, pid, name=""):
        with self.lock:
            ps = self.profiles_state.setdefault(pid, {"id": pid, "videos": {}})
            if name:
                ps["name"] = name
            ps.setdefault("videos", {})
            return ps

    def set_status(self, pid, status, message=""):
        with self.lock:
            self.pstate(pid).update(status=status, message=message)

    def log(self, pid, level, text):
        with self.lock:
            name = self.profiles_state.get(pid, {}).get("name", "") if pid else ""
            self.events.append({"ts": time.time(), "profile": name, "level": level, "text": text})
            del self.events[:-MAX_EVENTS]

    def notify(self, text):
        ok, err = telegram.send(self.cfg_snapshot(), text)
        if not ok:
            self.log(None, "warn", f"Chưa gửi được Telegram: {err}")
        return ok

    def persist(self):
        with self.lock:
            config.save_state({"profiles": self.profiles_state, "events": self.events})

    def view(self):
        groups, profs = self.profiles()
        with self.lock:
            out = []
            for p in profs:
                ps = self.profiles_state.get(p["id"])
                watch = None
                if ps:
                    watch = {k: v for k, v in ps.items() if k != "videos"}
                    vids = sorted(ps.get("videos", {}).values(),
                                  key=lambda v: (v.get("state") == "clean", -(v.get("first_seen") or 0)))
                    watch["videos"] = vids
                out.append({"id": p["id"], "name": p["name"], "group_id": p["group_id"],
                            "note": p["note"], "watch": watch})
            return {"now": time.time(), "gpm_ok": not self.gpm_error, "gpm_error": self.gpm_error,
                    "settings": self.settings_view(), "groups": groups, "profiles": out,
                    "events": self.events[-200:]}

    # ---------- điều khiển ----------
    def start(self, ids, mode, resumed=False):
        started = 0
        for pid in ids:
            meta = self._profile_meta(pid)
            if not meta:
                continue
            with self.lock:
                self._resume_ids.discard(pid)
                old = self.watchers.get(pid)
                if old and old.is_alive():
                    if old.mode == mode and not old.stop_ev.is_set():
                        old.wake()
                        continue
                    old.stop(close_profile=False)
                else:
                    old = None
                ps = self.pstate(pid, meta["name"])
                ps.update(mode=mode, status="queued", message="Đang chờ tới lượt")
                w = Watcher(self, meta, mode, after=old)
                self.watchers[pid] = w
                w.start()
                started += 1
            self.log(pid, "info", "Tiếp tục theo dõi sau khi tool khởi động lại" if resumed
                     else "Bắt đầu theo dõi" if mode == "watch" else "Quét một lần")
        return started

    def stop(self, ids):
        for pid in ids:
            with self.lock:
                if pid in self._resume_ids:  # đang chờ theo dõi tiếp: huỷ luôn
                    self._resume_ids.discard(pid)
                    self.pstate(pid).update(mode=None, status="stopped", message="")
            w = self.watchers.get(pid)
            if w and w.is_alive():
                w.stop()
                self.set_status(pid, "stopping", "Đang dừng sau thao tác hiện tại")
                self.log(pid, "info", "Đã yêu cầu dừng theo dõi")

    def shutdown(self):
        """Tắt tool: dừng mọi luồng nhưng nhớ profile nào đang theo dõi để lần mở sau chạy tiếp."""
        for w in list(self.watchers.values()):
            w.stop(keep_mode=True)
        for w in list(self.watchers.values()):
            w.join(timeout=20)
        self.persist()


class Watcher(threading.Thread):
    def __init__(self, mgr, meta, mode, after=None):
        super().__init__(daemon=True, name=f"watch-{meta['name']}")
        self.mgr, self.meta, self.mode = mgr, meta, mode
        self.after = after  # luồng cũ của cùng profile: chờ nó xong để không tranh trình duyệt
        self.pid = meta["id"]
        self.stop_ev = threading.Event()
        self.wake_ev = threading.Event()
        self.close_on_exit = True
        self.keep_mode = False
        self.last_error = ""

    def stop(self, close_profile=True, keep_mode=False):
        self.close_on_exit = close_profile
        self.keep_mode = keep_mode
        self.stop_ev.set()
        self.wake_ev.set()

    def wake(self):
        self.wake_ev.set()

    # ---------- vòng đời ----------
    def run(self):
        mgr = self.mgr
        try:
            if self.after is not None:
                self.after.join()
                self.after = None
            while not self.stop_ev.is_set():
                with mgr.lock:
                    mgr.pstate(self.pid)["next_check"] = None  # đang quét: đồng hồ hiện "đang quét…"
                mgr.set_status(self.pid, "queued", "Đang chờ tới lượt")
                with mgr.sem:
                    if self.stop_ev.is_set():
                        break
                    self.cycle()
                mgr.persist()
                if self.mode == "scan" or self.stop_ev.is_set():
                    break
                # Chờ tới lượt sau. Số phút được đọc lại liên tục nên đổi trong giao diện là có hiệu lực ngay;
                # lệch ngẫu nhiên ±15% để các lượt quét không đều tăm tắp.
                done_at, jitter = time.time(), random.uniform(0.85, 1.15)
                self.wake_ev.clear()
                while not self.stop_ev.is_set():
                    due = done_at + max(1, int(mgr.cfg_snapshot()["interval_minutes"])) * 60 * jitter
                    with mgr.lock:
                        mgr.pstate(self.pid)["next_check"] = due
                    left = due - time.time()
                    if left <= 0 or self.wake_ev.wait(min(left, 2)):
                        break
        finally:
            self._finish()

    def _finish(self):
        mgr = self.mgr
        ps = mgr.pstate(self.pid)
        if (self.close_on_exit and ps.get("opened_by_tool")
                and mgr.cfg_snapshot().get("close_profile_when_stopped")):
            try:
                mgr.gpm.stop(self.pid)
                ps["opened_by_tool"] = False
            except gpm.GpmError:
                pass
        with mgr.lock:
            if mgr.watchers.get(self.pid) is self:
                was_scan = self.mode == "scan" and not self.stop_ev.is_set()
                keep_error = ps.get("status") == "error"
                ps["next_check"] = None
                if not self.keep_mode:  # tắt cả tool thì giữ "watch" để lần mở sau theo dõi tiếp
                    ps["mode"] = None
                if was_scan and not keep_error:
                    ps["status"] = "done"  # giữ lại dòng tóm tắt kết quả quét
                elif not keep_error:
                    ps.update(status="stopped", message="")
        mgr.persist()

    def _fail(self, message, tab=None):
        mgr = self.mgr
        mgr.set_status(self.pid, "error", message)
        if message != self.last_error:  # không lặp lại cùng một lỗi mỗi lượt quét
            self.last_error = message
            shot = studio._capture_debug(tab, "luot_quet") if tab else ""
            mgr.log(self.pid, "error", message + (f" Ảnh chụp: {shot}" if shot else ""))
            mgr.notify(f"🚨 <b>{esc(self.meta['name'])}</b>\n{esc(message)}")

    def cycle(self):
        mgr, pid = self.mgr, self.pid
        ps = mgr.pstate(pid)
        cfg = mgr.cfg_snapshot()
        tab = None
        try:
            mgr.set_status(pid, "opening", "Đang mở profile")
            running = gpm.is_profile_running(self.meta.get("storage_path"))
            port = mgr.gpm.start(pid)
            if not gpm.debug_port_alive(port):
                raise gpm.GpmError(gpm.IN_USE_MESSAGE)
            if running is False:
                ps["opened_by_tool"] = True
            tab = cdp.open_tab(port)
            if tab.evaluate("() => document.visibilityState") != "visible":
                tab.bring_to_front()  # tab chạy nền thì Studio không vẽ giao diện để bấm
                time.sleep(1.5)
            h = Human(tab)
            mgr.set_status(pid, "scanning", "Đang vào YouTube Studio")
            channel = studio.open_studio(h)
            with mgr.lock:
                ps.update(channel=channel["name"], channel_id=channel["id"])
            mgr.set_status(pid, "scanning", "Đang lọc video dính bản quyền")
            listed = studio.list_claimed_videos(h, channel["id"])
            self.process(h, listed, cfg)
            self.last_error = ""
            with mgr.lock:
                ps["last_check"] = time.time()
                active = [v for v in ps["videos"].values() if v.get("state") != "clean"]
                processing = sum(1 for v in active if v.get("state") == "processing")
                if not active:
                    msg = "Không có video nào dính bản quyền"
                else:
                    msg = f"{len(active)} video dính bản quyền"
                    if processing:
                        msg += f", {processing} đang chờ YouTube xử lý"
                ps.update(status="watching" if self.mode == "watch" else "done", message=msg)
        except (gpm.GpmError, studio.StudioError, HumanError, cdp.CdpError) as e:
            self._fail(str(e), tab)
        except Exception as e:  # noqa: BLE001 - giữ luồng theo dõi sống qua mọi lỗi bất ngờ
            self._fail(f"Lỗi không mong đợi: {type(e).__name__}: {str(e).splitlines()[0][:160]}", tab)
        finally:
            if tab:
                tab.close()

    # ---------- xử lý từng lượt quét ----------
    def _head(self):
        ps = self.mgr.pstate(self.pid)
        ch = ps.get("channel")
        return f"<b>{esc(self.meta['name'])}</b>" + (f" · {esc(ch)}" if ch else "")

    def _mark_clean(self, vs):
        mgr, vid, title = self.mgr, vs["id"], vs.get("title") or vs["id"]
        with mgr.lock:
            vs.update(state="clean", claims=[], sig="", pending=None, clean_at=time.time(), unavailable={}, missing=0)
        mgr.log(self.pid, "ok", f"Video “{title}” đã hết claim bản quyền")
        mgr.notify(f"🎉 {self._head()}\nVideo đã sạch bản quyền: {_video_link(vid, title)}")

    def process(self, h, listed, cfg):
        mgr, pid = self.mgr, self.pid
        ps = mgr.pstate(pid)
        videos = ps["videos"]
        now = time.time()
        may_trim = self.mode == "watch" and cfg["auto_trim"]
        new_lines = []
        listed_ids = {v["id"] for v in listed}

        gone = []
        with mgr.lock:
            for v in listed:
                vs = videos.setdefault(v["id"], {"id": v["id"], "first_seen": now, "state": "claimed",
                                                 "claims": [], "unavailable": {}})
                if vs.get("state") == "clean":  # dính claim trở lại
                    vs.update(state="claimed", sig="", first_seen=now)
                vs.update(title=v["title"], duration=v["duration"], restriction=v["restriction"],
                          visibility=v["visibility"], last_seen=now, missing=0)
            for vid, vs in list(videos.items()):
                if vid in listed_ids:
                    continue
                if vs.get("state") == "clean":
                    if now - vs.get("clean_at", now) > CLEAN_KEEP_SEC:
                        del videos[vid]
                    continue
                # Không còn trong danh sách lọc Claims. Chờ vắng mặt 2 lượt liên tiếp mới kết luận đã sạch.
                vs["missing"] = vs.get("missing", 0) + 1
                if vs["missing"] >= 2:
                    gone.append(vs)
        for vs in gone:
            self._mark_clean(vs)

        for n, v in enumerate(listed, 1):
            if self.stop_ev.is_set():
                return
            vs = videos[v["id"]]
            mgr.set_status(pid, "scanning", f"Đang kiểm tra video {n}/{len(listed)}")
            try:
                self._process_video(h, vs, cfg, may_trim, new_lines)
            except (studio.StudioError, HumanError, cdp.CdpError) as e:
                if "Mất kết nối" in str(e):
                    raise
                mgr.log(pid, "warn", f"Bỏ qua lượt này cho video “{vs.get('title', v['id'])}”: {e}")
            try:
                studio.back_to_list(h)
            except (studio.StudioError, HumanError):
                studio.open_claim_list(h, ps.get("channel_id"))  # giao diện kẹt: tải lại danh sách
            h.think()

        if new_lines:
            mgr.notify(f"⚠️ {self._head()}\nPhát hiện {len(new_lines)} video bị nhận bản quyền:\n" + "\n".join(new_lines))

    def _process_video(self, h, vs, cfg, may_trim, new_lines):
        mgr, pid, vid = self.mgr, self.pid, vs["id"]
        title = vs.get("title") or vid
        claims = studio.open_video_claims(h, vid, title)
        sig = studio.claims_signature(claims)
        processing = studio.is_processing(claims)
        now = time.time()
        pending = vs.get("pending")

        if not claims:
            if vs.get("state") != "clean":
                self._mark_clean(vs)
            return

        if sig != vs.get("sig"):
            # Sau mỗi lần cắt, mốc thời gian của các claim còn lại bị dịch nên phải đọc lại chi tiết.
            for i, c in enumerate(claims):
                if self.stop_ev.is_set():
                    return
                try:
                    c["segments"] = studio.read_segments(h, i)
                except (studio.StudioError, HumanError):  # thiếu mốc thời gian không chặn việc cắt
                    c["segments"] = []
            first_time = not vs.get("sig")
            with mgr.lock:
                vs.update(claims=claims, sig=sig, unavailable={})
            if pending and sig != pending.get("sig"):
                mgr.log(pid, "ok", f"YouTube đã xử lý xong đoạn cắt của “{title}”, còn {len(claims)} claim")
                mgr.notify(f"✅ {self._head()}\nĐã cắt xong đoạn {esc(', '.join(pending.get('segments', [])))} "
                           f"của {_video_link(vid, title)}.\nCòn {len(claims)} claim, tiếp tục xử lý.")
                with mgr.lock:
                    vs["pending"] = pending = None
            if first_time:
                segs = "; ".join(f"{c['title']} ({', '.join(c['segments']) or '?'})" for c in claims)
                new_lines.append(f"• {_video_link(vid, title)} — {esc(vs.get('restriction') or 'có claim')} — "
                                 f"{len(claims)} claim: {esc(segs)}")
                mgr.log(pid, "warn", f"Video “{title}” bị nhận bản quyền: {len(claims)} claim")
        else:
            with mgr.lock:  # giữ lại mốc thời gian và ghi chú đã có ở lượt trước
                old = vs.get("claims", [])
                for i, c in enumerate(claims):
                    if i < len(old):
                        c["segments"] = old[i].get("segments", [])
                        if old[i].get("note"):
                            c["note"] = old[i]["note"]
                vs["claims"] = claims

        if processing:
            # Mọi nút Take action bị khoá: YouTube đang xử lý một lần cắt (của tool hoặc cắt tay).
            with mgr.lock:
                vs["state"] = "processing"
            if pending and not pending.get("alerted") and \
                    now - pending["since"] > float(cfg.get("processing_alert_hours", 6)) * 3600:
                pending["alerted"] = True
                hours = (now - pending["since"]) / 3600
                mgr.log(pid, "warn", f"YouTube xử lý “{title}” đã quá {hours:.0f} giờ")
                mgr.notify(f"⏳ {self._head()}\nYouTube xử lý lần cắt của {_video_link(vid, title)} đã quá "
                           f"{hours:.0f} giờ mà chưa xong. Nên vào kiểm tra tay.")
            return

        unavailable = vs.setdefault("unavailable", {})
        if pending:
            # Hết xử lý mà bộ claim vẫn y nguyên.
            if now - pending["since"] < 180:
                with mgr.lock:  # vừa gửi lệnh, Studio chưa kịp chuyển sang trạng thái đang xử lý
                    vs["state"] = "processing"
                return
            key = pending.get("key", "")
            tries = vs.setdefault("retries", {})
            tries[key] = tries.get(key, 0) + 1
            mgr.log(pid, "warn", f"YouTube xử lý xong nhưng claim “{pending.get('claim')}” của “{title}” vẫn còn")
            if tries[key] >= 2:
                reason = "Đã cắt 2 lần nhưng YouTube vẫn giữ claim này."
                with mgr.lock:
                    unavailable[key] = {"ts": now + 10 * 365 * 86400, "reason": reason}
                mgr.notify(f"⛔ {self._head()}\nClaim <b>{esc(pending.get('claim'))}</b> của {_video_link(vid, title)} "
                           f"vẫn còn sau 2 lần cắt. Cần xử lý tay.")
            with mgr.lock:
                vs["pending"] = None

        if not may_trim:
            with mgr.lock:
                vs["state"] = "claimed"
            return

        for i, c in enumerate(claims):
            if self.stop_ev.is_set():
                return
            key = f"{i}:{c['title']}"
            prev = unavailable.get(key)
            if prev and now - prev["ts"] < RETRY_UNAVAILABLE_SEC:
                continue
            mgr.set_status(pid, "trimming", f"Đang cắt claim “{c['title']}”")
            res = studio.trim_claim(h, i, dry_run=cfg["dry_run"])
            seg_text = ", ".join(res.get("segments") or c.get("segments") or []) or "?"

            if res["result"] == "submitted":
                with mgr.lock:
                    vs.update(state="processing",
                              pending={"sig": sig, "since": time.time(), "claim": c["title"], "key": key,
                                       "segments": res.get("segments") or c.get("segments") or []})
                mgr.log(pid, "ok", f"Đã gửi lệnh cắt {seg_text} của “{title}” (claim {c['title']})")
                mgr.notify(f"✂️ {self._head()}\nĐã gửi lệnh cắt đoạn <b>{esc(seg_text)}</b> (claim: {esc(c['title'])})\n"
                           f"Video: {_video_link(vid, title)}\nCòn {len(claims) - 1} claim khác, "
                           f"đang chờ YouTube xử lý rồi cắt tiếp.")
                return
            if res["result"] == "dry_run":
                mgr.log(pid, "info", f"[Chạy thử] Sẽ cắt {seg_text} của “{title}” (claim {c['title']})")
                with mgr.lock:
                    unavailable[key] = {"ts": now, "reason": "Chạy thử: chưa cắt thật", "dry": True}
                continue
            if res["result"] == "unavailable":
                with mgr.lock:
                    unavailable[key] = {"ts": now, "reason": res["reason"]}
                    c["note"] = res["reason"]
                if not prev:
                    mgr.log(pid, "warn", f"Không cắt được claim “{c['title']}” của “{title}”: {res['reason']}")
                    mgr.notify(f"⛔ {self._head()}\nKhông cắt được claim <b>{esc(c['title'])}</b> ({esc(seg_text)}) "
                               f"của {_video_link(vid, title)}.\nLý do YouTube đưa ra: {esc(res['reason'])}\n"
                               f"Cần xử lý tay.")
                continue
            # error: dừng ở video này, lượt sau thử lại
            mgr.log(pid, "error", f"Cắt claim “{c['title']}” của “{title}” thất bại. {res.get('reason', '')}"
                    + (f" Ảnh chụp: {res['debug']}" if res.get("debug") else ""))
            with mgr.lock:
                c["note"] = res.get("reason", "")
            return

        with mgr.lock:
            keys = [f"{i}:{c['title']}" for i, c in enumerate(claims)]
            stuck = all(k in unavailable and not unavailable[k].get("dry") for k in keys)
            vs["state"] = "stuck" if stuck else "claimed"
