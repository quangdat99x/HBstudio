"""Chọn Python có thư viện cần cho một việc, bằng cách chạy thật `python -c "import <module>"`.

Mỗi máy cài Python ở chỗ khác nhau và thư viện không đi theo Git (THU-VIEN.md mục 1, 3): `C:\\Python314` trên máy phụ
có thể không có faster-whisper hay yt-dlp, trong khi pythoncore-3.14 hoặc `.venv` của Cutter / Downloader thì có. Thay
vì gọi cứng một đường dẫn, các tool hỏi module này: nó thử lần lượt từng Python, Python đầu tiên import được đủ module
thì dùng và nhớ trong tiến trình (lần sau không chạy subprocess nữa). Không tìm được thì trả về None và KHÔNG nhớ, để
lần gọi sau thử lại (người dùng vừa cài thêm thư viện chẳng hạn).

Thứ tự thử:
    1. các đường dẫn `prefer` (thường là `.venv` của tool có thư viện đó),
    2. C:\\Python314\\python.exe (Python "chính" do _setup\\cai-dat.bat cài),
    3. mọi %LOCALAPPDATA%\\Python\\pythoncore-3.*\\python.exe (Python Install Manager), bản mới nhất trước,
    4. `python` trên PATH.

Chỉ dùng thư viện chuẩn, chạy được trên Python 3.12 và 3.14. Mỗi tool nạp file này theo đường dẫn
(`TOOLS_ROOT / "_pyfind.py"`, xem `DataBase/studio/config.py`), vì mỗi tool chạy trong một interpreter riêng.

    import _pyfind
    py = _pyfind.whisper_python(prefer=[r"...\\video-cutter-portable\\.venv\\Scripts\\python.exe"])
    if not py:
        raise RuntimeError(_pyfind.missing_message(_pyfind.WHISPER_MODULES, prefer=[...]))

Chạy tay để xem máy này chọn gì:  python _pyfind.py faster_whisper ctranslate2 av
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

WHISPER_MODULES = ("faster_whisper", "ctranslate2", "av")
YTDLP_MODULES = ("yt_dlp",)

PROBE_TIMEOUT = 90          # giây cho một lần `import`: faster_whisper kéo theo ctranslate2 + tokenizers, lần đầu khá chậm
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Script chạy trong Python được thử: import từng module, báo module ĐẦU TIÊN thiếu (rule 5 THU-VIEN.md: nêu đúng tên).
_PROBE = (
    "import importlib, sys\n"
    "for m in sys.argv[1:]:\n"
    "    try:\n"
    "        importlib.import_module(m)\n"
    "    except BaseException as e:\n"
    "        print('MISSING', m, type(e).__name__ + ': ' + str(e)[:200].replace('\\n', ' '))\n"
    "        sys.exit(3)\n"
    "print('OK', sys.version.split()[0])\n"
)

_lock = threading.Lock()
_found: dict[tuple, str] = {}            # (modules, prefer) -> python đã import được
_ok_probe: set[tuple[str, tuple]] = set()   # (python, modules) đã import được (chỉ nhớ kết quả tốt)


def _norm_modules(modules) -> tuple[str, ...]:
    if isinstance(modules, str):
        modules = [modules]
    out = []
    for m in modules:
        m = str(m).strip()
        if m and m not in out:
            out.append(m)
    return tuple(out)


def _norm_prefer(prefer) -> tuple[str, ...]:
    if not prefer:
        return ()
    if isinstance(prefer, (str, Path)):
        prefer = [prefer]
    return tuple(str(p) for p in prefer if p)


def _version_key(p: Path):
    """pythoncore-3.14-64 trước pythoncore-3.9-64 (so theo số, không theo chữ)."""
    nums = [int(x) for x in re.findall(r"\d+", p.parent.name)]
    return nums, p.parent.name


def candidates(prefer=()) -> list[str]:
    """Các Python sẽ thử, đúng thứ tự, chỉ những cái có thật trên máy, không trùng."""
    out: list[str] = []
    seen: set[str] = set()

    def add(p) -> None:
        s = str(p)
        key = os.path.normcase(os.path.normpath(s))
        if key in seen:
            return
        seen.add(key)
        out.append(s)

    for p in _norm_prefer(prefer):
        if Path(p).is_file():
            add(p)
    main = Path(r"C:\Python314\python.exe")  # may-phu-ok
    if main.is_file():
        add(main)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        cores = [p for p in Path(local, "Python").glob("pythoncore-3.*/python.exe") if p.is_file()]
        for p in sorted(cores, key=_version_key, reverse=True):
            add(p)
    on_path = shutil.which("python")
    if on_path:
        add(on_path)
    return out


def can_import(python, modules, timeout: float = PROBE_TIMEOUT) -> tuple[bool, str]:
    """Chạy thật `python -c "import ..."`. (True, "3.14.0") khi được; (False, "thiếu yt_dlp: ModuleNotFoundError ...")
    khi không. Kết quả tốt được nhớ trong tiến trình."""
    python = str(python)
    mods = _norm_modules(modules)
    if not mods:
        return True, ""
    key = (os.path.normcase(os.path.normpath(python)), mods)
    if key in _ok_probe:
        return True, "đã kiểm tra"
    if not Path(python).is_file() and not shutil.which(python):
        return False, "không có file"
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    try:
        r = subprocess.run([python, "-c", _PROBE, *mods], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=env, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False, f"import quá {int(timeout)} giây không xong"
    except OSError as e:
        return False, f"không chạy được: {e}"
    out = (r.stdout or "").strip().splitlines()
    last = out[-1] if out else ""
    if r.returncode == 0 and last.startswith("OK"):
        _ok_probe.add(key)
        return True, last[3:].strip()
    if last.startswith("MISSING "):
        name, _, detail = last[8:].partition(" ")
        return False, f"thiếu {name}: {detail}".rstrip(": ")
    err = (r.stderr or "").strip().splitlines()
    return False, f"mã {r.returncode}: {err[-1][:200] if err else 'không có thông báo'}"


def find(modules, prefer=(), timeout: float = PROBE_TIMEOUT) -> str | None:
    """Đường dẫn Python đầu tiên (theo thứ tự ở đầu file) import được hết `modules`; None khi không có cái nào.
    Kết quả tốt được nhớ cho cả tiến trình; không tìm được thì không nhớ."""
    mods = _norm_modules(modules)
    pref = _norm_prefer(prefer)
    key = (mods, pref)
    hit = _found.get(key)
    if hit:
        return hit
    with _lock:
        hit = _found.get(key)
        if hit:
            return hit
        for py in candidates(pref):
            ok, _ = can_import(py, mods, timeout)
            if ok:
                _found[key] = py
                return py
    return None


def explain(modules, prefer=(), timeout: float = PROBE_TIMEOUT) -> list[tuple[str, bool, str]]:
    """[(python, import được?, chi tiết)] cho từng Python đã thử: để báo lỗi hoặc hiện trên trang kiểm tra."""
    mods = _norm_modules(modules)
    return [(py,) + can_import(py, mods, timeout) for py in candidates(prefer)]


def missing_message(modules, prefer=(), timeout: float = PROBE_TIMEOUT) -> str:
    """Thông báo tiếng Việt khi không có Python nào import được `modules`: nêu module thiếu ở từng Python đã thử."""
    mods = _norm_modules(modules)
    tried = explain(mods, prefer, timeout)
    head = f"Không có Python nào trên máy import được {', '.join(mods)}."
    if not tried:
        return head + " Không tìm thấy python.exe nào (C:\\Python314, pythoncore-3.*, PATH)."
    lines = [f"  - {py}: {detail}" for py, ok, detail in tried if not ok]
    if not lines:                                        # every Python tried imports them now: the caller can retry
        return f"Các Python trên máy đều import được {', '.join(mods)} ({', '.join(py for py, _, _ in tried)}): thử lại."
    return head + " Đã thử:\n" + "\n".join(lines) + \
        f"\nCài thư viện vào một trong các Python đó (xem THU-VIEN.md mục 6), ví dụ: python -m pip install {' '.join(_pip_names(mods))}"


_PIP = {"faster_whisper": "faster-whisper", "yt_dlp": "yt-dlp", "flask_socketio": "flask-socketio", "av": "av<19"}


def _pip_names(mods) -> list[str]:
    return [_PIP.get(m, m) for m in mods]


def whisper_python(prefer=()) -> str | None:
    """Python chạy faster-whisper (faster_whisper + ctranslate2 + av), None khi máy không có."""
    return find(WHISPER_MODULES, prefer)


def ytdlp_python(prefer=()) -> str | None:
    """Python chạy `-m yt_dlp`, None khi máy không có."""
    return find(YTDLP_MODULES, prefer)


def forget() -> None:
    """Quên kết quả đã nhớ (sau khi cài thêm thư viện, hoặc trong test)."""
    with _lock:
        _found.clear()
        _ok_probe.clear()


def _main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    mods = _norm_modules(argv) or WHISPER_MODULES
    print(f"Module cần: {', '.join(mods)}")
    for py, ok, detail in explain(mods):
        print(f"  {'OK  ' if ok else 'KHÔNG'} {py}  ({detail})")
    py = find(mods)
    print(f"Chọn: {py}" if py else "Chọn: không có Python nào")
    return 0 if py else 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
