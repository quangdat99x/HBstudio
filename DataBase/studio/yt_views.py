"""View count of an episode's original video on YouTube, read on demand ("🔄 Cập nhật video" on the episode page).

Which video: the link saved on the episode (episodes.youtube_id) or, the first time, the link it came in with: the Link
queue row of the episode, else the Youtube Downloader's history.csv (matched on the downloaded file name or the
title). Nothing found, or the wrong video → paste the link on the episode page; that link is kept from then on.

Reading: yt-dlp -J --skip-download on that one video (no download, one request), in the Python that imports yt_dlp
(config.cutter_python, same as channel_watch). Every reading is a row of `episode_views`, so the page can show the
gain since the previous one.
"""
from __future__ import annotations

import csv
import json
import re
import subprocess
from pathlib import Path
from typing import Optional

from . import config, db
from .util import now_iso, youtube_video_id

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def ensure_schema(conn) -> None:
    with conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS episode_views (
            id          INTEGER PRIMARY KEY,
            episode_id  TEXT NOT NULL,
            video_id    TEXT NOT NULL,
            views       INTEGER,
            likes       INTEGER,
            comments    INTEGER,
            title       TEXT,
            channel     TEXT,
            upload_date TEXT,
            fetched_at  TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_episode_views_ep ON episode_views(episode_id, id);
        """)
    existing = {r[1] for r in conn.execute("PRAGMA table_info(episodes)")}
    if "youtube_id" not in existing:
        with conn:
            conn.execute("ALTER TABLE episodes ADD COLUMN youtube_id TEXT")


def _norm(s: Optional[str]) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _history() -> list[dict]:
    try:
        with open(config.DOWNLOADER_DIR / "history.csv", "r", encoding="utf-8", newline="") as f:
            return [r for r in csv.DictReader(f) if r.get("video_id")]
    except OSError:
        return []


def find_video_id(ep: dict) -> tuple[Optional[str], str]:
    """(video id, where it came from) of the episode's original video, None when nothing on this machine knows it."""
    if ep.get("youtube_id"):
        return ep["youtube_id"], "link đã lưu"
    vid = db.scalar("SELECT video_id FROM link_queue WHERE episode_id=? AND video_id IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                    (ep["id"],))
    if vid and _ID_RE.match(vid):
        return vid, "hàng đợi link"
    names = {_norm(Path(p).stem) for p in (ep.get("source_video"), ep.get("video_path")) if p} - {""}
    if names:
        for r in reversed(_history()):                        # newest download first
            if _norm(Path(r.get("filepath") or "").stem) in names or _norm(r.get("title")) in names:
                return r["video_id"], "lịch sử Youtube Downloader"
    return None, ""


def set_link(episode_id: str, url: str) -> dict:
    url = (url or "").strip()
    vid = youtube_video_id(url) or (url if _ID_RE.match(url) else None)
    if not vid:
        return {"error": "không nhận ra link video YouTube (cần youtube.com/watch?v=... hoặc youtu.be/...)"}
    with db.tx() as c:
        c.execute("UPDATE episodes SET youtube_id=? WHERE id=?", (vid, episode_id))
    return {"ok": True, "video_id": vid}


def _read(video_id: str) -> dict:
    py = config.cutter_python(config.PY_MODULES_YTDLP)
    if py is None:
        raise RuntimeError("Không đọc được YouTube: " + config.python_missing(config.PY_MODULES_YTDLP))
    cmd = [str(py), "-m", "yt_dlp", "-J", "--skip-download", "--no-playlist", "--no-warnings",
           "--ignore-no-formats-error", f"https://www.youtube.com/watch?v={video_id}"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise RuntimeError("yt-dlp quá 2 phút không trả thông tin video")
    if out.returncode != 0 or not out.stdout.strip():
        err = (out.stderr or "").strip().splitlines()
        raise RuntimeError("yt-dlp không đọc được video: " + (err[-1] if err else f"mã {out.returncode}"))
    return json.loads(out.stdout)


def refresh(episode_id: str) -> dict:
    """Read the view count now and keep it as a new row."""
    ep = db.row("SELECT * FROM episodes WHERE id=?", (episode_id,))
    if not ep:
        return {"error": f"không có tập {episode_id}"}
    vid, source = find_video_id(ep)
    if not vid:
        return {"error": "chưa biết video gốc của tập này trên YouTube: dán link video vào ô bên cạnh nút rồi bấm lại"}
    try:
        d = _read(vid)
    except (RuntimeError, ValueError) as e:
        return {"error": str(e), "video_id": vid}
    if d.get("view_count") is None:
        return {"error": "YouTube không trả số view của video này", "video_id": vid}
    row = {"episode_id": ep["id"], "video_id": vid, "views": d.get("view_count"), "likes": d.get("like_count"),
           "comments": d.get("comment_count"), "title": d.get("title"), "channel": d.get("channel") or d.get("uploader"),
           "upload_date": d.get("upload_date"), "fetched_at": now_iso()}
    with db.tx() as c:
        c.execute("UPDATE episodes SET youtube_id=? WHERE id=?", (vid, ep["id"]))    # keep the link that worked
        c.execute(f"INSERT INTO episode_views({', '.join(row)}) VALUES({', '.join('?' * len(row))})", list(row.values()))
    return dict(latest(ep["id"]) or {}, ok=True, source=source)


def latest(episode_id: str) -> Optional[dict]:
    """Newest reading plus the gain since the reading before it (None = never read)."""
    rows = db.rows("SELECT * FROM episode_views WHERE episode_id=? ORDER BY id DESC LIMIT 2", (episode_id,))
    if not rows:
        return None
    cur = dict(rows[0])
    cur["url"] = f"https://www.youtube.com/watch?v={cur['video_id']}"
    if len(rows) > 1 and rows[1]["video_id"] == cur["video_id"] and rows[1]["views"] is not None:
        cur["gain"] = (cur["views"] or 0) - rows[1]["views"]
        cur["prev_at"] = rows[1]["fetched_at"]
    ud = cur.get("upload_date") or ""
    cur["upload_vi"] = f"{ud[6:8]}/{ud[4:6]}/{ud[:4]}" if len(ud) == 8 else ""
    return cur
