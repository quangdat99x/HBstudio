"""Số lần mỗi đoạn highlight đã được dùng trong video tổng hợp (compile_video.py).

SỔ RIÊNG, KHÔNG GẮN VÀO DỰ ÁN: <media_root>\\Cutlists\\_highlight_usage.json (thư mục data của máy, cạnh các cutlist:
data gốc, luôn giữ). Xoá video tổng hợp (dòng compile_jobs, thư mục Output\\Tong-hop) hay cả studio.db cũng không
mất số đếm; chép thư mục data sang máy khác thì số đếm đi theo.

    {"version": 1, "videos": {"<máy>:compile:<job_id>:<created_at>": {
        "job_id": 12, "machine": "KINGOFPENTACLES", "title": "...", "built_at": "...", "final_path": "...",
        "clips": [{"episode_id": "JRE-2530", "start_sec": 812.0, "end_sec": 1290.0, "title": "...",
                   "segment_id": 1965}]}}}

MỐC "ĐÃ DÙNG": video tổng hợp dựng xong (file mp4 cuối đã ghi, compile_video._run_build). Một video = một mục: dựng
lại cùng video thì mục của nó được ghi đè bằng danh sách clip mới, không cộng thêm. Đổi đoạn (THAY THẾ) mà chưa dựng
lại thì số đếm chưa đổi: video trên đĩa vẫn là bản cũ.

ĐẾM: một đoạn (tập, bắt đầu, kết thúc) được tính là đã dùng trong một video khi video đó có clip cùng tập chồng lên
nó ít nhất OVERLAP (50 %) độ dài của đoạn ngắn hơn. Clip tổng hợp là đoạn Claude cắt từ transcript nên ít khi trùng
khít mốc của highlight trong cutlist; so theo độ chồng thì đúng cho cả hai. segment_id trong sổ chỉ là gợi ý của máy
đã ghi (id database khác nhau giữa các máy), không dùng để đếm.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from pathlib import Path

from . import db, paths
from .util import now_iso

log = logging.getLogger("studio.usage")

FILE_NAME = "_highlight_usage.json"
OVERLAP = 0.5
_lock = threading.RLock()
_cache: dict = {"sig": None, "data": None, "index": None}


def ledger_path() -> Path:
    return paths.cutlists_dir() / FILE_NAME


def machine() -> str:
    return os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "may"


def video_key(job: dict) -> str:
    """created_at kèm id: SQLite dùng lại id của dòng cuối đã xoá, created_at thì không trùng."""
    return f"{machine()}:compile:{job['id']}:{job.get('created_at') or ''}"


# ---------------------------------------------------------------- file
def _sig(p: Path):
    try:
        st = p.stat()
        return (str(p), st.st_size, st.st_mtime_ns)
    except OSError:
        return (str(p), None, None)


def _load() -> dict:
    p = ledger_path()
    sig = _sig(p)
    with _lock:
        if _cache["sig"] == sig and _cache["data"] is not None:
            return _cache["data"]
        data = {"version": 1, "videos": {}}
        if sig[1] is not None:
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("videos"), dict):
                    data = raw
            except (OSError, ValueError) as e:
                # never start over from an empty book on a file we could not read: that would wipe every count
                raise RuntimeError(f"không đọc được {p}: {e}") from e
        _cache.update(sig=sig, data=data, index=None)
        return data


def _save(data: dict) -> None:
    p = ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    with _lock:
        _cache.update(sig=_sig(p), data=data, index=None)


def _index() -> dict[str, list[tuple[float, float, str]]]:
    """episode_id -> [(start, end, video key)]"""
    data = _load()
    with _lock:
        if _cache["index"] is None:
            idx: dict[str, list] = {}
            for key, v in data["videos"].items():
                for c in v.get("clips") or []:
                    try:
                        idx.setdefault(c["episode_id"], []).append((float(c["start_sec"]), float(c["end_sec"]), key))
                    except (KeyError, TypeError, ValueError):
                        continue
            _cache["index"] = idx
        return _cache["index"]


# ---------------------------------------------------------------- count
def overlaps(a0: float, a1: float, b0: float, b1: float) -> bool:
    ov = min(a1, b1) - max(a0, b0)
    short = min(a1 - a0, b1 - b0)
    return ov > 0 and short > 0 and ov >= OVERLAP * short


def videos_using(episode_id: str, start: float, end: float) -> list[str]:
    """Keys of the built compilations that contain this passage (each video once)."""
    if not episode_id or start is None or end is None:
        return []
    out = []
    for s, e, key in _index().get(episode_id, ()):
        if key not in out and overlaps(float(start), float(end), s, e):
            out.append(key)
    return out


def _brief(key: str, this_key: str | None) -> dict:
    v = _load()["videos"].get(key) or {}
    return {"key": key, "job_id": v.get("job_id"), "title": v.get("title") or "", "built_at": v.get("built_at") or "",
            "this": key == this_key, "here": v.get("machine") == machine()}


def annotate(rows: list[dict], job: dict | None = None) -> list[dict]:
    """rows (episode_id, start_sec, end_sec) get used_n (number of built compilations that used the passage),
    used_in (those videos) and used_this (the current video is one of them). A ledger that cannot be read leaves
    used_n = None (the page shows '?') instead of a wrong 0."""
    this_key = video_key(job) if job else None
    try:
        _index()
    except RuntimeError as e:
        log.warning("%s", e)
        for r in rows:
            r.update(used_n=None, used_in=[], used_this=False)
        return rows
    for r in rows:
        keys = videos_using(r.get("episode_id"), r.get("start_sec"), r.get("end_sec"))
        r["used_in"] = [_brief(k, this_key) for k in keys]
        r["used_n"] = len(keys)
        r["used_this"] = this_key in keys
    return rows


# ---------------------------------------------------------------- record
def _segment_hint(episode_id: str, start: float, end: float) -> int | None:
    best, sid = 0.0, None
    for s in db.rows("SELECT id, start_sec, end_sec FROM segments WHERE episode_id=? AND kind='highlight' "
                     "AND start_sec IS NOT NULL AND end_sec IS NOT NULL", (episode_id,)):
        ov = min(end, s["end_sec"]) - max(start, s["start_sec"])
        if ov > best and overlaps(start, end, s["start_sec"], s["end_sec"]):
            best, sid = ov, s["id"]
    return sid


def _clip(c: dict) -> dict:
    st, en = float(c["start_sec"]), float(c["end_sec"])
    return {"episode_id": c["episode_id"], "start_sec": round(st, 2), "end_sec": round(en, 2),
            "title": (c.get("title") or "")[:200], "segment_id": _segment_hint(c["episode_id"], st, en)}


def record(job: dict, clips: list[dict], final_path: str | None = None, built_at: str | None = None,
           overwrite: bool = True, source: str = "build") -> bool:
    """Write the clips of one built compilation. overwrite=False keeps an entry that is already there (backfill).
    Returns True when the book changed."""
    key = video_key(job)
    clips = [_clip(c) for c in clips if c.get("episode_id") and c.get("start_sec") is not None
             and c.get("end_sec") is not None]
    with _lock:
        data = _load()
        if key in data["videos"] and not overwrite:
            return False
        data["videos"][key] = {"job_id": job["id"], "machine": machine(),
                               "title": job.get("title_en") or job.get("topic_en") or "",
                               "built_at": built_at or now_iso(), "final_path": final_path or job.get("final_path") or "",
                               "recorded_at": now_iso(), "source": source, "clips": clips}
        _save(data)
    return True


def record_build(job_id: int, plan_clips: list[dict], final_path: str) -> None:
    """compile_video._run_build calls this once the final mp4 is written. Never fails the build."""
    try:
        job = db.row("SELECT * FROM compile_jobs WHERE id=?", (job_id,))
        if job and record(job, plan_clips, final_path=final_path):
            log.info("usage: compile %s recorded %d clips", job_id, len(plan_clips))
    except Exception:  # noqa: BLE001
        log.exception("usage: could not record compile %s", job_id)


# ---------------------------------------------------------------- backfill from the videos already built
def _hms(t: str) -> float | None:
    m = re.fullmatch(r"(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)", str(t or "").strip())
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else None


def _clips_of_built(job: dict) -> tuple[list[dict], str]:
    """Clips that are really in the video on disk: the compilation_<slug>.json written next to the mp4 at build time
    (same slug as the mp4), else the included items of the arc in the database."""
    fp = Path(job["final_path"])
    manifest = fp.with_name(f"compilation_{fp.stem}.json")
    if manifest.is_file():
        try:
            arc = json.loads(manifest.read_text(encoding="utf-8")).get("arc") or []
            clips = [{"episode_id": a.get("episode_id"), "start_sec": _hms(a.get("start")), "end_sec": _hms(a.get("end")),
                      "title": a.get("title")} for a in arc]
            if clips and all(c["episode_id"] and c["start_sec"] is not None and c["end_sec"] is not None for c in clips):
                return clips, "manifest"
        except (OSError, ValueError, AttributeError):
            pass
    its = db.rows("SELECT episode_id, start_sec, end_sec, title FROM compile_items WHERE job_id=? AND included=1 "
                  "ORDER BY ord", (job["id"],))
    return its, "database"


def backfill() -> dict:
    """Every compilation of this machine's database that has a built video and is not in the book yet. Idempotent:
    an entry already in the book is never touched (it was written when the video was built)."""
    added, skipped, by = 0, 0, {"manifest": 0, "database": 0}
    for job in db.rows("SELECT * FROM compile_jobs WHERE final_path IS NOT NULL AND final_path!='' ORDER BY id"):
        if video_key(job) in _load()["videos"]:
            skipped += 1
            continue
        clips, how = _clips_of_built(job)
        if not clips:
            continue
        if record(job, clips, built_at=job.get("updated_at"), overwrite=False, source=f"backfill:{how}"):
            added += 1
            by[how] += 1
    if added:
        log.info("usage backfill: %d compilations added (%s)", added, by)
    return {"added": added, "already": skipped, "from": by, "file": str(ledger_path())}


def summary() -> dict:
    data = _load()
    vids = data["videos"]
    return {"videos": len(vids), "clips": sum(len(v.get("clips") or []) for v in vids.values()),
            "file": str(ledger_path())}
