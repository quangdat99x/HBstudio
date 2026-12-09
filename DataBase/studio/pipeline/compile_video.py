"""Video tổng hợp: one highlight the user picked becomes the opening of a long compilation on the same topic.

PRIORITY TIERS: everything is anchored on the seed's core keyword (segments.core_keyword). Tier 1 = passages on the
core keyword itself, tier 2 = the near topic around it, tier 3 = wider topics the narration can branch out to.
The scan reads tier 1 first and widens tier by tier; the arc puts tier 1 right after the seed and widens towards the end.

1. topic    : Claude reads the seed highlight (title, summary, transcript, core keyword) and names the topic + English
              filter keywords in three tiers (core / near / wide).
2. scan     : the keyword filter of topic_scan runs over EVERY full transcript (free, local); every window gets the tier
              of the closest keyword it matches. Claude reads the windows tier by tier (in batches, no tools) and returns
              self-contained passages, each with its own tier read from the content; the scan stops widening once the
              pool is compile_pool_factor × the requested length.
   SHOW BALANCE: every main show the job reads is an equal source (only role=support shows are supplementary), and
   no show may take more than compile_max_show_share % of the clip time. Inside each tier the windows of a show above
   that share are read one tier later (after the balanced windows of the next tier), only while the pool is still short.
3. arrange  : Claude builds the arc. The seed is clip 1, then tier 1, tier 2, tier 3 clips (escalating inside each
              tier), total length ≈ the duration the user asked for (30, 60, 90 min...). It writes the narration in English as
              ElevenLabs v3 prompts (audio tags): an intro after the seed clip, one bridge between every pair of
              clips, a short outro. The job stops at "review": the user edits text, drops or adds clips.
4. build    : narration through Creater Vid's gen.py (its ElevenLabs key and English voice). Every clip is a ZOOMED
              one: the zoomed clip of a highlight that contains it, else the passage is cut and sent to Podcast Zoom
              first (compile_require_zoom). Clips are cut from that zoomed file with ffmpeg, narration shown as a card over
              a blurred frame of the next clip, everything normalised (1080p30, AAC 48k, loudnorm) and joined into
              one mp4 + chapters.txt + compilation manifest + cut_multi cutlist.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .. import config, db, eleven, highlight_usage, paths, podcasts
from ..util import ffprobe_duration, media_ok, now_iso, sec_to_hms, slugify, write_json
from . import claude_runner, topic_scan

log = logging.getLogger("studio.compile")

OUT_DIR_NAME = "_tong-hop"
CREATER_DIR = config.TOOLS_ROOT / "Creater Vid"
CREATER_PY = CREATER_DIR / ".venv" / "Scripts" / "python.exe"
GEN_PY = CREATER_DIR / "gen.py"
W, H, FPS = 1920, 1080, 30
WORDS_PER_SEC = 2.6            # narration pace used to budget the clip time
FONT = Path(r"C:\Windows\Fonts\georgia.ttf")
_TAG = re.compile(r"\[[^\]\n]{1,40}\]")
_NO_WIN = 0x08000000 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0

_threads: dict[int, threading.Thread] = {}
_stop: set[int] = set()
_encoder: list[str] | None = None

TIERS = {1: "lõi", 2: "gần", 3: "mở rộng"}
_TIER_KEYS = {1: "keywords_core", 2: "keywords_near", 3: "keywords_wide"}


# ---------------------------------------------------------------- priority tiers
def keyword_tiers(job: dict) -> dict[int, list[str]]:
    """{1: [...], 2: [...], 3: [...]} of the job; {0: every keyword} for a job without tiers (old job, or the user
    rescanned with one plain keyword list)."""
    try:
        raw = json.loads(job.get("keyword_tiers") or "null")
    except ValueError:
        raw = None
    tiers = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            kws = topic_scan.parse_keywords(", ".join(map(str, v)) if isinstance(v, list) else str(v or ""))
            if str(k) in ("1", "2", "3") and kws:
                tiers[int(k)] = kws
    if tiers:
        return dict(sorted(tiers.items()))
    kws = topic_scan.parse_keywords(job.get("keywords") or "")
    return {0: kws} if kws else {}


def _save_tiers(job_id: int, tiers: dict[int, list[str]]) -> None:
    """Store the tiers (deduplicated: a keyword stays in its closest tier) and the flat list the scan filters with."""
    seen, clean = set(), {}
    for t in sorted(tiers):
        kws = [k for k in tiers[t] if k.lower() not in seen and not seen.add(k.lower())]
        if kws:
            clean[t] = kws
    if set(clean) <= {0}:
        _set(job_id, keyword_tiers=None, keywords=", ".join(clean.get(0, [])))
    else:
        _set(job_id, keyword_tiers=json.dumps({str(t): v for t, v in clean.items() if t}, ensure_ascii=False),
             keywords=", ".join(k for t in clean for k in clean[t]))


def _tier(v, default: int | None = None) -> int | None:
    try:
        return min(3, max(1, int(v)))
    except (TypeError, ValueError):
        return default


def core_keyword(job: dict, s: dict | None = None) -> str:
    return (job.get("core_keyword") or (s or {}).get("core_keyword") or "").strip()


# ---------------------------------------------------------------- small helpers
def _set(job_id: int, **cols) -> None:
    cols["updated_at"] = now_iso()
    with db.tx() as c:
        c.execute(f"UPDATE compile_jobs SET {', '.join(f'{k}=?' for k in cols)} WHERE id=?", (*cols.values(), job_id))


def _note(job_id: int, kind: str, what: str, body: str = "") -> None:
    """🔔 for a compile job (review = the arc waits for the user, done = mp4 built, error)."""
    from .. import notify
    if kind == "error" and job_id in _stop:                # stopped by the user: no alarm
        return
    j = db.row("SELECT topic_vi, topic_en FROM compile_jobs WHERE id=?", (job_id,)) or {}
    name = (j.get("topic_vi") or j.get("topic_en") or f"#{job_id}")[:90]
    if kind != "review":
        notify.resolve(f"compile-review:{job_id}")
    notify.notify(kind, f"{what}: {name}", body, f"/compile/{job_id}",
                  key=f"compile-review:{job_id}" if kind == "review" else None)


def _progress(job_id: int, msg: str) -> None:
    _set(job_id, progress_msg=msg)


def _check_stop(job_id: int) -> None:
    if job_id in _stop:
        raise RuntimeError("dừng theo yêu cầu")


def _parse_obj(text: str) -> dict:
    m = re.findall(r"```json\s*(.*?)```", text or "", re.S)
    raw = m[-1] if m else (text or "")
    a, b = raw.find("{"), raw.rfind("}")
    if a < 0 or b < a:
        raise ValueError("Claude không trả về khối JSON")
    return json.loads(raw[a:b + 1])


def _claude(job_id: int, prompt: str, step: str, model: str, effort: str, runs: list,
            env_extra: dict | None = None, abort: threading.Event | None = None) -> str:
    work = work_dir(job_id)
    res = claude_runner.run(prompt, cwd=config.BASE_DIR, tools="", isolated=True, max_turns=2, timeout=3600,
                            permission_mode="dontAsk", model=model or None, effort=effort or None,
                            log_path=work / f"{step}.jsonl", env_extra=env_extra,
                            stop_flag=lambda: job_id in _stop or bool(abort and abort.is_set()))
    runs.append(res)
    (work / f"{step}.md").write_text(res.get("text") or "", encoding="utf-8")
    if not res.get("ok"):
        raise RuntimeError(f"{step}: {res.get('error')}")
    return res.get("result") or res.get("text") or ""


def _add_usage(job_id: int, runs: list) -> None:
    job = get_job(job_id) or {}
    merged = claude_runner.merge_runs(runs)
    _set(job_id, cost_usd=round(float(job.get("cost_usd") or 0) + float(merged.get("cost_usd") or 0), 4))


def _lines(episode_id: str, start: float, end: float) -> list[tuple]:
    return [(r["start_sec"], r["end_sec"], r["text"]) for r in db.rows(
        "SELECT start_sec, end_sec, text FROM transcript_lines WHERE episode_id=? AND start_sec>=? AND start_sec<=? "
        "ORDER BY seq", (episode_id, start - 1, end))]


def _say_text(text: str) -> str:
    """Narration as shown on screen: no audio tags, no doubled spaces."""
    return re.sub(r"\s+", " ", _TAG.sub("", text or "")).strip()


def _words(text: str) -> int:
    return len(_say_text(text).split())


def work_dir(job_id: int) -> Path:
    p = config.WORK_DIR / "compile" / str(job_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def out_dir(job: dict) -> Path:
    return paths.tonghop_dir() / f"video-{job['id']}-{slugify(job.get('topic_en') or 'tong-hop', 40)}"


# ---------------------------------------------------------------- reads for the UI
def get_job(job_id: int) -> dict | None:
    j = db.row("SELECT * FROM compile_jobs WHERE id=?", (job_id,))
    if j:
        j["resume_stage"] = resume_stage(j)
    return j


def resume_stage(j: dict) -> str | None:
    """Step ▶ Chạy tiếp starts from: failed_stage, or for a job that failed before that column existed, read from
    its status and error. None = nothing to resume (running, or finished without error)."""
    if j.get("status") in ("queued", "topic", "scanning", "arranging", "building"):
        return None
    if j.get("failed_stage"):
        return j["failed_stage"]
    if not j.get("error"):
        return None
    if str(j["error"]).startswith("dựng lỗi"):
        return "build"
    if j.get("status") == "review":
        return "arrange"
    return "scan" if j.get("keywords") else "topic"


def _src(r: dict) -> None:
    """r["src"]: show of the clip (with the episode title for the support library), for prompts and pages."""
    r["src"] = podcasts.source_label(r.get("podcast_id"), r.get("ep_title"))


def items(job_id: int) -> list[dict]:
    rows = db.rows("SELECT i.*, c.tier, e.guest, e.podcast_id, COALESCE(e.title, e.source_video) AS ep_title "
                   "FROM compile_items i LEFT JOIN compile_candidates c ON c.id=i.cand_id "
                   "LEFT JOIN episodes e ON e.id=i.episode_id WHERE i.job_id=? ORDER BY i.ord", (job_id,))
    for r in rows:
        _src(r)
        r["start_hms"], r["end_hms"] = sec_to_hms(r["start_sec"]), sec_to_hms(r["end_sec"])
        r["dur"] = round(r["end_sec"] - r["start_sec"])
        r["bridge_words"] = _words(r.get("bridge_text") or "")
    return rows


def candidates(job_id: int, unused_only: bool = False) -> list[dict]:
    rows = db.rows("SELECT c.*, e.guest, e.podcast_id, COALESCE(e.title, e.source_video) AS ep_title "
                   "FROM compile_candidates c LEFT JOIN episodes e ON e.id=c.episode_id "
                   "WHERE job_id=? ORDER BY COALESCE(tier, 9), score DESC, id", (job_id,))
    for r in rows:
        _src(r)
    used = {r["cand_id"] for r in db.rows("SELECT cand_id FROM compile_items WHERE job_id=? AND included=1", (job_id,))}
    out = []
    for r in rows:
        r["start_hms"], r["end_hms"] = sec_to_hms(r["start_sec"]), sec_to_hms(r["end_sec"])
        r["dur"] = round(r["end_sec"] - r["start_sec"])
        r["used"] = r["id"] in used
        if not (unused_only and r["used"]):
            out.append(r)
    return out


def totals(job: dict) -> dict:
    its = [i for i in items(job["id"]) if i["included"]]
    clip_sec = sum(i["dur"] for i in its)
    words = _words(job.get("intro_text") or "") + _words(job.get("outro_text") or "") + \
        sum(_words(i.get("bridge_text") or "") for i in its[:-1])
    narr_sec = round(words / WORDS_PER_SEC) + 2 * (len(its) + 1)
    return {"clips": len(its), "clip_sec": clip_sec, "narr_sec": narr_sec, "total_sec": clip_sec + narr_sec,
            "target_sec": int(job["target_min"] or 0) * 60,
            "episodes": len({i["episode_id"] for i in its}), "guests": len({i.get("guest") for i in its if i.get("guest")})}


def list_jobs(limit: int = 40) -> list[dict]:
    jobs = db.rows("SELECT j.*, s.title AS seed_title FROM compile_jobs j LEFT JOIN segments s ON s.id=j.seed_segment_id "
                   "ORDER BY j.id DESC LIMIT ?", (limit,))
    for j in jobs:
        j["totals"] = totals(j)
        j["resume_stage"] = resume_stage(j)
    return jobs


def busy(job_id: int) -> bool:
    t = _threads.get(job_id)
    return bool(t and t.is_alive())


# ---------------------------------------------------------------- start
def default_sources(episode_id: str) -> list[str]:
    """Shows a compilation reads by default: the seed's own show plus every support show (the supplementary library)."""
    own = podcasts.for_episode(episode_id)["id"]
    return [own] + [p for p in podcasts.support_ids() if p != own]


def sources(job: dict, s: dict) -> list[str]:
    return podcasts.split_ids(job.get("podcast_ids")) or [_prof(s)["id"]]


def create(seed_segment_id: int, target_min: int, note: str = "", podcast_ids=None) -> dict:
    seed = db.row("SELECT s.*, e.guest FROM segments s JOIN episodes e ON e.id=s.episode_id WHERE s.id=?",
                  (seed_segment_id,))
    if not seed:
        return {"error": "không có đoạn này"}
    if seed["start_sec"] is None or seed["end_sec"] is None:
        return {"error": "đoạn này không có mốc thời gian nên không dựng được"}
    if not 5 <= int(target_min or 0) <= 600:
        return {"error": "thời lượng phải từ 5 đến 600 phút"}
    seed_min = (seed["end_sec"] - seed["start_sec"]) / 60
    if int(target_min) < seed_min + 3:
        return {"error": f"đoạn mở đầu đã dài {seed_min:.0f} phút: chọn thời lượng từ {int(seed_min) + 5} phút trở lên"}
    src = topic_scan.resolve_source(seed["episode_id"], seed["start_sec"], seed["end_sec"])
    if src["kind"] == "missing":
        return {"error": "video gốc của đoạn này đã xoá và không còn clip nào chứa nó"}
    own = podcasts.for_episode(seed["episode_id"])["id"]
    if podcast_ids is None:
        pods = default_sources(seed["episode_id"])
    else:
        pods = podcasts.split_ids(",".join(podcast_ids) if isinstance(podcast_ids, (list, tuple)) else podcast_ids)
    if own not in pods:
        pods.insert(0, own)                            # the seed's own show is always the backbone
    with db.tx() as c:
        job_id = c.execute("INSERT INTO compile_jobs(seed_segment_id, target_min, note, status, progress_msg, cost_usd, "
                           "created_at, updated_at, podcast_ids) VALUES(?,?,?,?,?,?,?,?,?)",
                           (seed_segment_id, int(target_min), (note or "").strip()[:2000], "queued", "đang chờ",
                            0, now_iso(), now_iso(), ",".join(pods))).lastrowid
    _start(job_id, _run_plan)
    return {"ok": True, "id": job_id}


def _start(job_id: int, target, *args) -> dict:
    if busy(job_id):
        return {"error": "video này đang chạy"}
    _stop.discard(job_id)
    t = threading.Thread(target=target, args=(job_id, *args), name=f"compile-{job_id}", daemon=True)
    _threads[job_id] = t
    t.start()
    return {"ok": True}


STAGES = {"topic": "xác định chủ đề", "scan": "quét transcript", "arrange": "dựng mạch", "build": "dựng video"}


def resume(job_id: int) -> dict:
    """▶ Chạy tiếp: start again from the step that failed or was stopped (failed_stage). Every step keeps what it
    already finished: scan batches already read are reused, narration mp3 / zoomed clips / cut parts on disk too."""
    job = get_job(job_id)
    if not job:
        return {"error": "không có video này"}
    if busy(job_id):
        return {"error": "video này đang chạy"}
    stage = job.get("resume_stage")
    if not stage:
        return {"error": "video này không có bước nào dừng giữa chừng"}
    if stage == "build":
        res = build(job_id)
    elif stage == "arrange" and db.scalar("SELECT COUNT(*) FROM compile_candidates WHERE job_id=?", (job_id,)):
        res = _start(job_id, _run_arrange_only, "")
    else:                       # topic, scan (or arrange without candidates): topic is skipped when it was done
        res = _start(job_id, _run_plan, False, True)
    if res.get("ok"):
        res["message"] = f"chạy tiếp từ bước {STAGES.get(stage, stage)}"
    return res


def stop(job_id: int) -> dict:
    _stop.add(job_id)
    return {"message": "đã gửi lệnh dừng"}


def rearrange(job_id: int, feedback: str = "") -> dict:
    job = get_job(job_id)
    if not job or not db.scalar("SELECT COUNT(*) FROM compile_candidates WHERE job_id=?", (job_id,)):
        return {"error": "chưa có ứng viên để dựng lại mạch"}
    return _start(job_id, _run_arrange_only, (feedback or "").strip()[:3000])


def rescan(job_id: int, keywords: str = "", tiers: dict | None = None, core: str | None = None) -> dict:
    """Rescan with the user's keywords: `tiers` {1|2|3: "kw, kw"} keeps the priority tiers, a plain `keywords`
    string is one untiered set. `core` edits the core keyword the arc and title are anchored on."""
    if busy(job_id):
        return {"error": "video này đang chạy"}
    if core is not None and core.strip():
        _set(job_id, core_keyword=core.strip()[:120])
    parsed = {t: topic_scan.parse_keywords(str((tiers or {}).get(str(t)) or (tiers or {}).get(t) or ""))
              for t in (1, 2, 3)}
    if any(parsed.values()):
        _save_tiers(job_id, {t: v for t, v in parsed.items() if v})
    elif keywords.strip():
        _save_tiers(job_id, {0: topic_scan.parse_keywords(keywords)})
    return _start(job_id, _run_plan, True)


def build(job_id: int) -> dict:
    job = get_job(job_id)
    if not job or job["status"] not in ("review", "done", "failed"):
        return {"error": "chỉ dựng được sau khi mạch đã sẵn sàng"}
    if not db.scalar("SELECT COUNT(*) FROM compile_items WHERE job_id=? AND included=1", (job_id,)):
        return {"error": "chưa có đoạn nào trong mạch"}
    return _start(job_id, _run_build)


# ---------------------------------------------------------------- step 1: topic
def _seed(job: dict) -> dict:
    s = db.row("SELECT s.*, e.guest FROM segments s JOIN episodes e ON e.id=s.episode_id WHERE s.id=?",
               (job["seed_segment_id"],))
    if not s:
        raise RuntimeError("đoạn mở đầu của video tổng hợp này đã bị xóa cùng tập của nó, không dựng lại được")
    s["themes"] = [t[0] for t in db.get_conn().execute(
        "SELECT t.name FROM segment_topics st JOIN topics t ON t.id=st.topic_id WHERE st.segment_id=?", (s["id"],))]
    s["lines"] = _lines(s["episode_id"], s["start_sec"], s["end_sec"])
    return s


def _seed_text(s: dict, limit: int = 24000) -> str:
    body = "\n".join(f"[{sec_to_hms(a)}] {t.strip()}" for a, _, t in s["lines"])
    if len(body) > limit:
        body = body[:limit // 2] + "\n[…]\n" + body[-limit // 2:]
    return "\n".join([
        f"Tập: {s['episode_id']} · khách: {s.get('guest') or '?'} · {sec_to_hms(s['start_sec'])} → {sec_to_hms(s['end_sec'])}",
        f"Title: {s['title']}",
        f"Hook: {s.get('hook_en') or ''}",
        f"Summary: {s.get('summary_en') or s.get('summary_vi') or ''}",
        f"Keyword: {s.get('core_keyword') or ''} · themes: {', '.join(s['themes'])}",
        "Transcript:", body,
    ])


def _prof(s: dict) -> dict:
    """Profile of the seed's show: a compilation stays inside that show."""
    return podcasts.for_episode(s["episode_id"])


def _topic_prompt(s: dict, note: str) -> str:
    core = (s.get("core_keyword") or "").strip()
    return "\n".join([
        f"Người dùng chọn đoạn highlight podcast {_prof(s)['name']} (host {_prof(s)['host']}) dưới đây làm MỞ ĐẦU cho một video TỔNG HỢP dài, gồm nhiều đoạn "
        "từ các tập khác cùng chủ đề. Xác định chủ đề để đi tìm các đoạn liên quan trong toàn bộ transcript.",
        f"Ghi chú của người dùng (ưu tiên cao nhất): {note}" if note else "",
        "",
        "TRỤC CỦA VIDEO = KEYWORD HẠT NHÂN của đoạn mở đầu"
        + (f": «{core}» (đã chọn sẵn trong kho, giữ nguyên)." if core else
           ": đoạn này chưa có, tự đặt một cụm 2-4 từ tiếng Anh mà khán giả gõ tìm, đúng ý chính của đoạn."),
        "- topic_en và angle_vi xoay quanh keyword hạt nhân, KHÔNG gộp mọi thứ đoạn mở đầu nhắc tới. Đoạn mở đầu nói "
        "nhiều chuyện (title có '&', rẽ sang chủ đề khác) thì chủ đề là phần khớp keyword hạt nhân; phần còn lại chỉ "
        "là chỗ mạch có thể mở rộng ra ở cuối video (tầng 3).",
        "- Video đi từ gần đến xa: ngay sau đoạn mở đầu là các đoạn nói ĐÚNG keyword hạt nhân, rồi chủ đề gần, cuối "
        "cùng mới mở rộng sang chủ đề lân cận. angle_vi mô tả đúng hành trình đó.",
        "",
        "Từ khoá chia 3 TẦNG ƯU TIÊN (quét lần lượt tầng 1 → 2 → 3):",
        "- keywords_core (8-15): nói ĐÚNG keyword hạt nhân: gốc từ của chính nó, từ đồng nghĩa, cách nói thông tục, "
        "tên riêng/thuật ngữ gắn chặt với nó.",
        "- keywords_near (6-12): chủ đề gần, rộng hơn một bậc: nguyên nhân, bối cảnh, hệ quả, ví dụ khác của cùng câu hỏi.",
        "- keywords_wide (0-8): chủ đề lân cận mà người dẫn chuyện có thể rẽ sang ở cuối video (vd chủ đề thứ hai của "
        "đoạn mở đầu). Để mảng rỗng nếu không có hướng mở rộng hợp lý.",
        "Từ khoá lọc bằng regex trên lời nói: một cụm nhiều từ chỉ khớp khi người nói nói ĐÚNG nguyên văn cụm đó, nên "
        "rất hiếm khớp. Vì vậy mỗi tầng BẮT BUỘC có GỐC TỪ ĐƠN kèm * (contradict*, transplant*, nephil*, abduct*) để lọc "
        "đủ rộng (tầng core ít nhất 4); sau đó mới thêm tên riêng, thuật ngữ, cụm từ. Một từ khoá chỉ ở một tầng. Tránh "
        "từ quá chung gây nhiễu (memory, people, change, energy).",
        "",
        "Trả về DUY NHẤT một khối ```json:",
        '{"core_keyword":"keyword hạt nhân tiếng Anh","topic_en":"chủ đề ngắn tiếng Anh, bám keyword hạt nhân, đủ rộng '
        'để có nhiều tập nói tới","topic_vi":"chủ đề tiếng Việt","angle_vi":"1-2 câu: câu hỏi lớn và hành trình từ '
        'keyword hạt nhân mở rộng dần ra","keywords_core":["..."],"keywords_near":["..."],"keywords_wide":["..."]}',
        "",
        "<seed>", _seed_text(s), "</seed>",
    ])


# ---------------------------------------------------------------- step 2: scan every transcript
def _source_shows(job: dict, s: dict) -> tuple[list[str], list[str]]:
    """(main shows, support shows) the job reads. Main shows are equal sources whatever show the seed is from."""
    srcs = sources(job, s)
    support = [p for p in srcs if podcasts.is_support(podcasts.get(p))]
    return [p for p in srcs if p not in support], support


def max_show_share() -> float:
    """Largest part of the clip time one show may take (0.5 = 50 %); 0 = no limit."""
    v = db.setting_float("compile_max_show_share")
    return min(1.0, v / 100) if 0 < v < 100 else 0.0


def _show_of(episode_ids) -> dict[str, str]:
    ids = sorted(set(episode_ids))
    if not ids:
        return {}
    return {r["id"]: r["podcast_id"] or "?" for r in
            db.rows("SELECT id, podcast_id FROM episodes WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}


def _support_lines(job: dict, s: dict) -> list[str]:
    """Where the windows come from, when the job reads more than one show."""
    main, support = _source_shows(job, s)
    if len(main) + len(support) <= 1:
        return []
    out = []
    if len(main) > 1:
        out.append(f"NGUỒN NGANG HÀNG: {podcasts.show_names(main)}. Các show này bình đẳng như nhau, show của đoạn mở "
                   "đầu KHÔNG được ưu tiên: chọn đoạn theo nội dung, mỗi show một góc nhìn, một khách, một câu chuyện "
                   "riêng. Thuộc tính show của mỗi vùng cho biết nguồn.")
    if support:
        out.append(f"PODCAST BỔ TRỢ: {podcasts.show_names(support)}. Đoạn từ đây dùng để BỔ TRỢ: chuyên gia khác xác "
                   "nhận, bằng chứng, chi tiết mà các show chính chưa có, hoặc phản biện. Chọn khi nó thêm được điều gì "
                   "đó, không chọn đoạn chỉ lặp lại ý đã có.")
    return out


def _scan_prompt(job: dict, s: dict, batch: list[dict]) -> str:
    return "\n".join([
        f"Bạn đang tìm nguyên liệu cho một video TỔNG HỢP podcast ({podcasts.show_names(_source_shows(job, s)[0])}), "
        f"chủ đề «{job['topic_en']}».",
        *_support_lines(job, s),
        f"Mạch của video: {job.get('angle_vi') or ''}",
        f"Video mở đầu bằng đoạn: «{s['title']}» ({s['episode_id']}, khách {s.get('guest') or '?'}): "
        f"{s.get('summary_en') or s.get('summary_vi') or ''}",
        "",
        "Dưới đây là các vùng transcript đã lọc bằng từ khoá (mốc [hh:mm:ss] tính từ đầu tập).",
        "Chọn mọi đoạn THẬT SỰ nói về chủ đề, có nội dung riêng (thông tin, câu chuyện, lập luận, tranh luận), đứng "
        "một mình vẫn hiểu được. Bỏ đoạn chỉ nhắc lướt từ khoá, đùa vu vơ, quảng cáo, và đoạn lặp lại y hệt ý của "
        "đoạn mở đầu.",
        "- Mỗi đoạn dài 1 đến 12 phút. Bắt đầu ở khúc mở ý (câu hỏi hoặc câu dẫn), kết thúc ở khúc chốt ý.",
        *topic_scan.STAMP_RULES,
        "- Không chọn hai đoạn chồng nhau trong cùng một tập.",
        "- score 1-10: độ hấp dẫn với người xem YouTube Mỹ × mức độ đúng chủ đề.",
        "- tier: độ gần với KEYWORD HẠT NHÂN" + (f" «{core_keyword(job, s)}»" if core_keyword(job, s) else
                                               " (ý chính của đoạn mở đầu)")
        + ", chấm theo NỘI DUNG đoạn, không theo từ khoá đã khớp. 1 = nói ĐÚNG keyword hạt nhân (cùng câu hỏi với "
        "đoạn mở đầu); 2 = chủ đề gần, rộng hơn một bậc (nguyên nhân, bối cảnh, hệ quả, ví dụ khác của cùng câu hỏi); "
        "3 = chủ đề lân cận, chỉ chọn khi một câu dẫn chuyện nối được nó về câu hỏi của đoạn mở đầu.",
        "- point_en: luận điểm/câu chuyện chính của đoạn, 1 câu tiếng Anh (dùng để xếp mạch và viết lời dẫn).",
        "- ends_en: đoạn kết ở ý gì / câu hỏi gì, 1 câu tiếng Anh ngắn.",
        "",
        "Trả về DUY NHẤT một khối ```json chứa mảng (mảng rỗng [] nếu không có đoạn nào):",
        '[{"episode_id":"<mã tập đúng như trong vùng, vd ' + _prof(s)["id"] + '-123>","start":"01:02:03","end":"01:09:40","score":8,"tier":1,'
        '"title":"English YouTube-style title","summary_vi":"1-2 câu tóm tắt tiếng Việt",'
        '"point_en":"...","ends_en":"..."}]',
        "",
        *[topic_scan._window_text(w) for w in batch],
    ])


def _trim_windows(wins: list[dict], max_tokens: int) -> tuple[list[dict], int]:
    """Keep the windows with the most keyword hits per token until the budget (real input tokens, call overhead
    included) is used (episode order kept)."""
    if topic_scan.scan_tokens(wins) <= max_tokens:
        return wins, 0
    sizes = [topic_scan.window_tokens(w) for w in wins]
    max_tokens = int(max_tokens * (1 - topic_scan.PROMPT_OVERHEAD / topic_scan.BATCH_TOKENS))   # room for overhead
    order = sorted(range(len(wins)), key=lambda i: -(wins[i]["hits"] / max(1, sizes[i])))
    keep, used = set(), 0
    for i in order:
        if used + sizes[i] <= max_tokens:
            keep.add(i)
            used += sizes[i]
    return [w for i, w in enumerate(wins) if i in keep], len(wins) - len(keep)


def _balance(wins: list[dict], share: float) -> tuple[list[dict], list[dict]]:
    """(read first, read only if the pool is still short): a show whose windows are more than `share` of the tokens
    keeps its densest windows (keyword hits per token) up to that share; the rest goes to the second list."""
    if not share or not wins:
        return wins, []
    shows = _show_of(w["episode_id"] for w in wins)
    size = {id(w): topic_scan.window_tokens(w) for w in wins}
    by_show: dict[str, list[dict]] = {}
    for w in wins:
        by_show.setdefault(shows.get(w["episode_id"], "?"), []).append(w)
    if len(by_show) < 2:
        return wins, []
    tot = {k: sum(size[id(w)] for w in v) for k, v in by_show.items()}
    later = set()
    for show, ws in by_show.items():
        others = sum(t for k, t in tot.items() if k != show)
        cap = others * share / (1 - share) if share < 1 else float("inf")
        if tot[show] <= cap:
            continue
        used = 0
        for w in sorted(ws, key=lambda w: -(w["hits"] / max(1, size[id(w)]))):
            if used + size[id(w)] <= cap or not used:
                used += size[id(w)]
            else:
                later.add(id(w))
    return [w for w in wins if id(w) not in later], [w for w in wins if id(w) in later]


def _windows(job: dict, s: dict) -> list[dict]:
    """Keyword windows of every show the job reads, without the seed passage (it is already clip 1).
    w["kw_tier"] = the closest tier whose keywords the window matches (0 for an untiered job)."""
    tiers = keyword_tiers(job)
    kws = [k for t in tiers for k in tiers[t]]
    pad = db.setting_float("compile_pad_sec") or 120
    wins = topic_scan.find_windows(kws, pad, podcast_ids=sources(job, s))
    rxs = [(t, topic_scan.keyword_regex(v)) for t, v in tiers.items()]
    for w in wins:
        if w["episode_id"] == s["episode_id"]:
            w["lines"] = [ln for ln in w["lines"] if not (s["start_sec"] - 5 <= ln[0] <= s["end_sec"] + 5)]
        w["kw_tier"] = next((t for t, rx in rxs if rx and any(rx.search(ln[2]) for ln in w["lines"])), max(tiers or [0]))
    return [w for w in wins if len(w["lines"]) >= 8]


def _wider_keywords(job: dict, s: dict, runs: list, n_windows: int, n_episodes: int) -> list[str]:
    """Broader filter keywords (single-word stems with *) when the first set matched almost nothing."""
    total = db.scalar("SELECT COUNT(*) FROM episodes WHERE podcast_id IN (%s)" % ",".join("?" * len(sources(job, s))),
                      sources(job, s)) or 0
    prompt = "\n".join([
        f"Video tổng hợp podcast chủ đề «{job['topic_en']}» ({job.get('angle_vi') or ''}).",
        f"Từ khoá lọc hiện tại: {job['keywords']}",
        f"Chúng chỉ khớp {n_windows} vùng transcript ở {n_episodes}/{total} tập của thư viện và không vùng nào thật sự "
        "nói về chủ đề. Bộ lọc là regex trên lời nói: cụm nhiều từ hầu như không khớp, chỉ gốc từ đơn kèm * mới lọc "
        "được rộng.",
        "Đưa ra 8-15 từ khoá MỚI, rộng hơn, để tìm MỌI đoạn có thể nói về chủ đề này: gốc từ đơn kèm * "
        "(transplant*, donor*), từ đồng nghĩa, cách nói thông tục, chủ đề lân cận mà người kể chuyện hay rẽ sang. "
        "Chấp nhận nhiễu, Claude sẽ đọc và lọc sau. Không lặp lại từ khoá cũ.",
        "Chỉ trả về một dòng, các từ khoá cách nhau bằng dấu phẩy, không giải thích.",
    ])
    text = _claude(job["id"], prompt, "widen", db.get_setting("claude_model_compile_topic") or "sonnet",
                   db.get_setting("claude_effort_compile_topic") or "low", runs)
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    have = {k.lower() for k in topic_scan.parse_keywords(job["keywords"])}
    return [k for k in topic_scan.parse_keywords(lines[-1] if lines else "") if k.lower() not in have]


def _no_candidates(res: dict) -> str:
    """Why the scan left nothing to arrange, in the user's terms (shown as the job error)."""
    if res["found"]:
        eps = ", ".join(sorted(res["missing_eps"]))
        return (f"Claude chọn được {res['found']} đoạn nhưng video gốc của chúng đã xoá và không còn clip nào chứa "
                f"({eps}): tải lại tập đó rồi bấm Quét lại")
    eps = sorted(res["episodes"])
    shown = ", ".join(eps[:8]) + (f" +{len(eps) - 8}" if len(eps) > 8 else "")
    note = (" · Claude: " + res["notes"][-1]) if res["notes"] else ""
    return (f"Claude đọc {res['windows']} vùng khớp từ khoá ở {len(eps)} tập ({shown}) nhưng không đoạn nào thật sự nói "
            f"về chủ đề{note} · Thư viện chưa có tập khác về chủ đề này: thêm tập, chọn đoạn mở đầu khác, hoặc sửa "
            "từ khoá rộng hơn (gốc từ kèm *, vd transplant*) rồi bấm Quét lại")


def _scan_key(prompt: str, model: str, effort: str) -> str:
    """Identity of one scan batch: a rescan reuses the saved answer only when the exact same question was asked."""
    return hashlib.sha1(f"{model}|{effort}|{prompt}".encode("utf-8")).hexdigest()


def _cached_scan(work: Path, step: str, key: str) -> str | None:
    """Saved answer of a batch that was read and parsed with this key (scan_*.md + scan_*.key), else None."""
    try:
        if (work / f"{step}.key").read_text(encoding="utf-8").strip() == key:
            return (work / f"{step}.md").read_text(encoding="utf-8")
    except OSError:
        pass
    return None


def _scan(job: dict, s: dict, runs: list) -> dict:
    """Candidates of the job from the keyword windows, read tier by tier (1 core -> 2 near -> 3 wide): a wider tier is
    read only while the pool is under compile_pool_factor x the requested length and the token budget lasts.
    Returns the diagnosis of the scan: candidates (in the DB), found (passages Claude picked, before the source
    check), missing_eps, windows, episodes, notes (Claude's explanation when a batch had nothing), tiers_read,
    tiers_skipped, skip_reason ("enough" = the pool was already big enough, "budget" = out of scan tokens)."""
    job_id = job["id"]
    wins = _windows(job, s)
    if not wins:
        raise RuntimeError("không dòng transcript nào khớp từ khoá (sửa từ khoá rồi bấm Quét lại)")
    share = max_show_share()
    stages = []                           # (tier, part): part 1 = balanced windows, part 2 = a show's over-share ones
    for t in sorted({w["kw_tier"] for w in wins}):
        first, later = _balance([w for w in wins if w["kw_tier"] == t], share)
        stages += [(t, 1, first)] + ([(t, 2, later)] if later else [])
    # a show's over-share windows go one tier down: tier 1 balanced, tier 2 balanced, tier 1 over-share, tier 3 ...
    stages.sort(key=lambda st: (st[0] + (1 if st[1] == 2 else 0), st[1]))
    budget = db.setting_int("compile_max_scan_tokens") or 600_000
    factor = db.setting_float("compile_pool_factor")
    need = int(job["target_min"]) * 60 * factor if factor > 0 else float("inf")
    model = db.get_setting("claude_model_compile_scan") or "sonnet"
    effort = db.get_setting("claude_effort_compile_scan") or "medium"
    abort = threading.Event()             # one batch failed: the others stop instead of spending tokens for nothing
    picked, notes, read_wins, failed, n_batches = [], [], [], [], 0
    used, dropped, tiers_read, tiers_skipped, skip_reason = 0, 0, [], [], ""

    retries = max(0, db.setting_int("compile_batch_retries"))
    skip_failed = (db.get_setting("compile_batch_on_fail") or "skip") != "stop"

    def read(i: int, batch: list[dict], step: str, default_tier: int) -> tuple[list[dict], str, str]:
        """(passages, Claude's note, error). A batch whose answer cannot be read is asked again `retries` times;
        after that it is skipped (error set, the other batches go on) unless compile_batch_on_fail = stop."""
        err = None
        prompt = _scan_prompt(job, s, batch)
        key, work = _scan_key(prompt, model, effort), work_dir(job_id)
        cached = _cached_scan(work, step, key)
        for attempt in range(retries + 1):
            _check_stop(job_id)
            if abort.is_set():
                raise RuntimeError("dừng vì lô khác lỗi")
            try:
                if cached is not None:    # same batch already read by an earlier (failed or stopped) scan: no tokens
                    text, cached = cached, None
                else:
                    text = _claude(job_id, prompt, step + (f"_retry{attempt}" if attempt else ""),
                                   model, effort, runs, env_extra=topic_scan.SCAN_ENV, abort=abort)
                found = topic_scan._parse_json(text)
                (work / f"{step}.md").write_text(text, encoding="utf-8")
                (work / f"{step}.key").write_text(key, encoding="utf-8")
                break
            except Exception as e:  # noqa: BLE001
                if job_id in _stop or abort.is_set():
                    raise
                err = e
                log.warning("compile %s batch %s attempt %s failed: %s", job_id, i, attempt + 1, e)
        else:
            if not skip_failed:
                raise RuntimeError(f"lô {i}: {err}") from err
            return [], "", f"lô {i}: {str(err)[:200]}"
        note = ""
        if not found:                     # Claude's explanation outside the JSON block tells the user what it read
            note = re.sub(r"\s+", " ", re.sub(r"```json.*?```", "", text, flags=re.S)).strip()[:300]
        out = [x for x in (topic_scan._snap(it, batch) for it in found) if x]
        for x in out:                     # Claude's read of the content wins; the window's keyword tier is the fallback
            x["tier"] = _tier(x.get("tier"), default_tier)
        return out, note, ""

    later_skipped = 0
    for k, (tier, part, tier_wins) in enumerate(stages):
        _check_stop(job_id)
        pool = _pool_sec(picked)
        if tiers_read and pool >= need:
            later_skipped += sum(len(st[2]) for st in stages[k:] if st[1] == 2)
            tiers_skipped, skip_reason = sorted({st[0] for st in stages[k:]} - set(tiers_read)), "enough"
            break
        sw, d = _trim_windows(tier_wins, budget - used)
        dropped += d
        if not sw:
            tiers_skipped, skip_reason = sorted({st[0] for st in stages[k:]} - set(tiers_read)), "budget"
            break
        batches = topic_scan._batches(sw)
        used += topic_scan.scan_tokens(sw)
        read_wins += sw
        if tier not in tiers_read:
            tiers_read.append(tier)
        _set(job_id, n_windows=len(read_wins), n_episodes=len({w["episode_id"] for w in read_wins}), est_tokens=used)
        workers = max(1, min(len(batches), db.setting_int("compile_scan_parallel") or 1))
        label = (f"tầng {tier}/{max(st[0] for st in stages)} ({TIERS[tier]}"
                 + (f" «{core_keyword(job, s)}»" if tier == 1 and core_keyword(job, s) else "") + ")") if tier else "từ khoá"
        if part == 2:
            label += f", phần vượt {round(share * 100)}% của một show"
        info = (f"{len(sw)} vùng, ~{topic_scan.scan_tokens(sw) // 1000}k token, {workers} lô song song"
                + (f", bỏ {d} vùng ít khớp vì vượt ngân sách" if d else "")
                + (f" · kho đang có {round(pool / 60)} phút" if tiers_read[:-1] else ""))
        results = {}
        n_batches += len(batches)
        _progress(job_id, f"Claude đọc {label}: xong 0/{len(batches)} lô ({info})")
        default_tier = tier or 2
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"compile-scan-{job_id}") as pool_ex:
            futs = {pool_ex.submit(read, i, b, (f"scan_t{tier}_{i}" if tier else f"scan_{i}") + ("_x" if part == 2 else ""),
                                   default_tier): i
                    for i, b in enumerate(batches, 1)}
            try:
                for fut in as_completed(futs):
                    results[futs[fut]] = fut.result()
                    _check_stop(job_id)
                    bad = sum(1 for r in results.values() if r[2])
                    _progress(job_id, f"Claude đọc {label}: xong {len(results)}/{len(batches)} lô ({info})"
                              + (f" · bỏ qua {bad} lô lỗi" if bad else ""))
            except BaseException:
                abort.set()
                for f in futs:
                    f.cancel()
                raise
        for i in sorted(results):         # batch order, as before (dedupe keeps the best score anyway)
            found, note, err = results[i]
            if err:
                failed.append(f"tầng {tier} {err}" if tier else err)
            picked += found
            if note:
                notes.append(note)
    if failed and len(failed) == n_batches:   # nothing was read: a real failure (usage limit, login...), not one bad answer
        raise RuntimeError(f"mọi lô quét đều lỗi · {failed[-1]}")
    picked = [p for p in topic_scan._dedupe(picked) if p["end_sec"] - p["start_sec"] >= 45]
    missing_eps = set()
    with db.tx() as c:
        c.execute("DELETE FROM compile_items WHERE job_id=?", (job_id,))
        c.execute("DELETE FROM compile_candidates WHERE job_id=?", (job_id,))
        for it in picked:
            src = topic_scan.resolve_source(it["episode_id"], it["start_sec"], it["end_sec"])
            if src["kind"] == "missing":
                missing_eps.add(it["episode_id"])
                continue
            c.execute("INSERT INTO compile_candidates(job_id, episode_id, start_sec, end_sec, title, summary_vi, point_en, "
                      "ends_en, score, tier, source_kind, source_path, source_offset) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (job_id, it["episode_id"], it["start_sec"], it["end_sec"], str(it.get("title") or "")[:200],
                       it.get("summary_vi"), it.get("point_en"), it.get("ends_en"), float(it.get("score") or 0),
                       it.get("tier"), src["kind"], src["path"], src["offset"]))
    n = db.scalar("SELECT COUNT(*) FROM compile_candidates WHERE job_id=?", (job_id,))
    _set(job_id, n_candidates=n)
    return {"candidates": n, "found": len(picked), "missing_eps": missing_eps, "windows": len(read_wins),
            "episodes": {w["episode_id"] for w in read_wins}, "notes": notes,
            "tiers_read": tiers_read, "tiers_skipped": tiers_skipped,
            "skip_reason": skip_reason, "dropped": dropped, "failed": failed, "later_skipped": later_skipped}


def _pool_sec(picked: list[dict]) -> float:
    """Seconds of usable candidates so far (what the arc could fill the video with)."""
    return sum(p["end_sec"] - p["start_sec"] for p in topic_scan._dedupe(list(picked))
               if p["end_sec"] - p["start_sec"] >= 45
               and topic_scan.resolve_source(p["episode_id"], p["start_sec"], p["end_sec"])["kind"] != "missing")


def tier_counts(cands: list[dict]) -> dict[int, dict]:
    """{tier: {"n": candidates, "sec": seconds}} (tier 0 = untiered)."""
    out: dict[int, dict] = {}
    for c in cands:
        t = out.setdefault(c.get("tier") or 0, {"n": 0, "sec": 0})
        t["n"] += 1
        t["sec"] += c["dur"]
    return dict(sorted(out.items()))


# ---------------------------------------------------------------- step 3: arc + narration
def _edge_lines(episode_id: str, start: float, end: float) -> tuple[str, str]:
    ln = _lines(episode_id, start, end)
    head = " ".join(t.strip() for _, _, t in ln[:3])
    tail = " ".join(t.strip() for _, _, t in ln[-3:])
    return head[:300], tail[:300]


def _arrange_prompt(job: dict, s: dict, cands: list[dict], feedback: str) -> str:
    target = int(job["target_min"]) * 60
    seed_dur = round(s["end_sec"] - s["start_sec"])
    head, tail = _edge_lines(s["episode_id"], s["start_sec"], s["end_sec"])
    pool_sec = sum(c["dur"] for c in cands)
    lines = []
    for c in cands:
        h, t = _edge_lines(c["episode_id"], c["start_sec"], c["end_sec"])
        lines.append(json.dumps({"id": c["id"], "episode": c["episode_id"], "show": c.get("src"),
                                 "guest": c.get("guest"), "dur_sec": c["dur"],
                                 "score": c["score"], **({"tier": c["tier"]} if c.get("tier") else {}),
                                 "title": c["title"], "point": c.get("point_en"),
                                 "ends": c.get("ends_en"), "opens_with": h, "closes_with": t}, ensure_ascii=False))
    prev = ""
    if feedback:
        cur = [i for i in items(job["id"]) if i["kind"] == "clip" and i["included"]]
        prev = "\n".join([
            "", "MẠCH HIỆN TẠI (bản trước) theo thứ tự: " + ", ".join(str(i["cand_id"]) for i in cur),
            f"YÊU CẦU SỬA CỦA NGƯỜI DÙNG (ưu tiên cao nhất): {feedback}",
        ])
    core = core_keyword(job, s)
    counts = {t: v for t, v in tier_counts(cands).items() if t}
    main, support = _source_shows(job, s)
    share = max_show_share()
    per_show: dict[str, dict] = {}
    for c in cands:
        v = per_show.setdefault(podcasts.get(c.get("podcast_id"))["name"] if podcasts.get(c.get("podcast_id"))
                                else (c.get("podcast_id") or "?"), {"n": 0, "sec": 0})
        v["n"] += 1
        v["sec"] += c["dur"]
    show_rules = []
    if len(per_show) > 1 or support:
        show_rules = [
            "NGUỒN VÀ CÂN BẰNG SHOW:",
            f"- Show chính ngang hàng: {podcasts.show_names(main)}. Show của đoạn mở đầu ({_prof(s)['name']}) KHÔNG phải "
            "xương sống: mạch đi theo câu hỏi, các show đóng góp như nhau, mỗi show một góc nhìn / khách / câu chuyện.",
            "- Kho theo show: " + "; ".join(f"{k} {v['n']} đoạn, {v['sec'] // 60} phút" for k, v in
                                          sorted(per_show.items(), key=lambda kv: -kv[1]["sec"])) + ".",
            *([f"- TRẦN MỖI SHOW (luật cứng, đứng trên luật 'lấy hết tier 1'): không show nào quá {round(share * 100)}% "
               f"tổng thời lượng clip (tính cả seed, ≈ {round(share * target)} giây). Show đã chạm trần thì thay clip "
               "tiếp theo của nó bằng clip cùng tier hoặc tier kế tiếp của show khác (dọc mạch tier vẫn không giảm). "
               "Chỉ được vượt khi các show khác hết đoạn đúng chủ đề; khi đó ghi rõ lý do trong note_vi."] if share else []),
            *(["- Clip của podcast bổ trợ: đặt ngay sau clip mà nó xác nhận, đào sâu hoặc phản biện."] if support else []),
            "- Bridge sang clip của show/podcast khác phải nói rõ đó là cuộc trò chuyện khác (tên show, người nói nếu có "
            "trong dữ liệu), không để người xem tưởng vẫn cùng một cuộc trò chuyện.",
            "",
        ]
    tier_rules = [
        f"THỨ TỰ ƯU TIÊN THEO TẦNG (luật cứng, đứng trên mọi luật xếp bên dưới) · keyword hạt nhân: «{core or s['title']}»",
        "- Mỗi ứng viên có tier: 1 = nói đúng keyword hạt nhân, 2 = chủ đề gần, 3 = mở rộng ra chủ đề lân cận. Kho: "
        + "; ".join(f"tier {t} ({TIERS[t]}) {v['n']} đoạn, {v['sec'] // 60} phút" for t, v in counts.items()) + ".",
        "- CHỌN: lấy hết đoạn tier 1 đáng dùng trước; chỉ thêm tier 2 khi tier 1 không đủ thời lượng; tier 3 chỉ khi "
        "tier 1 + 2 vẫn thiếu. Chỉ bỏ một đoạn tier thấp hơn khi nó trùng ý hoặc yếu hẳn.",
        "- XẾP: ngay sau seed là toàn bộ clip tier 1, rồi tier 2, cuối cùng tier 3. Dọc theo mạch tier KHÔNG BAO GIỜ "
        "giảm (không đặt clip tier 1 sau clip tier 2). Clip càng sát keyword hạt nhân càng đứng gần seed; video càng về "
        "cuối càng mở rộng ra từ nội dung của seed.",
        "- Trong cùng một tier mới xếp leo thang Setup → Deepening → Twist → Revelation; clip chốt nặng nhất của mỗi "
        "tier đặt cuối tier đó.",
        "- Bridge chuyển tầng (clip cuối tier 1 → clip đầu tier 2, tier 2 → tier 3) phải nói rõ video đang MỞ RỘNG ra "
        "từ câu hỏi của đoạn mở đầu, và nối ý mới về lại keyword hạt nhân. Intro giới thiệu keyword hạt nhân, outro "
        "quay về nó.",
        f"- title_en: chứa keyword hạt nhân «{core or 'của seed'}» (nguyên văn hoặc biến thể tự nhiên), đặt ở đầu title; "
        "title nói về tầng lõi, KHÔNG đặt theo chủ đề của tầng mở rộng dù clip tầng đó nghe hấp dẫn hơn.",
        "",
    ] if counts else []
    return "\n".join([
        f"Bạn là biên tập viên kênh YouTube {_prof(s)['channel']} (tổng hợp podcast). Dựng một tập TỔNG HỢP chủ đề «{job['topic_en']}» "
        f"dài khoảng {job['target_min']} phút.",
        f"Mạch lớn: {job.get('angle_vi') or ''}",
        f"Ghi chú của người dùng: {job['note']}" if job.get("note") else "",
        "",
        "CẤU TRÚC VIDEO (cố định):",
        f"1. Clip 1 = ĐOẠN NGƯỜI DÙNG CHỌN (seed, {seed_dur} giây) — luôn đứng đầu, không đổi.",
        "2. INTRO: lời dẫn phát NGAY SAU clip 1: định vị đây là tập tổng hợp từ nhiều tập/khách (dùng đúng số tập và "
        "số khách của mạch bạn chọn), gợi câu hỏi lớn của chủ đề ở mức khái quát, nối sang clip 2. 40-70 từ.",
        "3. Các clip liên quan, giữa mỗi cặp clip liền kề có một BRIDGE 15-35 từ.",
        "4. OUTRO sau clip cuối: 20-40 từ, khép lại câu hỏi lớn, mời bình luận/đăng ký nhẹ nhàng (không sến).",
        "",
        *tier_rules,
        *show_rules,
        "CHỌN VÀ XẾP CLIP:",
        f"- Tổng thời lượng clip (cả seed) ≈ {target - 60 - 15 * 8} đến {target} giây: cộng dur_sec cho khớp. Kho ứng viên "
        f"có {len(cands)} đoạn, tổng {pool_sec // 60} phút" + (" — KHÔNG đủ cho thời lượng yêu cầu: dùng hết đoạn đáng "
                                                                   "dùng và báo trong note_vi." if pool_sec + seed_dur < target * 0.8 else "."),
        "- Xếp thành dòng leo thang theo câu hỏi" + (" (bên trong mỗi tier)" if counts else "") + ", KHÔNG xếp theo điểm: Setup (bối cảnh) → Deepening (đào sâu, lật điều "
        "tưởng hiển nhiên) → Twist/doubt (nghi vấn, góc nhìn ngược) → Revelation/payoff (clip chốt có câu nặng nhất).",
        "- Câu hỏi lớn là trục nối xuyên các tập và các show: clip kết ở một câu hỏi thì nối sang clip ở tập/show khác "
        "đang trả lời nó.",
        "- Dialectic: hai khách trái quan điểm về cùng một điểm thì đặt cạnh nhau.",
        "- Nhịp: không dồn các clip cường độ cao liền nhau; tránh hai clip liền kề cùng một tập nếu có lựa chọn khác.",
        "- Chống trùng ý: hai clip cùng một luận điểm thì giữ clip mạnh hơn.",
        "",
        "LỜI DẪN — TIẾNG ANH, prompt ElevenLabs v3, một người dẫn chuyện xuyên suốt, giọng trầm, nghiêm túc, tò mò:",
        "- Không SSML, không [pause]. Nhịp bằng dấu \"…\", nhấn bằng chữ IN HOA (ít thôi), ngắt câu tự nhiên.",
        "- Audio tag đặt ngay trước câu nó chi phối, tối đa 2-3 tag mỗi đoạn. Dùng: [curious] [whispers] [sighs] "
        "[exhales] [excited] [sarcastic] [laughs] [grave] [tense] [hushed] [ominous] [low, measured pace]. Giữ tính cách "
        "giọng nhất quán cả tập.",
        f"- Bridge: voice hoá đúng lý do bạn đặt hai clip cạnh nhau (trục câu hỏi / dialectic / leo thang). KHÔNG tóm tắt lại "
        "clip vừa xong, KHÔNG nói trước câu đắt của clip sau, chỉ mở đường. Có thể nêu tên khách sắp nói.",
        "- Chỉ dùng dữ kiện có trong title/point/ends/opens_with/closes_with: tuyệt đối không bịa sự kiện, con số, tên.",
        "",
        "Trả về DUY NHẤT một khối ```json:",
        '{"title_en":"YouTube title cho cả tập","intro_v3":"...","outro_v3":"...",'
        '"note_vi":"ghi chú ngắn cho người dùng (vd thiếu nguyên liệu, clip nào gần trùng)",'
        '"arc":[{"id":"seed","role":"cold_open","why_vi":"...","bridge_out_v3":null},'
        '{"id":12,"role":"setup","why_vi":"vì sao đặt ở đây","bridge_out_v3":"bridge sang clip kế (null ở clip cuối)"}]}',
        "Phần tử đầu tiên của arc luôn là seed (bridge_out_v3 của seed = null vì INTRO đứng ngay sau nó). role: "
        "cold_open | setup | deepening | twist | dialectic | revelation.",
        prev,
        "",
        "<seed>", f"Title: {s['title']} · {s['episode_id']} · khách {s.get('guest') or '?'}",
        f"Summary: {s.get('summary_en') or s.get('summary_vi') or ''}", f"opens_with: {head}", f"closes_with: {tail}",
        "</seed>",
        "", "<candidates>", *lines, "</candidates>",
    ])


def _arrange(job: dict, s: dict, runs: list, feedback: str = "") -> None:
    job_id = job["id"]
    cands = candidates(job_id)
    if not cands:
        raise RuntimeError("chưa có ứng viên nào để dựng mạch: sửa từ khoá rộng hơn rồi bấm Quét lại")
    _progress(job_id, f"Claude dựng mạch và viết lời dẫn từ {len(cands)} ứng viên")
    text = _claude(job_id, _arrange_prompt(job, s, cands, feedback), "arrange",
                   db.get_setting("claude_model_compile_arc") or "opus",
                   db.get_setting("claude_effort_compile_arc") or "high", runs)
    data = _parse_obj(text)
    by_id = {c["id"]: c for c in cands}
    arc = [a for a in data.get("arc") or [] if isinstance(a, dict)]
    seed_entry = next((a for a in arc if str(a.get("id")) == "seed"), {"role": "cold_open"})
    rows, seen = [], set()
    for a in arc:
        try:
            cid = int(a.get("id"))
        except (TypeError, ValueError):
            continue
        if cid in by_id and cid not in seen:
            seen.add(cid)
            rows.append((by_id[cid], a))
    if not rows:
        raise RuntimeError("Claude không chọn được clip nào từ danh sách ứng viên")
    src = topic_scan.resolve_source(s["episode_id"], s["start_sec"], s["end_sec"])
    with db.tx() as c:
        c.execute("DELETE FROM compile_items WHERE job_id=?", (job_id,))
        c.execute("INSERT INTO compile_items(job_id, ord, kind, role, cand_id, episode_id, start_sec, end_sec, title, "
                  "summary_vi, why_vi, bridge_text, source_kind, source_path, source_offset) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (job_id, 1, "seed", "cold_open", None, s["episode_id"], s["start_sec"], s["end_sec"], s["title"],
                   s.get("summary_vi"), seed_entry.get("why_vi") or "đoạn bạn chọn", None,
                   src["kind"], src["path"], src["offset"]))
        for n, (cd, a) in enumerate(rows, 2):
            last = n == len(rows) + 1
            c.execute("INSERT INTO compile_items(job_id, ord, kind, role, cand_id, episode_id, start_sec, end_sec, title, "
                      "summary_vi, why_vi, bridge_text, source_kind, source_path, source_offset) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (job_id, n, "clip", str(a.get("role") or ""), cd["id"], cd["episode_id"], cd["start_sec"],
                       cd["end_sec"], cd["title"], cd.get("summary_vi"), a.get("why_vi"),
                       None if last else (a.get("bridge_out_v3") or None),
                       cd["source_kind"], cd["source_path"], cd["source_offset"]))
    title = str(data.get("title_en") or "")[:200]
    warn = _tier_warnings([cd for cd, _ in rows], title, core_keyword(job, s)) + _share_warnings(s, [cd for cd, _ in rows])
    _set(job_id, title_en=title, intro_text=data.get("intro_v3") or "", outro_text=data.get("outro_v3") or "",
         arc_note=" · ".join(x for x in [data.get("note_vi") or "", *warn] if x))


def _share_warnings(s: dict, clips: list[dict]) -> list[str]:
    """⚠ when one show takes more of the clip time than compile_max_show_share (seed included)."""
    share = max_show_share()
    if not share:
        return []
    sec: dict[str, float] = {}
    seed_show = podcasts.for_episode(s["episode_id"])["id"]
    sec[seed_show] = s["end_sec"] - s["start_sec"]
    for c in clips:
        k = c.get("podcast_id") or "?"
        sec[k] = sec.get(k, 0) + c["dur"]
    total = sum(sec.values()) or 1
    return [f"⚠ {podcasts.show_names([k]) if podcasts.get(k) else k} chiếm {round(100 * v / total)}% thời lượng clip "
            f"(trần {round(share * 100)}%): bỏ bớt clip của show này hoặc thêm clip show khác ở Ứng viên chưa dùng"
            for k, v in sec.items() if v / total > share + 0.05]


def _tier_warnings(clips: list[dict], title: str, core: str) -> list[str]:
    """What breaks the priority order in Claude's arc (shown in the arc note; the user fixes it with ↑↓ or a
    rearrange). Clips are not reordered here: every bridge is written for the clip that follows it."""
    out, top = [], 0
    for n, cd in enumerate(clips, 2):
        t = cd.get("tier") or 0
        if t and t < top:
            out.append(f"⚠️ clip {n} (tầng {t}) đứng sau clip tầng {top}")
        top = max(top, t)
    words = [w for w in re.findall(r"[a-z0-9']+", core.lower()) if len(w) > 2]
    if words and title and not all(w.rstrip("s") in title.lower() for w in words):
        out.append(f"⚠️ title chưa chứa keyword hạt nhân «{core}»")
    return out


# ---------------------------------------------------------------- runners
def _run_plan(job_id: int, keep_keywords: bool = False, resume: bool = False) -> None:
    runs: list = []
    stage = "topic"
    try:
        _set(job_id, error=None, failed_stage=None)
        job = get_job(job_id)
        s = _seed(job)
        if not ((keep_keywords or resume) and job.get("keywords")):
            _set(job_id, status="topic")
            _progress(job_id, "Claude đọc đoạn bạn chọn để xác định chủ đề và từ khoá")
            data = _parse_obj(_claude(job_id, _topic_prompt(s, job.get("note") or ""), "topic",
                                      db.get_setting("claude_model_compile_topic") or "sonnet",
                                      db.get_setting("claude_effort_compile_topic") or "low", runs))
            tiers = {t: topic_scan.parse_keywords(", ".join(str(k) for k in (data.get(key) or []) if str(k).strip()))
                     for t, key in _TIER_KEYS.items()}
            tiers = {t: v for t, v in tiers.items() if v}
            if not tiers and data.get("keywords"):          # answer in the old one-list shape
                tiers = {0: topic_scan.parse_keywords(", ".join(map(str, data["keywords"])))}
            if not tiers:
                raise RuntimeError("Claude không đưa ra được từ khoá")
            core = (s.get("core_keyword") or str(data.get("core_keyword") or "")).strip()[:120]
            _set(job_id, topic_en=str(data.get("topic_en") or s["title"])[:200], topic_vi=data.get("topic_vi"),
                 angle_vi=data.get("angle_vi"), core_keyword=core or None)
            _save_tiers(job_id, tiers)
        _check_stop(job_id)
        stage = "scan"
        _set(job_id, status="scanning")
        res = _scan(get_job(job_id), s, runs)
        if not res["candidates"] and not res["found"] and not keep_keywords:
            # Claude's own keywords matched next to nothing: widen them once before giving up (a rescan with the
            # user's keywords is not widened, those are theirs)
            _check_stop(job_id)
            _progress(job_id, f"từ khoá chỉ khớp {res['windows']} vùng ở {len(res['episodes'])} tập và không có đoạn "
                              "nào đúng chủ đề: Claude mở rộng từ khoá rồi quét lại")
            more = _wider_keywords(get_job(job_id), s, runs, res["windows"], len(res["episodes"]))
            if more:
                tiers = keyword_tiers(get_job(job_id))
                slot = 0 if 0 in tiers else 2                  # wider stems of the same topic: the near tier
                tiers[slot] = tiers.get(slot, []) + more
                _save_tiers(job_id, tiers)
                _check_stop(job_id)
                res = _scan(get_job(job_id), s, runs)
        n = res["candidates"]
        if not n:
            raise RuntimeError(_no_candidates(res))
        _check_stop(job_id)
        stage = "arrange"
        _set(job_id, status="arranging")
        _arrange(get_job(job_id), s, runs)
        _add_usage(job_id, runs)
        scanned = ""
        if [t for t in res.get("tiers_read") or [] if t]:
            skipped = ", ".join(map(str, res.get("tiers_skipped") or []))
            why = ({"enough": f"đủ nguyên liệu, không cần mở rộng sang tầng {skipped}",
                    "budget": f"hết ngân sách token quét, chưa đọc tầng {skipped}: tăng 'Ngân sách token quét' nếu "
                              "cần thêm nội dung mở rộng"}.get(res.get("skip_reason")) if skipped else "")
            scanned = "đã quét tầng " + ", ".join(map(str, res["tiers_read"])) + (f" ({why})" if why else "") + " · "
        if res.get("later_skipped"):
            scanned += f"không cần đọc {res['later_skipped']} vùng vượt trần show · "
        if res.get("failed"):
            scanned += f"bỏ qua {len(res['failed'])} lô lỗi ({'; '.join(res['failed'])[:300]}) · "
        _set(job_id, status="review", error=None, progress_msg=f"mạch đã sẵn sàng · {scanned}{n} ứng viên · "
                                                              f"{claude_runner.describe_run(claude_runner.merge_runs(runs))}")
        _note(job_id, "review", "Video tổng hợp cần duyệt mạch", f"{n} ứng viên · sửa lời dẫn/thứ tự rồi bấm Dựng video")
    except Exception as e:  # noqa: BLE001
        log.exception("compile %s plan failed", job_id)
        if runs:
            _add_usage(job_id, runs)
        _set(job_id, status="failed", error=str(e)[:1000], failed_stage=stage)
        _note(job_id, "error", "Video tổng hợp lỗi", str(e) + " · sửa xong bấm ▶ Chạy tiếp")
    finally:
        _stop.discard(job_id)


def _run_arrange_only(job_id: int, feedback: str) -> None:
    runs: list = []
    try:
        _set(job_id, status="arranging", error=None, failed_stage=None)
        job = get_job(job_id)
        _arrange(job, _seed(job), runs, feedback)
        _add_usage(job_id, runs)
        _set(job_id, status="review", error=None,
             progress_msg=f"đã dựng lại mạch · {claude_runner.describe_run(claude_runner.merge_runs(runs))}")
        _note(job_id, "review", "Đã dựng lại mạch, cần duyệt", "xem lại rồi bấm Dựng video")
    except Exception as e:  # noqa: BLE001
        log.exception("compile %s arrange failed", job_id)
        if runs:
            _add_usage(job_id, runs)
        _set(job_id, status="review" if items(job_id) else "failed", error=str(e)[:1000], failed_stage="arrange")
        _note(job_id, "error", "Dựng lại mạch lỗi", str(e) + " · sửa xong bấm ▶ Chạy tiếp")
    finally:
        _stop.discard(job_id)


# ---------------------------------------------------------------- edits from the review screen
def update_item(job_id: int, item_id: int, **fields) -> None:
    cols = {k: v for k, v in fields.items() if k in ("included", "bridge_text")}
    if cols:
        with db.tx() as c:      # the seed always stays in (it is the point of the video)
            c.execute(f"UPDATE compile_items SET {', '.join(f'{k}=?' for k in cols)} WHERE id=? AND job_id=? "
                      "AND NOT (kind='seed' AND ?)", (*cols.values(), item_id, job_id, int("included" in cols)))


def update_job_text(job_id: int, **fields) -> None:
    cols = {k: v for k, v in fields.items() if k in ("intro_text", "outro_text", "title_en")}
    if cols:
        _set(job_id, **cols)


def move_item(job_id: int, item_id: int, delta: int) -> None:
    its = [i for i in items(job_id) if i["kind"] != "seed"]
    idx = next((n for n, i in enumerate(its) if i["id"] == item_id), None)
    if idx is None or not 0 <= idx + delta < len(its):
        return
    its[idx], its[idx + delta] = its[idx + delta], its[idx]
    with db.tx() as c:
        for n, i in enumerate(its, 2):
            c.execute("UPDATE compile_items SET ord=? WHERE id=?", (n, i["id"]))


def add_candidate(job_id: int, cand_id: int) -> dict:
    cd = db.row("SELECT * FROM compile_candidates WHERE id=? AND job_id=?", (cand_id, job_id))
    if not cd:
        return {"error": "không có ứng viên này"}
    if db.scalar("SELECT COUNT(*) FROM compile_items WHERE job_id=? AND cand_id=?", (job_id, cand_id)):
        with db.tx() as c:
            c.execute("UPDATE compile_items SET included=1 WHERE job_id=? AND cand_id=?", (job_id, cand_id))
        return {"ok": True}
    # priority order: the new clip goes right before the first clip of a farther tier (end of its own tier block)
    mine = cd.get("tier") or 9
    its = items(job_id)
    n = next((i["ord"] for i in its if i["kind"] != "seed" and (i.get("tier") or 9) > mine),
             max([i["ord"] for i in its] or [1]) + 1)
    with db.tx() as c:
        c.execute("UPDATE compile_items SET ord=ord+1 WHERE job_id=? AND ord>=?", (job_id, n))
        c.execute("INSERT INTO compile_items(job_id, ord, kind, role, cand_id, episode_id, start_sec, end_sec, title, "
                  "summary_vi, why_vi, bridge_text, source_kind, source_path, source_offset) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (job_id, n, "clip", "added", cd["id"], cd["episode_id"], cd["start_sec"], cd["end_sec"], cd["title"],
                   cd["summary_vi"], "bạn thêm tay (viết bridge nối vào, hoặc bấm Dựng lại mạch)", None,
                   cd["source_kind"], cd["source_path"], cd["source_offset"]))
    return {"ok": True}


def _overlap_in_arc(job_id: int, episode_id: str, start: float, end: float, skip_item: int) -> dict | None:
    for i in db.rows("SELECT id, ord, title, start_sec, end_sec FROM compile_items WHERE job_id=? AND episode_id=? "
                     "AND included=1 AND id!=?", (job_id, episode_id, skip_item)):
        if highlight_usage.overlaps(start, end, i["start_sec"], i["end_sec"]):
            return i
    return None


def replace_item(job_id: int, item_id: int, cand_id: int = 0, segment_id: int = 0) -> dict:
    """THAY THẾ: put another passage in the place of one clip of the arc: same position, same role, the narration
    around it is kept (the user edits it). The new passage is a candidate of this job (cand_id) or a highlight of the
    library (segment_id, added to the candidates of the job so it can be swapped back later). The old passage goes
    back to the unused candidates."""
    if busy(job_id):
        return {"error": "video đang chạy: chờ xong rồi thay"}
    it = db.row("SELECT * FROM compile_items WHERE id=? AND job_id=?", (item_id, job_id))
    if not it:
        return {"error": "không có clip này trong mạch"}
    if it["kind"] == "seed":
        return {"error": "đoạn mở đầu là đoạn bạn chọn để tạo video: muốn đổi thì tạo video mới từ đoạn khác"}
    if cand_id:
        cd = db.row("SELECT * FROM compile_candidates WHERE id=? AND job_id=?", (cand_id, job_id))
        if not cd:
            return {"error": "không có ứng viên này"}
    elif segment_id:
        sg = db.row("SELECT * FROM segments WHERE id=?", (segment_id,))
        if not sg or sg["start_sec"] is None or sg["end_sec"] is None:
            return {"error": "không có đoạn highlight này (hoặc đoạn không có mốc thời gian)"}
        cd = None
    else:
        return {"error": "chưa chọn đoạn thay thế"}
    ep, st, en = (cd or sg)["episode_id"], float((cd or sg)["start_sec"]), float((cd or sg)["end_sec"])
    if en - st < 5:
        return {"error": "đoạn quá ngắn"}
    dup = _overlap_in_arc(job_id, ep, st, en, item_id)
    if dup:
        return {"error": f"đoạn này trùng clip {dup['ord']} đã có trong mạch ({dup['title']})"}
    src = topic_scan.resolve_source(ep, st, en)
    if src["kind"] == "missing":
        return {"error": "video gốc của đoạn này đã xoá và không còn clip nào chứa nó"}
    with db.tx() as c:
        if cd is None:                  # a library highlight becomes a candidate of this job
            new_cand = c.execute("INSERT INTO compile_candidates(job_id, episode_id, start_sec, end_sec, title, summary_vi, "
                                 "point_en, ends_en, score, source_kind, source_path, source_offset, tier) "
                                 "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (job_id, ep, st, en, sg["title"], sg["summary_vi"], sg["summary_en"], None,
                                  sg["final_score"], src["kind"], src["path"], src["offset"], None)).lastrowid
            title, summary = sg["title"], sg["summary_vi"]
        else:
            new_cand, title, summary = cd["id"], cd["title"], cd["summary_vi"]
        c.execute("UPDATE compile_items SET cand_id=?, episode_id=?, start_sec=?, end_sec=?, title=?, summary_vi=?, why_vi=?, "
                  "included=1, source_kind=?, source_path=?, source_offset=? WHERE id=? AND job_id=?",
                  (new_cand, ep, st, en, title, summary,
                   f"thay thế tay cho «{(it['title'] or '')[:120]}» (sửa lời dẫn trước/sau cho khớp đoạn mới)",
                   src["kind"], src["path"], src["offset"], item_id, job_id))
    _set(job_id, error=None)
    return {"ok": True, "message": "Đã thay đoạn. Sửa lời dẫn trước/sau cho khớp rồi bấm Dựng lại video: "
                                   "số lần dùng chỉ cộng khi video dựng xong."}


def library_choices(job_id: int, q: str, limit: int = 40) -> list[dict]:
    """Highlights of the library for the THAY THẾ dialog: text search (default: the core keyword of the job)."""
    from .. import search
    rows = search.search(q, kind="highlight", limit=limit) if q.strip() else []
    if not rows:
        return []
    ids = [r["id"] for r in rows]
    secs = {r["id"]: r for r in db.rows(f"SELECT id, start_sec, end_sec FROM segments WHERE id IN ({','.join('?' * len(ids))})", ids)}
    in_arc = db.rows("SELECT episode_id, start_sec, end_sec FROM compile_items WHERE job_id=? AND included=1", (job_id,))
    out = []
    for r in rows:
        s = secs.get(r["id"]) or {}
        if s.get("start_sec") is None or s.get("end_sec") is None:
            continue
        out.append({"id": r["id"], "episode_id": r["episode_id"], "guest": r.get("guest") or "", "title": r.get("title") or "",
                    "summary_vi": r.get("summary_vi") or "", "start_sec": s["start_sec"], "end_sec": s["end_sec"],
                    "start_hms": sec_to_hms(s["start_sec"]), "end_hms": sec_to_hms(s["end_sec"]),
                    "dur": round(s["end_sec"] - s["start_sec"]), "score": r.get("final_score"),
                    "in_arc": any(a["episode_id"] == r["episode_id"] and
                                  highlight_usage.overlaps(s["start_sec"], s["end_sec"], a["start_sec"], a["end_sec"])
                                  for a in in_arc)})
    return out


# ---------------------------------------------------------------- step 4: build the video
def _run(cmd: list, cwd: Path | None = None, timeout: int = 7200) -> subprocess.CompletedProcess:
    p = subprocess.run([str(x) for x in cmd], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, creationflags=_NO_WIN)
    if p.returncode != 0:
        from ..util import ffmpeg_error_summary
        raise RuntimeError(ffmpeg_error_summary(p.stderr or p.stdout or "") or f"lệnh lỗi ({p.returncode})")
    return p


def _video_encoder() -> list[str]:
    """NVENC when the GPU encodes (tested once on a tiny clip), else x264."""
    global _encoder
    if _encoder is None:
        _encoder = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
        if (db.get_setting("compile_video_encoder") or "auto") != "x264":
            try:
                _run([config.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=black:s=256x256:d=0.2", "-c:v", "h264_nvenc",
                      "-f", "null", "-"], timeout=60)
                _encoder = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
            except Exception:  # noqa: BLE001
                pass
    return _encoder


_hw_dec: dict[tuple[str, bool], bool] = {}


def _hw_decode(src, on_gpu: bool) -> list[str]:
    """Decode the source on the GPU (NVDEC). Sources are mostly YouTube AV1, whose software decoder costs ~4-5 cores
    per stream. on_gpu keeps the frames on the GPU for NVENC (only when the command has no -vf); otherwise they are
    copied back for the CPU filters. Tested once per source on 1 s, so a file NVDEC can't take decodes on the CPU."""
    if "nvenc" not in " ".join(_video_encoder()):
        return []
    args = ["-hwaccel", "cuda", *(["-hwaccel_output_format", "cuda"] if on_gpu else [])]
    key = (str(src), on_gpu)
    if key not in _hw_dec:
        try:
            _run([config.FFMPEG, "-v", "error", *args, "-i", src, "-t", "1", "-an", "-c:v", "h264_nvenc",
                  "-f", "null", "-"], timeout=60)
            _hw_dec[key] = True
        except Exception:  # noqa: BLE001
            _hw_dec[key] = False
    return args if _hw_dec[key] else []


def _audio_args() -> list[str]:
    return ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]


def _key(*parts) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:10]


def _tts(text: str, out: Path) -> float:
    """Narration mp3 through Creater Vid's gen.py (Studio's own ElevenLabs key when set, else Creater's; English
    narrator voice of Creater unless compile_voice_id)."""
    if out.is_file() and out.stat().st_size > 1000:
        return ffprobe_duration(out)
    if not CREATER_PY.is_file() or not GEN_PY.is_file():
        raise RuntimeError(f"không thấy Creater Vid ({GEN_PY}) để đọc lời dẫn bằng ElevenLabs")
    tf = out.with_suffix(".txt")
    tf.write_text(text.strip(), encoding="utf-8")
    cmd = [CREATER_PY, "-X", "utf8", GEN_PY, "tts", "--text-file", tf, "--out", out, "--lang", "en",
           "--what", f"jre-studio compile {out.stem}"]
    if db.get_setting("compile_voice_id"):
        cmd += ["--voice", db.get_setting("compile_voice_id")]
    if db.get_setting("compile_tts_model"):
        cmd += ["--model", db.get_setting("compile_tts_model")]
    # cwd = the parts folder: no project.json above it, so gen.py keeps no film budget/ledger for this call
    p = subprocess.run([str(x) for x in cmd], cwd=out.parent, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=900, creationflags=_NO_WIN, env=eleven.gen_env())
    if p.returncode != 0 or not out.is_file():
        msg = (p.stdout + "\n" + p.stderr).strip().splitlines()
        raise RuntimeError(eleven.explain(" · ".join(msg[-3:])[:500]))
    return ffprobe_duration(out)


def _clip_part(it: dict, out: Path) -> None:
    if out.is_file() and out.stat().st_size > 10000:
        return
    start = max(0.0, it["start_sec"] - (it["source_offset"] or 0))
    dur = it["end_sec"] - it["start_sec"]
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
          f"fps={FPS},format=yuv420p")
    af = (f"aresample=48000,afade=t=in:d=0.15,afade=t=out:st={max(0.0, dur - 0.25):.2f}:d=0.25,"
          "loudnorm=I=-16:TP=-1.5:LRA=11")
    tmp = out.with_suffix(".tmp.mp4")
    _run([config.FFMPEG, "-v", "error", "-y", *_hw_decode(it["source_path"], False), "-ss", f"{start:.3f}", "-i", it["source_path"], "-t", f"{dur:.3f}",
          "-vf", vf, "-af", af, *_video_encoder(), *_audio_args(), "-movflags", "+faststart", tmp])
    tmp.replace(out)


def _wrap(text: str, width: int = 46) -> str:
    lines, cur = [], ""
    for w in text.split():
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines)


def _card_part(text: str, voice: Path, voice_sec: float, bg_src: dict | None, out: Path, parts: Path) -> None:
    """Narration card: blurred, darkened frame of the next clip, the narration text, the ElevenLabs voice."""
    if out.is_file() and out.stat().st_size > 10000:
        return
    bg = out.with_suffix(".bg.jpg")
    if bg_src and bg_src.get("path"):
        t = max(0.0, bg_src["start_sec"] - (bg_src["source_offset"] or 0) + 2)
        try:
            _run([config.FFMPEG, "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", bg_src["path"], "-frames:v", "1", bg],
                 timeout=120)
        except Exception:  # noqa: BLE001
            bg.unlink(missing_ok=True)
    font = parts / "font.ttf"
    if not font.exists() and FONT.is_file():
        shutil.copy2(FONT, font)
    show_text = db.get_setting("compile_card_text") != "0" and font.exists()
    txt = out.with_suffix(".card.txt")
    txt.write_text(_wrap(_say_text(text)), encoding="utf-8", newline="\n")     # \r would show as an empty line
    dur = voice_sec + 1.0
    vin = ["-loop", "1", "-i", bg.name] if bg.exists() else ["-f", "lavfi", "-i", f"color=c=0x101014:s={W}x{H}"]
    vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,boxblur=24:2,"
          "eq=brightness=-0.28:saturation=0.7")
    if show_text:
        vf += (f",drawtext=fontfile={font.name}:textfile={txt.name}:fontcolor=white:fontsize=50:line_spacing=16:"
               "text_align=C:x=(w-text_w)/2:y=(h-text_h)/2:shadowcolor=black@0.7:shadowx=2:shadowy=2:"
               f"alpha='min(1,t/0.6)'")
    vf += f",fps={FPS},format=yuv420p[v]"
    af = "[1:a]aresample=48000,adelay=400|400,apad,loudnorm=I=-16:TP=-1.5:LRA=11[a]"
    tmp = out.with_suffix(".tmp.mp4")
    _run([config.FFMPEG, "-v", "error", "-y", *vin, "-i", voice.name, "-filter_complex", f"{vf};{af}",
          "-map", "[v]", "-map", "[a]", "-t", f"{dur:.2f}", *_video_encoder(), *_audio_args(), "-movflags", "+faststart",
          tmp.name], cwd=parts)
    tmp.replace(out)


def _plan_parts(job: dict) -> list[dict]:
    """Play order: seed, intro, clip 2, bridge, clip 3, … last clip, outro."""
    its = [i for i in items(job["id"]) if i["included"]]
    plan = []
    for n, it in enumerate(its):
        plan.append({"type": "clip", "item": it})
        nxt = its[n + 1] if n + 1 < len(its) else None
        text = (job.get("intro_text") if n == 0 else it.get("bridge_text")) if nxt else job.get("outro_text")
        if text and _say_text(text):
            plan.append({"type": "narration", "text": text, "next": nxt or it,
                         "label": "intro" if n == 0 and nxt else ("outro" if not nxt else f"bridge {it['ord']}→{nxt['ord']}")})
    return plan


# ---------------------------------------------------------------- zoom: every clip of the video is a zoomed one
def _zoom_cache(parts: Path, episode_id: str, start: float, end: float) -> Path:
    return parts / f"zoom_{episode_id}_{_key(episode_id, round(start, 2), round(end, 2))}.mp4"


def zoomed_source(episode_id: str, start: float, end: float, parts: Path | None = None) -> dict | None:
    """A zoomed file that already covers the passage: the zoomed clip of a highlight containing it (same timeline as
    the highlight), else the passage zoomed by an earlier build of this video. None = it still has to be zoomed."""
    for sg in db.rows("SELECT start_sec, end_sec, clip_zoomed_path FROM segments WHERE episode_id=? AND clip_zoomed_path "
                      "IS NOT NULL AND status NOT IN ('archived') AND start_sec<=? AND end_sec>=? ORDER BY end_sec-start_sec",
                      (episode_id, start + 1, end - 1)):
        if media_ok(Path(sg["clip_zoomed_path"]), sg["end_sec"] - sg["start_sec"]):
            return {"path": sg["clip_zoomed_path"], "offset": float(sg["start_sec"]), "how": "highlight"}
    if parts is not None:
        z = _zoom_cache(parts, episode_id, start, end)
        if media_ok(z, end - start):
            return {"path": str(z), "offset": float(start), "how": "built"}
    return None


def zoom_state(job: dict, its: list[dict]) -> None:
    """For the review page: which clips have a zoomed version already, which will be zoomed at build time."""
    parts = out_dir(job) / "parts"
    for it in its:
        z = zoomed_source(it["episode_id"], it["start_sec"], it["end_sec"], parts)
        it["zoom_how"] = z["how"] if z else None


def _ensure_zoom(job_id: int, clips: list[dict], parts: Path) -> None:
    """Sets play_path/play_offset on every clip: its zoomed version, rendered now through Podcast Zoom when missing
    (passage cut at its original size first, then zoomed with the Studio's zoom settings)."""
    need = []
    for it in clips:
        z = zoomed_source(it["episode_id"], it["start_sec"], it["end_sec"], parts)
        if z:
            it.update(play_path=z["path"], play_offset=z["offset"])
        elif db.get_setting("compile_require_zoom") == "0":
            it.update(play_path=it["source_path"], play_offset=it["source_offset"])
        else:
            need.append(it)
    if not need:
        return
    pairs = []
    for n, it in enumerate(need, 1):
        _check_stop(job_id)
        _progress(job_id, f"cắt đoạn chưa có bản zoom {n}/{len(need)} ({it['episode_id']}) để gửi Podcast Zoom")
        raw = parts / f"raw_{it['episode_id']}_{_key(it['episode_id'], round(it['start_sec'], 2), round(it['end_sec'], 2))}.mp4"
        dur = it["end_sec"] - it["start_sec"]
        if not media_ok(raw, dur):
            tmp = raw.with_suffix(".tmp.mp4")
            _run([config.FFMPEG, "-v", "error", "-y", *_hw_decode(it["source_path"], True),
                  "-ss", f"{max(0.0, it['start_sec'] - (it['source_offset'] or 0)):.3f}",
                  "-i", it["source_path"], "-t", f"{dur:.3f}", *_video_encoder(), *_audio_args(), "-movflags", "+faststart", tmp])
            tmp.replace(raw)
        pairs.append((raw, _zoom_cache(parts, it["episode_id"], it["start_sec"], it["end_sec"])))
    from .zoom import zoom_files
    failed = zoom_files(pairs, progress_cb=lambda pct, msg: _progress(job_id, f"Podcast Zoom: {msg} ({pct or 0:.0f}%)"),
                        stop_flag=lambda: job_id in _stop)
    if failed:
        raise RuntimeError("zoom lỗi: " + "; ".join(failed)[:600])
    for it, (raw, out) in zip(need, pairs):
        it.update(play_path=str(out), play_offset=float(it["start_sec"]))
        raw.unlink(missing_ok=True)       # the zoomed file is what the video uses; the raw cut was only its input


def _run_build(job_id: int) -> None:
    try:
        job = get_job(job_id)
        folder = out_dir(job)
        parts = folder / "parts"
        parts.mkdir(parents=True, exist_ok=True)
        plan = _plan_parts(job)
        # sources may have changed since the scan (video re-downloaded, source auto-deleted): resolve again
        for p in plan:
            if p["type"] == "clip":
                it = p["item"]
                src = topic_scan.resolve_source(it["episode_id"], it["start_sec"], it["end_sec"])
                if src["kind"] == "missing":
                    raise RuntimeError(f"clip {it['ord']} ({it['episode_id']}): video nguồn không còn trên đĩa")
                it.update(source_kind=src["kind"], source_path=src["path"], source_offset=src["offset"])
        _set(job_id, status="building", error=None, failed_stage=None)
        _ensure_zoom(job_id, [p["item"] for p in plan if p["type"] == "clip"], parts)
        narr = [p for p in plan if p["type"] == "narration"]
        for n, p in enumerate(narr, 1):
            _check_stop(job_id)
            _progress(job_id, f"ElevenLabs đọc lời dẫn {n}/{len(narr)} ({p['label']})")
            voice = parts / f"voice_{_key(p['text'], db.get_setting('compile_voice_id'), db.get_setting('compile_tts_model'))}.mp3"
            p["voice"], p["voice_sec"] = voice, _tts(p["text"], voice)
        files = []
        for n, p in enumerate(plan, 1):
            _check_stop(job_id)
            if p["type"] == "clip":
                it = p["item"]
                _progress(job_id, f"cắt clip {it['ord']} ({it['episode_id']}, {it['dur'] // 60}:{it['dur'] % 60:02d}) · "
                                  f"phần {n}/{len(plan)}")
                f = parts / f"clip_{_key(it['play_path'], it['start_sec'], it['end_sec'], W, H)}.mp4"
                _clip_part({**it, "source_path": it["play_path"], "source_offset": it["play_offset"]}, f)
            else:
                _progress(job_id, f"dựng khung lời dẫn {p['label']} · phần {n}/{len(plan)}")
                nx = p["next"]
                f = parts / f"card_{_key(p['voice'].name, nx['play_path'], nx['start_sec'], db.get_setting('compile_card_text'))}.mp4"
                _card_part(p["text"], p["voice"], p["voice_sec"],
                           {"path": nx["play_path"], "start_sec": nx["start_sec"], "source_offset": nx["play_offset"]},
                           f, parts)
            p["file"] = f
            files.append(f)
        _check_stop(job_id)
        _progress(job_id, f"ghép {len(files)} phần thành một video")
        lst = parts / "concat.txt"
        lst.write_text("".join(f"file '{f.name}'\n" for f in files), encoding="utf-8")
        slug = slugify(job.get("title_en") or job.get("topic_en") or "tong-hop", 60)
        final = folder / f"{slug}.mp4"
        tmp = folder / f"{slug}.tmp.mp4"
        _run([config.FFMPEG, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst.name, "-c", "copy",
              "-movflags", "+faststart", tmp.resolve()], cwd=parts)
        tmp.replace(final)
        _write_sidecars(job, plan, folder, slug)
        total = ffprobe_duration(final)
        _set(job_id, status="done", out_dir=str(folder), final_path=str(final), final_sec=total, error=None,
             progress_msg=f"xong · {sec_to_hms(total)} · {final}")
        # mốc "đã dùng" của sổ đếm highlight: video dựng xong. Dựng lại cùng video thì ghi đè, không cộng trùng.
        highlight_usage.record_build(job_id, [p["item"] for p in plan if p["type"] == "clip"], str(final))
        log.info("compile %s built %s (%.0fs)", job_id, final, total)
        _note(job_id, "done", "Video tổng hợp đã dựng xong", f"{sec_to_hms(total)} · {final.name}")
    except Exception as e:  # noqa: BLE001
        log.exception("compile %s build failed", job_id)
        _set(job_id, status="failed" if not items(job_id) else "review", error=f"dựng lỗi: {e}"[:1000],
             failed_stage="build")
        _note(job_id, "error", "Dựng video tổng hợp lỗi", str(e) + " · sửa xong bấm ▶ Chạy tiếp (phần đã làm được giữ lại)")
    finally:
        _stop.discard(job_id)


def _yt_stamp(sec: float, long: bool) -> str:
    """YouTube description timestamp: 0:00 / 12:34 under an hour, 0:00:00 / 1:02:03 from an hour up."""
    s = int(sec)
    h, m, x = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{x:02d}" if long else f"{m}:{x:02d}"


def chapter_lines(plan: list[dict], durs: list[float]) -> list[str]:
    """One chapter per clip. A chapter starts at the narration that leads into its clip (intro / bridge), so a click
    on it lands on the set-up of that clip; the first one is at 0:00 as YouTube requires."""
    long = sum(durs) >= 3600
    t, start, out = 0.0, None, []
    for p, d in zip(plan, durs):
        if start is None:
            start = t
        if p["type"] == "clip":
            it = p["item"]
            title = re.sub(r"\s+", " ", it.get("title") or f"Clip {it.get('ord')}").strip()
            guest = (it.get("guest") or "").strip()
            out.append(f"{_yt_stamp(0 if not out else start, long)} {title}" + (f" ({guest})" if guest and guest not in title else ""))
            start = None
        t += d
    # the outro has no clip after it: it stays in the last chapter
    return out


def _write_chapters(folder: Path, plan: list[dict], durs: list[float]) -> list[str]:
    lines = chapter_lines(plan, durs)
    (folder / "chapters.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_json(folder / "timeline.json", [{"type": p["type"], "file": Path(p["file"]).name, "sec": round(d, 3),
                                           "item_id": p["item"]["id"] if p["type"] == "clip" else None,
                                           "label": p.get("label")} for p, d in zip(plan, durs)])
    return lines


def refresh_chapters(job_id: int) -> dict:
    """Re-writes chapters.txt of a built video from the parts it was joined from (parts/concat.txt), e.g. for a video
    built before chapters started at the narration. Clip titles come from the current arc."""
    job = get_job(job_id)
    if not job or not job.get("out_dir"):
        return {"error": "video chưa dựng"}
    if busy(job_id):
        return {"error": "video đang chạy"}
    folder = Path(job["out_dir"])
    lst = folder / "parts" / "concat.txt"
    if not lst.is_file():
        return {"error": "không còn thư mục parts của lần dựng: bấm Dựng lại video"}
    names = re.findall(r"^file '(.+)'$", lst.read_text(encoding="utf-8"), re.M)
    plan = _plan_parts(job)
    kinds = ["clip" if n.startswith("clip_") else "narration" for n in names]
    if kinds != [p["type"] for p in plan]:
        return {"error": "mạch đã đổi so với lần dựng (thêm/bỏ/đổi lời dẫn): bấm Dựng lại video để có mốc đúng"}
    files = [folder / "parts" / n for n in names]
    if not all(f.is_file() for f in files):
        return {"error": "thiếu file phần trong thư mục parts: bấm Dựng lại video"}
    for p, f in zip(plan, files):
        p["file"] = f
    lines = _write_chapters(folder, plan, [ffprobe_duration(f) for f in files])
    return {"ok": True, "chapters": "\n".join(lines), "message": f"đã tạo lại {len(lines)} mốc"}


def _write_sidecars(job: dict, plan: list[dict], folder: Path, slug: str) -> None:
    """chapters.txt (YouTube timestamps), timeline.json, compilation_<slug>.json (arc + narration), cut_multi_<slug>.json."""
    chapters = _write_chapters(folder, plan, [ffprobe_duration(p["file"]) for p in plan])
    clips = [p["item"] for p in plan if p["type"] == "clip"]
    write_json(folder / f"compilation_{slug}.json", {
        "version": 2, "type": "rabbit-hole-compilation", "source": "jre-studio video tổng hợp", "theme": job.get("topic_en"),
        "title": job.get("title_en"), "seed_segment_id": job["seed_segment_id"], "chapters": chapters,
        "source_episodes": sorted({c["episode_id"] for c in clips}),
        "narration": {"engine": "elevenlabs (Creater Vid gen.py)", "voice_id": db.get_setting("compile_voice_id") or "Creater: en",
                      "intro_v3": job.get("intro_text"), "outro_v3": job.get("outro_text")},
        "arc": [{"order": n, "role": c["role"], "episode_id": c["episode_id"], "source_video": Path(c["source_path"]).name,
                 "start": sec_to_hms(c["start_sec"]), "end": sec_to_hms(c["end_sec"]), "title": c["title"],
                 "why": c.get("why_vi"), "bridge_out_v3": c.get("bridge_text") if n < len(clips) else None}
                for n, c in enumerate(clips, 1)],
    })
    full = [c for c in clips if c["source_kind"] == "full"]
    write_json(folder / f"cut_multi_{slug}.json", {
        "version": 2, "type": "multi-source-cutlist", "theme": job.get("topic_en"), "source": "jre-studio video tổng hợp",
        "source_episodes": sorted({c["episode_id"] for c in full}),
        "segments": [{"order": n, "episode_id": c["episode_id"], "source_video": Path(c["source_path"]).name,
                      "start": sec_to_hms(c["start_sec"]), "end": sec_to_hms(c["end_sec"]), "title": c["title"]}
                     for n, c in enumerate(clips, 1) if c["source_kind"] == "full"],
    })


def chapters_text(job: dict) -> str:
    if job.get("out_dir"):
        p = Path(job["out_dir"]) / "chapters.txt"
        if p.is_file():
            return p.read_text(encoding="utf-8")
    return ""


def recover_after_restart() -> None:
    """Threads die with the process: a job cut short goes back to a state the user can resume from."""
    with db.tx() as c:
        c.execute("UPDATE compile_jobs SET failed_stage=CASE status WHEN 'scanning' THEN 'scan' WHEN 'arranging' "
                  "THEN 'arrange' WHEN 'building' THEN 'build' ELSE 'topic' END "
                  "WHERE status IN ('queued','topic','scanning','arranging','building')")
        c.execute("UPDATE compile_jobs SET status='failed', error='studio khởi động lại giữa chừng' "
                  "WHERE status IN ('queued','topic','scanning')")
        c.execute("UPDATE compile_jobs SET status=CASE WHEN EXISTS(SELECT 1 FROM compile_items i WHERE i.job_id=compile_jobs.id) "
                  "THEN 'review' ELSE 'failed' END, error='studio khởi động lại giữa chừng' WHERE status IN ('arranging','building')")
