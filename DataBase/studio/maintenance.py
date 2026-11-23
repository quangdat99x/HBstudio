"""Backup, reset and restore of the Studio database; deleting and restoring single segments.

Reset removes every episode, segment, transcript line, job and log row but keeps the settings (paths, models,
zoom parameters) and the theme taxonomy. A full copy of the database is written to backups/ first, and the
scratch folder work/ is moved there too, so a reset can always be undone with `hldb restore <file>`.
Media files on disk (videos, transcripts, cutlists, clips) are never touched.

Deleting a segment (episode page) sets its status to 'archived' instead of removing the row: the episode page,
search, cut and zoom skip it, and re-ingesting the cutlist (every "Chạy tiếp" does) keeps it hidden because the
upsert never overwrites status. Its clip files only move when asked, and then to the Windows Recycle Bin.
"""
from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path

from . import config, db
from .util import now_iso, send_to_trash

BACKUP_DIR = config.BASE_DIR / "backups"
DATA_TABLES = ["segment_titles", "segment_search", "segment_topics", "segment_themes", "segment_entities", "compilation_items",
               "publications", "compilations", "transcript_lines", "segments", "episodes", "topics", "entities",
               "job_events", "jobs", "ingest_log"]


def backup_db(tag: str = "") -> Path:
    """Consistent online copy (SQLite backup API), safe while the Studio server is running."""
    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    dst = BACKUP_DIR / f"studio_{stamp}{'_' + tag if tag else ''}.db"
    src = db.connect()
    try:
        out = sqlite3.connect(str(dst))
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    return dst


def counts() -> dict:
    return {t: db.scalar(f"SELECT COUNT(*) FROM {t}") for t in
            ("episodes", "segments", "transcript_lines", "jobs", "topics", "entities", "themes", "settings")}


def reset_data(keep_themes: bool = True, move_work: bool = True) -> dict:
    before = counts()
    backup = backup_db("truoc_khi_lam_sach")
    conn = db.get_conn()
    with db.tx(conn) as c:
        for table in DATA_TABLES:
            c.execute(f"DELETE FROM {table}")
        if not keep_themes:
            c.execute("DELETE FROM themes")
        c.execute("INSERT INTO segments_fts(segments_fts) VALUES('rebuild')")
    try:
        conn.execute("VACUUM")
    except sqlite3.Error:
        pass
    moved = None
    if move_work and config.WORK_DIR.exists() and any(config.WORK_DIR.iterdir()):
        dst = BACKUP_DIR / f"work_{time.strftime('%Y%m%d_%H%M%S')}"
        dst.mkdir(parents=True, exist_ok=True)
        for p in list(config.WORK_DIR.iterdir()):
            try:
                shutil.move(str(p), str(dst / p.name))
            except OSError:
                pass
        moved = str(dst)
    return {"backup": str(backup), "work_moved_to": moved, "before": before, "after": counts()}


FILE_COLUMNS = ("clip_path", "clip_zoomed_path", "thumbnail_path")


def _with_hooks(ids: list[int]) -> list[dict]:
    """The given segments plus the hooks of every highlight among them (a hook is useless without its parent)."""
    ids = sorted({int(i) for i in ids})
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    return db.rows(f"SELECT * FROM segments WHERE id IN ({marks}) OR (kind='hook' AND parent_id IN ({marks})) "
                   "ORDER BY episode_id, COALESCE(rank, 999)", ids + ids)


def delete_segments(ids: list[int], trash_files: bool = False) -> dict:
    """Hide segments (and the hooks of deleted highlights) from Studio; optionally send their clips to the Recycle Bin."""
    from .search import rebuild_index
    rows = _with_hooks(ids)
    trashed, errors = [], []
    cleared: dict[int, list[str]] = {}
    if trash_files:                                    # outside the DB transaction: moving files can take a moment
        for s in rows:
            for col in FILE_COLUMNS:
                p = s.get(col)
                if not p:
                    continue
                try:
                    if Path(p).exists():
                        send_to_trash(Path(p))
                        trashed.append(Path(p).name)
                    cleared.setdefault(s["id"], []).append(col)
                except OSError as e:
                    errors.append(str(e))
    with db.tx() as c:
        for s in rows:
            cols = "".join(f"{col}=NULL, " for col in cleared.get(s["id"], []))
            c.execute(f"UPDATE segments SET status='archived', {cols}updated_at=? WHERE id=?", (now_iso(), s["id"]))
    if rows:
        rebuild_index([s["id"] for s in rows])
    return {"deleted": len(rows), "highlights": sum(s["kind"] == "highlight" for s in rows),
            "hooks": sum(s["kind"] == "hook" for s in rows), "trashed": trashed, "errors": errors}


def restore_segments(ids: list[int]) -> dict:
    """Undo delete_segments: the status follows the files that are still there, so the pipeline redoes the rest."""
    from .search import rebuild_index
    rows = [s for s in _with_hooks(ids) if s["status"] == "archived"]
    with db.tx() as c:
        for s in rows:
            if s["clip_zoomed_path"] and Path(s["clip_zoomed_path"]).exists():
                status = "zoomed"
            elif s["clip_path"] and Path(s["clip_path"]).exists():
                status = "cut"
            else:
                status = "selected"
            c.execute("UPDATE segments SET status=?, updated_at=? WHERE id=?", (status, now_iso(), s["id"]))
    if rows:
        rebuild_index([s["id"] for s in rows])
    return {"restored": len(rows), "missing_clips": sum(1 for s in rows if not (s["clip_path"] and Path(s["clip_path"]).exists()))}


# Rows of one episode's segments (children first: compilation_items, publications and docext_jobs have no cascade).
_SEGMENT_TABLES = ("segment_titles", "segment_search", "segment_topics", "segment_themes", "segment_entities",
                   "compilation_items", "publications", "docext_jobs")
# Rows keyed by the episode id. Compile jobs and topic scans are kept: they are other videos and read episodes
# through LEFT JOIN, so their old items only lose the guest name.
_EPISODE_TABLES = ("transcript_lines", "job_events", "jobs", "link_queue", "portable_imports", "episode_views")


def episode_files(ep: dict) -> list[Path]:
    """Every file and folder on disk that belongs to the episode only: full video and its sidecars (transcript …),
    cutlist, clip folder (clips, zoomed clips, thumbnails), documentary files of its segments and its work folders."""
    from .pipeline import cut as cut_stage
    from . import paths
    found: list[Path] = []

    def add(p) -> None:
        if p and Path(p).exists() and Path(p) not in found:
            found.append(Path(p))

    video = Path(ep["video_path"]) if ep.get("video_path") else None
    add(video)
    if video and video.parent.exists():
        for f in video.parent.iterdir():                    # <stem>.transcript.json, <stem>.srt …
            if f.is_file() and f.name.startswith(video.stem + "."):
                add(f)
    add(ep.get("transcript_path"))
    add(ep.get("cutlist_path"))
    roots = {paths.clips_dir().resolve(), paths.output_dir().resolve(), config.WORK_DIR.resolve()}
    if video:
        roots.add(video.parent.resolve())
    try:
        folder = cut_stage.episode_clip_folder(ep) if ep.get("video_path") or ep.get("clip_folder") else None
    except Exception:  # noqa: BLE001
        folder = None
    if folder and folder.is_dir() and folder.resolve() not in roots:   # never a shared root folder
        add(folder)
    segs = db.rows("SELECT * FROM segments WHERE episode_id=?", (ep["id"],))
    for s in segs:
        for col in (*FILE_COLUMNS, "cutlist_path"):
            add(s.get(col))
    ids = [s["id"] for s in segs]
    if ids:
        for d in db.rows(f"SELECT hooked_path, doc_path, final_path FROM docext_jobs WHERE segment_id IN "
                         f"({','.join('?' * len(ids))})", ids):
            for p in d.values():
                add(p)
    add(config.WORK_DIR / ep["id"])
    titles_dir = config.WORK_DIR / "titles"
    if titles_dir.is_dir():
        for d in titles_dir.glob(f"{ep['id']}_*"):           # work\titles\<episode>_<rank>
            add(d)
    # a file inside a folder that is trashed anyway needs no move of its own
    return [p for p in found if not any(q != p and q.is_dir() and q in p.parents for q in found)]


def delete_episode(episode_id: str) -> dict:
    """Delete an episode for good: its files go to the Recycle Bin, every database row of it is removed."""
    ep = db.row("SELECT * FROM episodes WHERE id=?", (episode_id.upper(),))
    if not ep:
        return {"error": f"không có tập {episode_id}"}
    busy = db.scalar("SELECT COUNT(*) FROM segment_titles t JOIN segments s ON s.id=t.segment_id "
                     "WHERE s.episode_id=? AND t.status IN ('queued','running')", (ep["id"],))
    if busy:
        return {"error": "tập này đang có lượt viết title/thumbnail, hủy lượt đó trước khi xóa"}
    trashed, errors = [], []
    for p in episode_files(ep):                         # outside the DB transaction: moving files can take a moment
        try:
            send_to_trash(p)
            trashed.append(str(p))
        except OSError as e:
            errors.append(f"{p.name}: {e}")
    if errors:      # keep the rows so the episode stays visible and the delete can be retried
        return {"error": "không chuyển được một số file vào Thùng rác, chưa xóa dữ liệu tập: " + "; ".join(errors),
                "trashed": trashed}
    ids = [r["id"] for r in db.rows("SELECT id FROM segments WHERE episode_id=?", (ep["id"],))]
    marks = ",".join("?" * len(ids))
    seeded = [r["id"] for r in db.rows(f"SELECT id FROM compile_jobs WHERE seed_segment_id IN ({marks})", ids)] if ids else []
    conn = db.get_conn()
    # compile_jobs.seed_segment_id is NOT NULL: a compilation opened by a clip of this episode keeps its row and its
    # built video (it is another video), it only cannot be rebuilt. The check is off for this one delete only.
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        _delete_rows(conn, ep["id"], ids, marks)
    finally:
        conn.execute("PRAGMA foreign_keys=ON")
    return {"ok": True, "episode": ep["id"], "segments": len(ids), "trashed": trashed, "compile_jobs_kept": seeded}


def _delete_rows(conn, episode_id: str, ids: list[int], marks: str) -> None:
    with db.tx(conn) as c:
        if ids:
            for t in _SEGMENT_TABLES:
                c.execute(f"DELETE FROM {t} WHERE segment_id IN ({marks})", ids)
            c.execute("DELETE FROM segments WHERE episode_id=?", (episode_id,))
        for t in _EPISODE_TABLES:
            if t == "job_events":
                c.execute("DELETE FROM job_events WHERE job_id IN (SELECT id FROM jobs WHERE episode_id=?)", (episode_id,))
            else:
                c.execute(f"DELETE FROM {t} WHERE episode_id=?", (episode_id,))
        c.execute("DELETE FROM episodes WHERE id=?", (episode_id,))
        c.execute("INSERT INTO segments_fts(segments_fts) VALUES('rebuild')")


def restore(backup_path: Path) -> dict:
    """Copy a backup back over the live database (a safety backup of the current state is taken first)."""
    backup_path = Path(backup_path)
    if not backup_path.exists():
        raise FileNotFoundError(backup_path)
    safety = backup_db("truoc_khi_khoi_phuc")
    src = sqlite3.connect(str(backup_path))
    try:
        dst = db.connect()
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return {"restored_from": str(backup_path), "safety_backup": str(safety), "now": counts()}
