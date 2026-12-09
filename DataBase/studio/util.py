"""Small helpers shared by ingest, pipeline and UI."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import config


def kw_norm(s) -> str:
    """Key of a search keyword: lower case, single spaces ('' for None)."""
    return " ".join(str(s or "").lower().split())


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- timestamps
def hms_to_sec(value) -> float:
    """Accepts 'HH:MM:SS', 'MM:SS', 'H:MM:SS.s' or a number. Raises ValueError otherwise."""
    if value is None:
        raise ValueError("empty timestamp")
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace("，", ",")
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    parts = s.split(":")
    if not 1 <= len(parts) <= 3 or not all(re.fullmatch(r"\d+(\.\d+)?", p.strip()) for p in parts):
        raise ValueError(f"bad timestamp: {value!r}")
    parts = [float(p) for p in parts]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    h, m, sec = parts
    return h * 3600 + m * 60 + sec


def sec_to_hms(sec: float) -> str:
    sec = max(0, int(round(sec)))
    return f"{sec // 3600:02d}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"


# ---------------------------------------------------------------- YouTube links
_RE_YT_ID = (
    re.compile(r"(?:youtube\.com|youtube-nocookie\.com)/(?:watch\?(?:[^#]*&)?v=|shorts/|live/|embed/|v/)([A-Za-z0-9_-]{11})"),
    re.compile(r"youtu\.be/([A-Za-z0-9_-]{11})"),
)


def youtube_video_id(url: str) -> Optional[str]:
    """Video id of a YouTube video link; None for anything else (a channel page, a playlist, or the thumbnail /
    preview image link YouTube gives when you right-click the hover preview: i.ytimg.com/.../mqdefault_6s.webp)."""
    for rx in _RE_YT_ID:
        m = rx.search((url or "").strip())
        if m:
            return m.group(1)
    return None


def check_youtube_url(url: str) -> Optional[str]:
    """Error message when the link is not a YouTube video link, else None."""
    u = (url or "").strip()
    if not u:
        return "thiếu link"
    if youtube_video_id(u):
        return None
    if re.search(r"ytimg\.com|\.(?:webp|jpe?g|png|gif)(?:\?|$)", u, re.I):
        return ("đây là link ẢNH thumbnail/preview của YouTube, không phải link video: mở video rồi copy link trên "
                "thanh địa chỉ (youtube.com/watch?v=...) hoặc dùng Chia sẻ → Sao chép liên kết")
    if re.search(r"youtube\.com/(?:@|channel/|c/|user/|playlist)", u, re.I):
        return "đây là link kênh/playlist, không phải link một video: cần link youtube.com/watch?v=... hoặc youtu.be/..."
    if "youtu" in u.lower():
        return "không nhận ra mã video trong link này: cần dạng youtube.com/watch?v=... hoặc youtu.be/..."
    return "chỉ nhận link video YouTube (youtube.com/watch?v=... hoặc youtu.be/...)"


# ---------------------------------------------------------------- episodes
# How a show's file names look lives in its podcast profile (studio/podcasts.py, Cài đặt → Show podcast).
_RE_SUFFIX = re.compile(r"(?:_\d{6})+$")            # Cutter adds _HHMMSS when a folder already exists
_RE_PAREN = re.compile(r"\s*\(\d+\)$")               # downloader adds " (1)" for duplicates


def clean_stem(name: str) -> str:
    """Strip extension, Cutter time suffix and ' (1)' duplicate marker from a video/folder name."""
    # Only a real extension is cut: a name given without one may hold dots of its own ("Dr. Thomas Madden - … #353",
    # "… A.K.A.Headshot Don"), and cutting at the last dot left "Dr", which no show recognised any more.
    is_ext = re.fullmatch(r"\.[A-Za-z0-9]{1,5}", Path(name).suffix) is not None
    stem = Path(name).stem if is_ext and not name.endswith(")") else name
    if stem.lower().endswith((".mp4", ".mkv", ".webm", ".mov")):
        stem = stem.rsplit(".", 1)[0]
    stem = re.sub(r"\.f\d{2,4}$", "", stem)          # yt-dlp leaves "<title>.f616.mp4" behind when a merge is cut short
    stem = _RE_SUFFIX.sub("", stem)
    stem = _RE_PAREN.sub("", stem)
    return stem.strip()


def parse_episode_name(name: str) -> Optional[dict]:
    """Parse a video/folder name into {episode_id, podcast_id, number, guest} with the podcast profiles' file name
    patterns. None if no show recognises it."""
    from . import podcasts
    return podcasts.parse_name(clean_stem(name))


def video_episode_info(path) -> Optional[dict]:
    """Episode of a video file (or its transcript): a file inside Full\\<show>\\ belongs to that show (its pattern,
    the episode it already is, else the show's next free number); elsewhere the file name patterns decide."""
    from . import paths, podcasts
    p = Path(path)
    name = p.name.split(".transcript.")[0] if ".transcript." in p.name else p.name
    pid = paths.show_of_path(p)
    info = podcasts.assign(clean_stem(name), pid) if pid else parse_episode_name(name)
    return podcasts.part_for_video(info, name)      # second video of a multi-part episode: its own part id


def parse_episode_id(episode_id: str) -> Optional[dict]:
    """'JRE-2530' → {episode_id, podcast_id, number}; None for a malformed id or a podcast that has no profile."""
    from . import podcasts
    return podcasts.parse_id(episode_id)


# ---------------------------------------------------------------- Cutter naming (must match app.py)
def cutter_safe_title(title: str, index: int) -> str:
    safe = re.sub(r"[^\w\s-]", "", (title or "").strip())[:50].strip()
    safe = re.sub(r"\s+", "_", safe) or f"clip_{index}"
    return safe


def cutter_safe_stem(video_stem: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "_", video_stem)[:80].strip()


def clip_filename(index: int, title: str) -> str:
    return f"{index:02d}_{cutter_safe_title(title, index)}.mp4"


# ---------------------------------------------------------------- text
def strip_diacritics(text: str) -> str:
    """Vietnamese-aware ASCII folding: 'người khổng lồ' -> 'nguoi khong lo'."""
    if not text:
        return ""
    text = text.replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def norm_key(text: str) -> str:
    return re.sub(r"\s+", " ", strip_diacritics(text or "").lower()).strip()


def slugify(text: str, max_len: int = 60) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", strip_diacritics(text or "").lower()).strip("-")
    return s[:max_len].strip("-") or "item"


def sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path: Path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


# ---------------------------------------------------------------- media
def ffprobe_duration(path: Path) -> float:
    ffprobe = str(config.FFPROBE) if config.FFPROBE.exists() else "ffprobe"
    try:
        out = subprocess.run(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,   # JSON echoes the Vietnamese filename
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return float(json.loads(out.stdout)["format"]["duration"])
    except Exception:
        return 0.0


_MEDIA_OK: dict[str, tuple[int, int, float]] = {}     # path -> (size, mtime_ns, duration): probe each file version once


def media_ok(path: Path, expected_sec: Optional[float] = None) -> bool:
    """A finished media file: ffprobe can open it and it lasts about as long as expected.

    An MP4 whose writing was cut short (ffmpeg killed or the tool stopped mid-clip) has no moov atom: it has a
    plausible size but no player, ffprobe or ffmpeg can open it.
    """
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return False
    if st.st_size < 1024:
        return False
    hit = _MEDIA_OK.get(str(path))
    if hit and hit[:2] == (st.st_size, st.st_mtime_ns):
        duration = hit[2]
    else:
        duration = ffprobe_duration(path)
        _MEDIA_OK[str(path)] = (st.st_size, st.st_mtime_ns, duration)
    if duration <= 0:
        return False
    return not expected_sec or expected_sec <= 3 or duration >= expected_sec * 0.9 - 1.0


def send_to_trash(path: Path) -> None:
    """Move a file to the Windows Recycle Bin (the user can still restore it). Raises OSError if the shell refuses.

    FOF_WANTNUKEWARNING makes Windows ask instead of silently deleting for good when a file is too big for the bin.
    """
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI, FOF_WANTNUKEWARNING = 3, 0x4, 0x10, 0x40, 0x400, 0x4000
    full = str(Path(path).resolve())
    if not Path(full).exists():
        raise OSError(f"không thấy file: {full}")
    buf = ctypes.create_unicode_buffer(full, len(full) + 2)     # pFrom needs a double null terminator
    op = SHFILEOPSTRUCTW(hwnd=None, wFunc=FO_DELETE, pFrom=ctypes.cast(buf, wintypes.LPCWSTR), pTo=None,
                         fFlags=FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc or op.fAnyOperationsAborted or Path(full).exists():
        raise OSError(f"không chuyển được vào Thùng rác (mã {rc:#x}, file đang mở?): {Path(full).name}")
    _MEDIA_OK.pop(full, None)


def discard_broken(path: Path) -> str:
    """Get a half-written media file out of the way: Recycle Bin, or rename to .broken when that fails."""
    try:
        send_to_trash(path)
        return f"{Path(path).name} → Thùng rác"
    except OSError:
        dst = Path(path).with_name(Path(path).name + ".broken")
        if dst.exists():
            dst = dst.with_name(f"{Path(path).name}.{int(Path(path).stat().st_mtime)}.broken")
        Path(path).replace(dst)
        return f"{Path(path).name} → {dst.name}"


_FFMPEG_ERR = re.compile(r"error|invalid|not found|failed|no such|denied|could not|unable|corrupt", re.I)


def ffmpeg_error_summary(text: str, limit: int = 400) -> str:
    """The lines of an ffmpeg/tool error that say what went wrong, without the version banner, plus a hint."""
    text = text or ""
    hints = []
    if "moov atom not found" in text:
        hints.append("file clip bị ghi dở (thiếu moov atom), thường do bước cắt bị ngắt giữa chừng")
    elif "No space left" in text:
        hints.append("ổ đĩa đầy")
    keep: list[str] = []
    for raw in text.splitlines():
        ln = re.sub(r"\s*:?\s*-?-enable-\S+.*$", "", raw).strip()     # tail of the "configuration: --enable-..." line
        ln = re.sub(r"^\[[^\]]*@ [0-9a-fx]+\]\s*", "", ln)              # "[in#0 @ 000002...] "
        if ln and _FFMPEG_ERR.search(ln) and not ln.lower().startswith(("configuration", "built with")) and ln not in keep:
            keep.append(ln)
    if not keep and text.strip():
        keep = [text.strip().splitlines()[-1]]
    return " — ".join(hints + [" · ".join(keep)] if keep else hints)[:limit]


def find_transcript(video_path: Path) -> Optional[Path]:
    stem = video_path.stem
    for cand in (video_path.with_name(f"{stem}.transcript.json"),
                 video_path.with_name(f"{stem}.transcript.txt")):
        if cand.exists():
            return cand
    return None


_RE_TXT_LINE = re.compile(r"^\[(\d{1,2}:\d{2}:\d{2})\]\s*(.*)$")


def load_transcript(path: Path) -> list[dict]:
    """Return [{start, end, text}] from a Whisper .transcript.json or .transcript.txt."""
    if path.suffix.lower() == ".json":
        data = read_json(path)
        segs = data.get("segments", data) if isinstance(data, dict) else data
        return [{"start": float(s["start"]), "end": float(s["end"]), "text": str(s.get("text", "")).strip()}
                for s in segs if "start" in s and "end" in s]
    lines = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            m = _RE_TXT_LINE.match(raw.strip())
            if m:
                lines.append({"start": hms_to_sec(m.group(1)), "end": None, "text": m.group(2)})
    for i, ln in enumerate(lines):
        ln["end"] = lines[i + 1]["start"] if i + 1 < len(lines) else ln["start"] + 5.0
    return lines


def transcript_to_txt(video_name: str, model: str, segments: list[dict]) -> str:
    out = [f"# Transcript: {video_name}", f"# Model: {model}", ""]
    out += [f"[{sec_to_hms(s['start'])}] {s['text']}" for s in segments]
    return "\n".join(out) + "\n"


def slice_transcript(segments: list[dict], start: float, end: float) -> str:
    parts = [f"[{sec_to_hms(s['start'])}] {s['text']}" for s in segments
             if s["start"] < end and (s["end"] or s["start"]) > start]
    return "\n".join(parts)
