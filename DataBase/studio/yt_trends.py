"""How much people search for each guest on YouTube: Google Trends with the "YouTube Search" property.

Google Trends never gives absolute numbers, only 0-100 inside one comparison of at most 5 terms. To put 200 guests on
one scale every comparison holds the same ANCHOR term (setting `trends_anchor`, default a long-time JRE guest) plus 4
guests, and a guest's score is `mean(guest) / mean(anchor) * 100` over the period: anchor = 100, a guest searched twice
as much = 200. Weekly values are integers, so a guest far below the anchor rounds to 0: those guests are compared again
in pairs against a LOW anchor (a guest of the first pass scored around 10) and scaled by its score; a guest far above the
anchor (anchor squashed to ~0 in its batch) is compared again alone with the anchor.

The score measures searches for the guest's NAME (broad match), so a common name ("Ron White", "Michael Button") also
counts searches for other people with that name. Trends rate-limits hard (HTTP 429): the run waits between calls, backs
off on 429 and stops after a few refusals, keeping every score already saved; running it again continues with the
guests that still have none.
"""
from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from typing import Optional

import requests

from . import db
from .util import now_iso

log = logging.getLogger("studio.yt_trends")

EXPLORE = "https://trends.google.com/trends/api/explore"
MULTILINE = "https://trends.google.com/trends/api/widgetdata/multiline"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
DEFAULT_ANCHOR = "Graham Hancock"
LOW = 3.0                                  # mean below this (on the batch's 0-100 scale) is too coarse to trust
MAX_AGE_DAYS = 30                          # a normal run re-measures scores older than this

_lock = threading.Lock()
_thread: Optional[threading.Thread] = None
state: dict = {"running": False, "done": 0, "total": 0, "message": "", "error": None, "finished_at": None}


class RateLimited(RuntimeError):
    pass


def settings() -> dict:
    geo = (db.get_setting("trends_geo") or "US").strip().upper()
    return {"anchor": (db.get_setting("trends_anchor") or DEFAULT_ANCHOR).strip(),
            "geo": "" if geo in ("WORLD", "WW", "ALL") else geo,       # "" = worldwide
            "time": (db.get_setting("trends_time") or "today 12-m").strip()}


class Client:
    def __init__(self, geo: str, period: str, report: Optional[dict] = None):
        self.geo, self.period = geo, period
        self.report = state if report is None else report      # where "waiting" messages go
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
        self.last = 0.0
        try:                                # only for the NID cookie; Trends often answers 429 here and that is fine
            self.s.get("https://trends.google.com/trends/explore?gprop=youtube", timeout=20)
        except requests.RequestException:
            pass

    def _get(self, url: str, params: dict) -> dict:
        for attempt in range(4):
            wait = 2.5 + random.random() * 2 - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            r = self.s.get(url, params=params, timeout=30)
            if r.status_code == 429:
                if attempt == 3:
                    raise RateLimited("Google Trends từ chối vì gọi quá nhiều (429)")
                pause = 30 * (attempt + 1)
                self.report["message"] = f"Google Trends bảo chờ (429), nghỉ {pause}s rồi thử lại…"
                time.sleep(pause)
                continue
            r.raise_for_status()
            return json.loads(r.text[r.text.index("{"):])      # strips the )]}' prefix
        raise RateLimited("Google Trends từ chối")

    def means(self, terms: list[str]) -> list[float]:
        """Mean weekly interest of each term (0-100 scale shared by the terms of this one comparison)."""
        item = {"geo": self.geo, "time": self.period} if self.geo else {"time": self.period}
        req = {"comparisonItem": [dict(item, keyword=t) for t in terms], "category": 0, "property": "youtube"}
        widgets = self._get(EXPLORE, {"hl": "en-US", "tz": "0", "req": json.dumps(req)})["widgets"]
        ts = next(w for w in widgets if w["id"] == "TIMESERIES")
        data = self._get(MULTILINE, {"hl": "en-US", "tz": "0", "req": json.dumps(ts["request"]), "token": ts["token"]})
        rows = [p["value"] for p in data["default"]["timelineData"] if not p.get("isPartial")]
        if not rows:
            return [0.0] * len(terms)
        return [sum(r[i] for r in rows) / len(rows) for i in range(len(terms))]


_RE_TITLE = re.compile(r"^(?:(?:dr|prof|col|lt|gen|sgt|capt|maj|chief|sen|rep|gov|rev|fr|sir)\.?\s+)+", re.I)


def search_term(name: str) -> str:
    """What people type into YouTube for this guest.

    'John Allen (MrBallen)' -> 'MrBallen' (a one-word nickname in brackets wins), 'Tim Hogan (Timothy Hogan)' ->
    'Tim Hogan', 'Col. John Alexander' -> 'John Alexander', 'A, B, C' / 'A; note' -> 'A' (the first person only).
    """
    s = re.split(r"[;,](?![^(]*\))", name)[0].strip() or name
    s = re.sub(r"\s*[\"＂“”'][^\"＂“”']+[\"＂“”']\s*", " ", s).strip() or s     # Nick "Machine" Lavery
    m = re.search(r"\(([^)]+)\)", s)
    outer = re.sub(r"\([^)]*\)", "", s).strip()
    if m and len(m.group(1).split()) == 1 and len(outer.split()) >= 2:
        return m.group(1).strip()
    s = _RE_TITLE.sub("", outer or s).strip() or name
    return re.sub(r"(?<=\S)\s+[A-Z]\.(?=\s+\S)", "", s)           # Travis S. Taylor -> Travis Taylor


def _save(gid: int, score: float, note: str) -> None:
    with db.tx() as c:
        c.execute("UPDATE guests SET yt_trend=?, yt_trend_note=?, yt_trend_at=? WHERE id=?",
                  (round(score, 2), note, now_iso(), gid))


def _todo(force: bool) -> list[dict]:
    from . import guests
    guests.sync_guests()
    eps = guests.episodes_by_guest()
    rows = [g for g in db.rows("SELECT id, name, name_norm, yt_trend, yt_trend_at FROM guests ORDER BY name")
            if eps.get(g["name_norm"])]
    if force:
        return rows
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - MAX_AGE_DAYS * 86400))
    return [g for g in rows if g["yt_trend"] is None or (g["yt_trend_at"] or "") < cutoff]


def _run(force: bool) -> None:
    cfg = settings()
    anchor = cfg["anchor"]
    note = f"so với \"{anchor}\" = 100 · YouTube Search · {cfg['geo'] or 'toàn cầu'} · {cfg['time']}"
    try:
        if force or db.get_setting("trends_note") != note:
            todo = _todo(force=True)               # anchor / region / period changed: old scores are on another scale
        else:
            todo = _todo(force=False)
        for g in [g for g in todo if search_term(g["name"]).lower() == anchor.lower()]:
            _save(g["id"], 100.0, note)                # the anchor itself is 100 by definition
        todo = [g for g in todo if search_term(g["name"]).lower() != anchor.lower()]
        state.update(total=len(todo), done=0, error=None, message="đang đo…")
        if not todo:
            state["message"] = "mọi khách đã có điểm trong 30 ngày qua"
            return
        db.set_setting("trends_note", note)
        cli = Client(cfg["geo"], cfg["time"])
        redo_low, redo_high, scored = [], [], {}
        for i in range(0, len(todo), 4):
            batch = todo[i:i + 4]
            state["message"] = f"so sánh {', '.join(g['name'] for g in batch)}"
            m = cli.means([anchor] + [search_term(g["name"]) for g in batch])
            a = m[0]
            for g, v in zip(batch, m[1:]):
                if a < LOW:
                    redo_high.append(g)
                elif v < LOW:
                    redo_low.append(g)
                else:
                    scored[g["id"]] = v / a * 100
                    _save(g["id"], scored[g["id"]], note)
                    state["done"] += 1
        for g in redo_high:                        # this guest dwarfs the anchor: compare the two alone
            state["message"] = f"đo lại {g['name']} (lớn hơn mốc nhiều)"
            a, v = cli.means([anchor, search_term(g["name"])])
            score = v / max(a, 0.5) * 100
            scored[g["id"]] = score
            _save(g["id"], score, note)
            state["done"] += 1
        if redo_low:
            mid = [(abs(s - 10), gid, s) for gid, s in scored.items() if 3 <= s <= 30]
            low = None
            if mid:
                _, low_id, low_score = min(mid)
                low = (next(g["name"] for g in todo if g["id"] == low_id), low_score)
            else:                                   # every guest of this run is tiny or huge: reuse a saved score
                r = db.row("SELECT name, yt_trend FROM guests WHERE yt_trend BETWEEN 3 AND 30 ORDER BY ABS(yt_trend-10)")
                if r:
                    low = (r["name"], r["yt_trend"])
            for j in range(0, len(redo_low), 4):
                batch = redo_low[j:j + 4]
                if not low:
                    for g in batch:
                        _save(g["id"], 0.0, note)
                        state["done"] += 1
                    continue
                state["message"] = f"đo lại khách ít tìm kiếm so với {low[0]}"
                m = cli.means([search_term(low[0])] + [search_term(g["name"]) for g in batch])
                for g, v in zip(batch, m[1:]):
                    _save(g["id"], v / m[0] * low[1] if m[0] > 0 else 0.0, note)
                    state["done"] += 1
        state["message"] = f"xong {state['done']}/{state['total']} khách"
    except RateLimited as e:
        state.update(error=f"{e}. Đã lưu {state['done']}/{state['total']} khách; bấm lại sau ít phút để đo tiếp.")
    except Exception as e:  # noqa: BLE001
        log.exception("YouTube trends run failed")
        state.update(error=f"đo độ tìm kiếm lỗi: {e}. Đã lưu {state['done']}/{state['total']} khách.")
    finally:
        state.update(running=False, finished_at=now_iso())


def start(force: bool = False) -> dict:
    global _thread
    with _lock:
        if state["running"]:
            return dict(state, already=True)
        state.update(running=True, done=0, total=0, message="bắt đầu…", error=None)
        _thread = threading.Thread(target=_run, args=(force,), name="yt-trends", daemon=True)
        _thread.start()
    return dict(state)


def status() -> dict:
    return dict(state, note=db.get_setting("trends_note") or "")
