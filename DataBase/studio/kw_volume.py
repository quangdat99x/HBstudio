"""Search volume of the highlights' core keywords, used to sort highlights by how much people search for them.

Two sources, each with its own columns in `keyword_volume` (their numbers are never mixed in one order):
  vidiq   monthly searches, through the vidIQ MCP server called directly over HTTP with the user's API key (setting
          `vidiq_api_key`). No Claude tokens; every keyword costs vidIQ credits (CREDITS_PER_KEYWORD), so a keyword
          already measured is only asked again when the user forces it.
  trends  Google Trends · YouTube Search, free, on the same scale as the guests (yt_trends.py: anchor = 100). Too coarse
          for long keywords: most of them come back as 0.
Setting `kw_source`: auto (vidIQ when there is a key, else Trends) | vidiq | trends.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from typing import Optional

import requests

from . import db, yt_trends
from .util import kw_norm, now_iso

log = logging.getLogger("studio.kw_volume")

MCP_URL = "https://mcp.vidiq.com/mcp"
TOOL = "vidiq_keyword_research"
KEY = "vidiq_api_key"
CREDITS_PER_KEYWORD = 5                # price in the tool's own description (2026-12)
MAX_FAILS = 3                          # keywords refused in a row before the run stops

_lock = threading.Lock()
state: dict = {"running": False, "done": 0, "total": 0, "message": "", "error": None, "source": "", "finished_at": None}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS keyword_volume (
  kw                TEXT PRIMARY KEY,      -- util.kw_norm(segments.core_keyword)
  vidiq_monthly     REAL,                  -- estimated monthly searches; NULL with vidiq_at set = vidIQ has no number
  vidiq_volume      REAL,                  -- 0-100
  vidiq_competition REAL,                  -- 0-100
  vidiq_overall     REAL,                  -- 0-100
  vidiq_country     REAL,                  -- volume in the country of setting trends_geo
  vidiq_at          TEXT,
  trends            REAL,                  -- YouTube search interest, anchor = 100
  trends_note       TEXT,                  -- scale it was measured on
  trends_at         TEXT
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)


# ---------------------------------------------------------------- reading
def api_key() -> str:
    return (db.get_setting(KEY) or "").strip()


def source() -> str:
    s = (db.get_setting("kw_source") or "auto").strip()
    return s if s in ("vidiq", "trends") else ("vidiq" if api_key() else "trends")


def _trends_note() -> str:
    cfg = yt_trends.settings()
    return f"so với \"{cfg['anchor']}\" = 100 · YouTube Search · {cfg['geo'] or 'toàn cầu'} · {cfg['time']}"


def _measured(r: Optional[dict], src: str, note: str) -> bool:
    if not r:
        return False
    return r["vidiq_at"] is not None if src == "vidiq" else r["trends_at"] is not None and r["trends_note"] == note


def _compact(n: float) -> str:
    for div, unit in ((1e6, "M"), (1e3, "K")):
        if n >= div:
            return f"{n / div:.1f}".rstrip("0").rstrip(".").replace(".", ",") + unit
    return f"{n:.0f}"


def _view(r: dict, src: str) -> dict:
    """{value (sort key), label, title} of one measured keyword; value -1 = measured, but the source has no number."""
    if src == "trends":
        v = r["trends"] or 0.0
        return {"value": v, "label": "≈0" if v < 0.05 else f"{v:.1f}".replace(".", ","),
                "title": f"độ tìm kiếm YouTube {r['trends_note']} · Google Trends đo {r['trends_at'][:10]}"}
    score = lambda x: "?" if x is None else f"{x:.0f}"  # noqa: E731
    extra = (f"volume {score(r['vidiq_volume'])}/100 · cạnh tranh {score(r['vidiq_competition'])}/100 · "
             f"tổng {score(r['vidiq_overall'])}/100")
    if r["vidiq_country"] is not None:
        extra += f" · volume {yt_trends.settings()['geo']} {_compact(r['vidiq_country'])}"
    m = r["vidiq_monthly"]
    return {"value": -1 if m is None else m, "label": "không có số" if m is None else _compact(m) + "/th",
            "title": f"vidIQ · lượt tìm mỗi tháng · {extra} · đo {r['vidiq_at'][:10]}"}


def lookup(kws) -> dict[str, dict]:
    """{normalised keyword: view} of the keywords measured with the current source."""
    kws = sorted({kw_norm(k) for k in kws if kw_norm(k)})
    src, note, out = source(), _trends_note(), {}
    for i in range(0, len(kws), 500):
        part = kws[i:i + 500]
        for r in db.rows(f"SELECT * FROM keyword_volume WHERE kw IN ({','.join('?' * len(part))})", part):
            if _measured(r, src, note):
                out[r["kw"]] = _view(r, src)
    return out


def attach(segments: list[dict]) -> dict:
    """Put `kw` (view or None) on every segment; returns {total, measured, source} over the distinct keywords."""
    found = lookup(s.get("core_keyword") for s in segments)
    for s in segments:
        s["kw"] = found.get(kw_norm(s.get("core_keyword")))
    total = {kw_norm(s.get("core_keyword")) for s in segments} - {""}
    return {"total": len(total), "measured": len(found), "source": source()}


def order_sql() -> tuple[str, str, list]:
    """(JOIN, ORDER BY, join params) that sort segments `s` by search volume; keywords not measured go last."""
    if source() == "vidiq":
        return ("LEFT JOIN keyword_volume kv ON kv.kw=kw_norm(s.core_keyword)",
                "kv.vidiq_at IS NULL, COALESCE(kv.vidiq_monthly, -1) DESC, s.final_score DESC NULLS LAST", [])
    return ("LEFT JOIN keyword_volume kv ON kv.kw=kw_norm(s.core_keyword) AND kv.trends_note=?",
            "kv.trends_at IS NULL, kv.trends DESC, s.final_score DESC NULLS LAST", [_trends_note()])


# ---------------------------------------------------------------- vidIQ (MCP over HTTP)
class VidiqError(RuntimeError):
    """`fatal`: no other keyword would work either (bad key, no credit, rate limit)."""

    def __init__(self, msg: str, fatal: bool = False):
        super().__init__(msg)
        self.fatal = fatal


class Vidiq:
    def __init__(self, key: str):
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                               "Accept": "application/json, text/event-stream", "User-Agent": "mcp-client/1.0"})
        self.n = 0
        self.args: Optional[set] = None          # argument names the live tool accepts
        info = self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                        "clientInfo": {"name": "mcp-client", "version": "1.0"}})
        if info.get("protocolVersion"):
            self.s.headers["Mcp-Protocol-Version"] = info["protocolVersion"]
        self._rpc("notifications/initialized", None, notify=True)

    def _rpc(self, method: str, params: Optional[dict], notify: bool = False) -> dict:
        self.n += 1
        body = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            body["id"] = self.n
        for attempt in range(4):
            try:
                r = self.s.post(MCP_URL, json=body, timeout=60)
            except requests.RequestException as e:
                raise VidiqError(f"không gọi được vidIQ: {e.__class__.__name__}", fatal=True) from e
            if r.status_code == 429 and attempt < 3:
                pause = 10 * (attempt + 1)
                state["message"] = f"vidIQ bảo chờ (429), nghỉ {pause}s…"
                time.sleep(pause)
                continue
            break
        if r.headers.get("Mcp-Session-Id"):
            self.s.headers["Mcp-Session-Id"] = r.headers["Mcp-Session-Id"]
        if notify:
            return {}
        r.encoding = "utf-8"
        if r.status_code in (401, 403):
            raise VidiqError("vidIQ từ chối API key: tạo lại key ở app.vidiq.com/account/settings/mcp rồi dán vào Cài đặt", fatal=True)
        if r.status_code >= 400:
            raise VidiqError(f"vidIQ trả HTTP {r.status_code}: {r.text[:200]}", fatal=True)
        msg = self._message(r.text, body["id"])
        if msg.get("error"):
            raise VidiqError(f"vidIQ: {msg['error'].get('message') or msg['error']}")
        return msg.get("result") or {}

    @staticmethod
    def _message(text: str, rid: int) -> dict:
        """The JSON-RPC answer, from a plain JSON body or from the `data:` lines of an SSE body."""
        if text.lstrip().startswith("{"):
            return json.loads(text)
        for event in text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(ln[5:].lstrip() for ln in event.split("\n") if ln.startswith("data:"))
            if data.startswith("{"):
                m = json.loads(data)
                if m.get("id") == rid:
                    return m
        raise VidiqError(f"vidIQ trả lời không đọc được: {text[:150]}")

    def call(self, tool: str, args: dict) -> dict:
        res = self._rpc("tools/call", {"name": tool, "arguments": args})
        text = " ".join(c.get("text") or "" for c in res.get("content") or [] if c.get("type") == "text")
        if res.get("isError"):
            low = text.lower()
            fatal = any(w in low for w in ("credit", "quota", "upgrade", "plan", "unauthorized", "rate limit"))
            raise VidiqError(f"vidIQ: {text[:250]}", fatal=fatal)
        data = res.get("structuredContent")
        if not isinstance(data, dict):
            try:
                data = json.loads(text)
            except ValueError:
                raise VidiqError(f"vidIQ trả lời không đọc được: {text[:150]}") from None
        return data

    def balance(self) -> Optional[int]:
        """Credits left (a free call); None when the answer has no such number."""
        v = self.call("vidiq_balance", {}).get("totalCredits")
        return int(v) if isinstance(v, (int, float)) else None

    def research(self, kw: str, geo: str) -> dict:
        if self.args is None:
            tools = {t["name"]: t for t in self._rpc("tools/list", {}).get("tools") or []}
            if TOOL not in tools:
                raise VidiqError(f"gói vidIQ này không có công cụ {TOOL}", fatal=True)
            self.args = set(((tools[TOOL].get("inputSchema") or {}).get("properties") or {}))
        args = {"mode": "research", "keyword": kw, "includeRelated": False}
        if geo:
            args["country"] = geo
        seed = self.call(TOOL, {k: v for k, v in args.items() if k in self.args}).get("seedKeyword")
        if seed is not None and not isinstance(seed, dict):
            raise VidiqError("vidIQ trả lời khác định dạng đã biết (seedKeyword)")
        return seed or {}


def check(new_key: str = "") -> dict:
    """Credits left; a key typed on the Settings page is saved when vidIQ accepts it."""
    new_key = (new_key or "").strip()
    key = new_key or api_key()
    if not key:
        return {"ok": False, "error": "chưa có API key vidIQ"}
    try:
        left = Vidiq(key).balance()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    if new_key:
        db.set_setting(KEY, new_key)
    return {"ok": True, "left": left, "keywords": None if left is None else left // CREDITS_PER_KEYWORD, "saved": bool(new_key)}


# ---------------------------------------------------------------- measuring
def _num(v) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _save(kw: str, cols: dict) -> None:
    with db.tx() as c:
        c.execute(f"INSERT INTO keyword_volume(kw, {', '.join(cols)}) VALUES({', '.join('?' * (len(cols) + 1))}) "
                  f"ON CONFLICT(kw) DO UPDATE SET {', '.join(f'{k}=excluded.{k}' for k in cols)}", [kw, *cols.values()])
    state["done"] += 1


def _run_vidiq(todo: list[str]) -> None:
    cli, geo, fails, skipped = Vidiq(api_key()), yt_trends.settings()["geo"], 0, []
    left = cli.balance()
    if left is not None and left < len(todo) * CREDITS_PER_KEYWORD:
        n = left // CREDITS_PER_KEYWORD
        state["error"] = f"vidIQ chỉ còn {left} credit: đo được {n}/{len(todo)} keyword"
        todo = todo[:n]
    for kw in todo:
        state["message"] = f"vidIQ: {kw}"
        try:
            d = cli.research(kw, geo)
        except VidiqError as e:
            fails += 1
            if e.fatal or fails >= MAX_FAILS:
                raise
            skipped.append(f"{kw} ({e})")
            continue
        fails = 0
        _save(kw, {"vidiq_monthly": _num(d.get("estimatedMonthlySearch")), "vidiq_volume": _num(d.get("volume")),
                   "vidiq_competition": _num(d.get("competition")), "vidiq_overall": _num(d.get("overall")),
                   "vidiq_country": _num(d.get("countryVolume")), "vidiq_at": now_iso()})
    if skipped:
        state["error"] = "; ".join(filter(None, [state["error"], f"bỏ qua {len(skipped)} keyword: {skipped[0][:200]}"]))


def _run_trends(todo: list[str]) -> None:
    """Every comparison holds the guests' anchor; keywords far below it are compared again with a low anchor."""
    cfg, note = yt_trends.settings(), _trends_note()
    cli = yt_trends.Client(cfg["geo"], cfg["time"], report=state)

    def save(kw: str, v: float) -> None:
        _save(kw, {"trends": round(v, 2), "trends_note": note, "trends_at": now_iso()})

    def means(anchor: str, batch: list[str]) -> list[float]:
        state["message"] = "Google Trends: " + ", ".join(batch)
        return cli.means([anchor] + batch)

    anchor, redo_low, redo_high, scored = cfg["anchor"], [], [], {}
    if kw_norm(anchor) in todo:
        save(kw_norm(anchor), 100.0)
        todo = [k for k in todo if k != kw_norm(anchor)]
    for i in range(0, len(todo), 4):
        batch = todo[i:i + 4]
        a, *vals = means(anchor, batch)
        for kw, v in zip(batch, vals):
            if a < yt_trends.LOW:
                redo_high.append(kw)
            elif v < yt_trends.LOW:
                redo_low.append(kw)
            else:
                scored[kw] = v / a * 100
                save(kw, scored[kw])
    for kw in redo_high:
        a, v = means(anchor, [kw])
        if v < yt_trends.LOW:                      # it was only squashed by a bigger keyword of its batch
            redo_low.append(kw)
        else:
            save(kw, v / max(a, 0.5) * 100)
    if not redo_low:
        return
    g = db.row("SELECT name, yt_trend FROM guests WHERE yt_trend BETWEEN 3 AND 20 AND yt_trend_note=? "
               "ORDER BY ABS(yt_trend-6)", (note,))
    low = (yt_trends.search_term(g["name"]), g["yt_trend"]) if g else \
        min(((k, s) for k, s in scored.items() if s <= 30), key=lambda x: abs(x[1] - 6), default=None)
    for i in range(0, len(redo_low), 4):
        batch = redo_low[i:i + 4]
        m = means(low[0], batch) if low else [0.0] * 5
        for kw, v in zip(batch, m[1:]):
            save(kw, v / m[0] * low[1] if m[0] > 0 else 0.0)


def _run(todo: list[str], src: str) -> None:
    try:
        (_run_vidiq if src == "vidiq" else _run_trends)(todo)
        state["message"] = f"xong {state['done']}/{state['total']} keyword"
    except (VidiqError, yt_trends.RateLimited) as e:
        state["error"] = f"{e}. Đã lưu {state['done']}/{state['total']} keyword, bấm đo lại để đo tiếp phần còn thiếu."
    except Exception as e:  # noqa: BLE001
        log.exception("keyword volume run failed")
        state["error"] = f"đo lượng tìm kiếm lỗi: {e}. Đã lưu {state['done']}/{state['total']} keyword."
    finally:
        state.update(running=False, finished_at=now_iso())


def todo_for(episode_id: str = "", ids: Optional[list[int]] = None, force: bool = False) -> list[str]:
    """Distinct core keywords of an episode's highlights (or of the given segments) that still need measuring."""
    if episode_id:
        rs = db.rows("SELECT core_keyword FROM segments WHERE episode_id=? AND status!='archived' "
                     "AND (kind='highlight' OR parent_id IS NULL) ORDER BY rank", (episode_id,))
    else:
        ids = ids or []
        rs = []
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            rs += db.rows(f"SELECT core_keyword FROM segments WHERE id IN ({','.join('?' * len(part))})", part)
    kws = [k for k in dict.fromkeys(kw_norm(r["core_keyword"]) for r in rs) if k]
    done = {} if force else lookup(kws)
    return [k for k in kws if k not in done]


def estimate(todo: list[str]) -> dict:
    src = source()
    return {"n": len(todo), "source": src, "credits": len(todo) * CREDITS_PER_KEYWORD if src == "vidiq" else 0,
            "need_key": src == "vidiq" and not api_key()}


def start(todo: list[str]) -> dict:
    src = source()
    if src == "vidiq" and not api_key():
        return {"error": "chưa có API key vidIQ: dán key ở Cài đặt → Lượng tìm kiếm keyword"}
    with _lock:
        if state["running"]:
            return {"error": f"đang đo một lượt khác ({state['done']}/{state['total']}), chờ xong rồi bấm lại"}
        if src == "trends" and yt_trends.state["running"]:
            return {"error": "Google Trends đang đo khách mời, chờ xong rồi bấm lại"}
        state.update(running=True, done=0, total=len(todo), message="bắt đầu…", error=None, source=src)
        threading.Thread(target=_run, args=(todo, src), name="kw-volume", daemon=True).start()
    return dict(state)


def status() -> dict:
    return dict(state)
