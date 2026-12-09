"""Đồng bộ code bộ tool giữa các máy qua Git (repo GitHub private, remote `origin`, nhánh `main`).

Tool Manager gọi:
  status(fetch)   máy này có gì chưa đẩy, máy kia có gì chưa kéo về
  sync()          commit thay đổi của máy này → kéo bản mới (rebase) → đẩy lên; trả về file/tool vừa đổi
  startup_pull()  lúc mở Tool Manager: kéo bản mới nếu máy này không có thay đổi dở dang

Chỉ code đi qua Git (.gitignore loại database, venv, model, log, output, file bí mật), nên mỗi máy giữ
dữ liệu và cài đặt riêng.

MÁY CHÍNH / MÁY PHỤ (_sync_main.json, có trên GitHub): chỉ máy chính được commit và đẩy code. Máy phụ:
  - Git của máy đó bị khoá đẩy (remote.origin.pushurl giả) và khoá commit (hook pre-commit), kể cả gõ tay;
  - nút Đồng bộ = "lấy code máy chính": file sửa trên máy phụ được sao lưu vào _sync_backup\\<thời gian>\\
    rồi bỏ, code về đúng bản GitHub. Không bao giờ có xung đột vì chỉ một máy viết.

RULE THƯ VIỆN (THU-VIEN.md): máy phụ không có thư viện / Python nằm cùng chỗ máy chính, nên trước khi commit trên
máy chính, check_code() soát các dòng .py mới thêm: đường dẫn cứng (X:\\Python, X:\\Tool, X:\\Users) và import thư
viện ngoài chưa ghi trong requirements.txt của tool. Chạy ở nút Đồng bộ, ở hook pre-commit (máy chính) và bằng tay:
`python _sync.py check [--staged] [file ...]`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BRANCH = "main"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ROLE_FILE = os.path.join(BASE_DIR, "_sync_main.json")
NO_PUSH_URL = "KHONG-DUOC-DAY--chi-may-chinh-moi-day-code-len-GitHub"
_HOOK_TAG = "# _sync.py: may phu khong duoc commit"
_HOOK_TAG_MAIN = "# _sync.py: may chinh kiem tra rule THU-VIEN.md truoc khi commit (v1)"
RULES_DOC = "THU-VIEN.md"


def _git(*args, timeout=120):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C.UTF-8")
    try:
        p = subprocess.run(["git", *args], cwd=BASE_DIR, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, creationflags=_NO_WINDOW, env=env)
    except FileNotFoundError:
        return 127, "chưa cài Git (chạy _setup\\cai-git.bat)"
    except subprocess.TimeoutExpired:
        return 124, f"git {args[0]} quá {timeout} giây (mạng chậm hoặc đang chờ đăng nhập GitHub)"
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


def machine() -> str:
    return os.environ.get("COMPUTERNAME") or socket.gethostname()


def is_repo() -> bool:
    return os.path.isdir(os.path.join(BASE_DIR, ".git"))


# ---------------------------------------------------------------- máy chính / máy phụ
def main_machine() -> str:
    try:
        with open(ROLE_FILE, encoding="utf-8") as f:
            return str(json.load(f).get("main_machine") or "").strip()
    except (OSError, ValueError):
        return ""


def is_main() -> bool:
    """No _sync_main.json (old checkout) → every machine may push, as before."""
    main = main_machine()
    return not main or main.upper() == machine().upper()


def _hook_path() -> str:
    return os.path.join(BASE_DIR, ".git", "hooks", "pre-commit")


def enforce_role() -> None:
    """Lock pushing and committing in this machine's Git when it is not the main machine (unlock on the main one).
    Local Git config only, so it also stops a manual `git push` / `git commit` typed on the secondary machine."""
    if not is_repo():
        return
    code, cur = _git("config", "--get", "remote.origin.pushurl")
    hook = _hook_path()
    content = ""
    try:
        with open(hook, encoding="utf-8") as f:
            content = f.read()
    except OSError:
        pass
    ours_secondary = _HOOK_TAG in content
    ours_main = _HOOK_TAG_MAIN in content
    foreign = bool(content) and not (ours_secondary or ours_main)   # someone else's hook: never touched
    if is_main():
        if code == 0 and cur.strip() == NO_PUSH_URL:
            _git("config", "--unset", "remote.origin.pushurl")
        # main machine: every `git commit` (Tool Manager, terminal, Claude) runs the THU-VIEN.md check first
        if not ours_main and not foreign:
            os.makedirs(os.path.dirname(hook), exist_ok=True)
            with open(hook, "w", encoding="utf-8", newline="\n") as f:
                f.write("#!/bin/sh\n" + _HOOK_TAG_MAIN + "\n"
                        'cd "$(git rev-parse --show-toplevel)" || exit 0\n'
                        "if command -v python >/dev/null 2>&1; then PY=python;\n"
                        "elif command -v py >/dev/null 2>&1; then PY='py -3';\n"
                        "else exit 0; fi\n"
                        "exec $PY _sync.py check --staged\n")
        return
    if cur.strip() != NO_PUSH_URL:
        _git("config", "remote.origin.pushurl", NO_PUSH_URL)
    if not ours_secondary and not foreign:
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w", encoding="utf-8", newline="\n") as f:
            f.write("#!/bin/sh\n" + _HOOK_TAG + "\n"
                    f"echo 'May nay la may phu: chi may chinh ({main_machine()}) duoc commit code.' >&2\n"
                    "echo 'Sua code tren may chinh roi bam Dong bo; may nay bam Dong bo de lay ban moi.' >&2\n"
                    "exit 1\n")


def remote_url() -> str:
    code, out = _git("remote", "get-url", "origin")
    return out if code == 0 else ""


def local_changes() -> list[str]:
    code, out = _git("status", "--porcelain", "-uall")
    if code != 0:
        return []
    files = []
    for ln in out.splitlines():
        if not ln.strip():
            continue
        f = ln[2:].strip().strip('"')   # not ln[3:]: _git() strips the output, so line 1 may have lost its leading space
        p = os.path.join(BASE_DIR, f)
        # a new file too big for Git is data: it never counts as a change (else startup_pull would never run)
        if ln.startswith("??") and os.path.isfile(p) and os.path.getsize(p) > MAX_FILE_MB * 1024 * 1024:
            continue
        files.append(f)
    return files


def _count(rng: str) -> int:
    code, out = _git("rev-list", "--count", rng)
    return int(out) if code == 0 and out.isdigit() else 0


def _head() -> str:
    code, out = _git("rev-parse", "HEAD")
    return out if code == 0 else ""


def status(fetch: bool = True) -> dict:
    if not is_repo():
        return {"ok": False, "error": f"{BASE_DIR} chưa là repo Git"}
    enforce_role()
    url = remote_url()
    if not url:
        return {"ok": False, "error": "chưa nối GitHub (chưa có remote origin)", "changes": local_changes()}
    fetch_err = ""
    if fetch:
        code, out = _git("fetch", "-q", "origin", timeout=90)
        if code != 0:
            fetch_err = out.splitlines()[-1] if out else f"git fetch lỗi {code}"
    has_remote_branch = _git("rev-parse", "--verify", "-q", f"origin/{BRANCH}")[0] == 0
    ahead = _count(f"origin/{BRANCH}..HEAD") if has_remote_branch else _count("HEAD")
    behind = _count(f"HEAD..origin/{BRANCH}") if has_remote_branch else 0
    _, last = _git("log", "-1", "--format=%h %cd · %an · %s", "--date=format:%d/%m %H:%M")
    _, last_remote = _git("log", "-1", "--format=%cd · %an", "--date=format:%d/%m %H:%M", f"origin/{BRANCH}") \
        if has_remote_branch else (0, "")
    return {"ok": True, "machine": machine(), "main_machine": main_machine(), "is_main": is_main(),
            "remote": url, "changes": local_changes(), "ahead": ahead,
            "behind": behind, "last": last, "last_remote": last_remote, "fetch_error": fetch_err}


def _changed_between(old: str, new: str) -> list[str]:
    if not old or not new or old == new:
        return []
    code, out = _git("diff", "--name-only", old, new)
    return [ln.strip() for ln in out.splitlines() if ln.strip()] if code == 0 else []


MAX_FILE_MB = 50   # GitHub refuses files over 100 MB; anything this big is data, not code


def _unstage_big() -> list[str]:
    """Take files over MAX_FILE_MB back out of the commit (they stay on disk, untouched)."""
    code, out = _git("diff", "--cached", "--name-only", "--diff-filter=AM")
    big = []
    for f in (out.splitlines() if code == 0 else []):
        f = f.strip().strip('"')
        p = os.path.join(BASE_DIR, f)
        if f and os.path.isfile(p) and os.path.getsize(p) > MAX_FILE_MB * 1024 * 1024:
            big.append(f)
    for f in big:
        _git("reset", "-q", "--", f)
    return big


class RuleViolation(Exception):
    """Staged code breaks THU-VIEN.md (would not run on the secondary machine)."""

    def __init__(self, problems: list[dict]):
        super().__init__(format_problems(problems, short=True))
        self.problems = problems


def _commit_local(changes: list[str]) -> tuple[bool, str, list[str]]:
    code, out = _git("add", "-A")
    if code != 0:
        return False, out, []
    big = _unstage_big()
    changes = [c for c in changes if c not in big]
    if _git("diff", "--cached", "--quiet")[0] == 0:   # nothing left to commit
        return True, "", big
    problems = check_code(staged=True)
    if problems:
        _git("reset", "-q")   # unstage everything; the working tree is left exactly as it was
        raise RuleViolation(problems)
    names = ", ".join(os.path.basename(c.rstrip("/")) for c in changes[:4]) + (f" +{len(changes) - 4} file" if len(changes) > 4 else "")
    msg = f"[{machine()}] {time.strftime('%d/%m/%Y %H:%M')}: {names}"
    code, out = _git("commit", "-q", "-m", msg)   # the pre-commit hook runs the same check again (no-op here)
    return code == 0, out, big


def _conflicts() -> list[str]:
    _, out = _git("diff", "--name-only", "--diff-filter=U")
    return [ln for ln in out.splitlines() if ln.strip()]


def sync() -> dict:
    """Main machine: commit → pull --rebase → push. Secondary machine: follow_main().
    Returns {ok, message, pulled: [files], pushed: n} or {ok: False, error}."""
    st = status(fetch=False)
    if not st.get("ok"):
        return st
    if not st["is_main"]:
        return follow_main()
    committed = 0
    skipped_big: list[str] = []
    if st["changes"]:
        try:
            ok, out, skipped_big = _commit_local(st["changes"])
        except RuleViolation as e:
            return {"ok": False, "violations": e.problems,
                    "error": f"chưa đẩy: {len(e.problems)} chỗ máy phụ sẽ không chạy được ({RULES_DOC}): {e}"
                             " · sửa rồi bấm Đồng bộ lại; chi tiết: python _sync.py check"}
        if not ok:
            return {"ok": False, "error": f"không commit được thay đổi của máy này: {out[-400:]}"}
        committed = len([c for c in st["changes"] if c not in skipped_big])
    code, out = _git("fetch", "origin", timeout=120)
    if code != 0:
        return {"ok": False, "error": "không kết nối được GitHub: " + (out.splitlines()[-1] if out else str(code)),
                "committed": committed}
    old = _head()
    pulled = []
    if _git("rev-parse", "--verify", "-q", f"origin/{BRANCH}")[0] == 0 and _count(f"HEAD..origin/{BRANCH}"):
        code, out = _git("rebase", f"origin/{BRANCH}", timeout=180)
        if code != 0:
            files = _conflicts()
            _git("rebase", "--abort")
            return {"ok": False, "conflict": files,
                    "error": "máy kia và máy này cùng sửa một chỗ, chưa gộp được: " + (", ".join(files) or out[-300:]) +
                             ". Code máy này vẫn nguyên (đã commit). Nhờ Claude gộp giúp rồi bấm Đồng bộ lại."}
        # files that came from the other machine = what changed between origin before and after, minus our own
        pulled = _changed_between(old, _head())
    ahead = _count(f"origin/{BRANCH}..HEAD") if _git("rev-parse", "--verify", "-q", f"origin/{BRANCH}")[0] == 0 \
        else _count("HEAD")
    pushed = 0
    if ahead:
        code, out = _git("push", "-u", "origin", BRANCH, timeout=300)
        if code != 0:
            return {"ok": False, "error": "đẩy lên GitHub lỗi: " + out[-400:], "pulled": pulled, "committed": committed}
        pushed = ahead
    reqs = _install_requirements(pulled)
    parts = []
    if committed:
        parts.append(f"đã commit {committed} file sửa trên máy này")
    if pulled:
        parts.append(f"đã kéo về {len(pulled)} file từ máy khác")
    if pushed:
        parts.append(f"đã đẩy {pushed} commit lên GitHub")
    if skipped_big:
        parts.append(f"bỏ qua {len(skipped_big)} file trên {MAX_FILE_MB} MB (dữ liệu, không đẩy lên): "
                     + ", ".join(os.path.basename(f) for f in skipped_big[:3]))
    return {"ok": True, "message": "; ".join(parts) or "đã đồng bộ, không có gì mới", "pulled": pulled,
            "pushed": pushed, "committed": committed, "requirements": reqs, "skipped_big": skipped_big}


def _backup(files: list[str], move_untracked: set[str]) -> str:
    """Copy this machine's version of `files` to _sync_backup\\<time>\\ (untracked ones are moved there)."""
    dest = os.path.join(BASE_DIR, "_sync_backup", time.strftime("%Y%m%d-%H%M%S") + "-may-phu")
    for f in files:
        src = os.path.join(BASE_DIR, f)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(dest, f)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if f in move_untracked:
            shutil.move(src, dst)
        else:
            shutil.copy2(src, dst)
    return dest if os.path.isdir(dest) else ""


def follow_main() -> dict:
    """Secondary machine: make the code exactly the main machine's version on GitHub.
    Whatever was edited or committed here is backed up first, then dropped."""
    code, out = _git("fetch", "origin", timeout=120)
    if code != 0:
        return {"ok": False, "error": "không kết nối được GitHub: " + (out.splitlines()[-1] if out else str(code))}
    if _git("rev-parse", "--verify", "-q", f"origin/{BRANCH}")[0] != 0:
        return {"ok": False, "error": "GitHub chưa có nhánh main (máy chính chưa đẩy code lần nào)"}
    _git("rebase", "--abort")   # a rebase left half-done by the old sync would block the reset
    _, untracked_out = _git("ls-files", "--others", "--exclude-standard")
    untracked = {ln.strip() for ln in untracked_out.splitlines() if ln.strip()}
    changes = local_changes()
    _, committed_out = _git("diff", "--name-only", f"origin/{BRANCH}...HEAD")   # files of local commits not on GitHub
    files = sorted(set(changes) | {ln.strip() for ln in committed_out.splitlines() if ln.strip()})
    backup = _backup(files, {f for f in files if f in untracked}) if files else ""
    old = _head()
    code, out = _git("reset", "--hard", "-q", f"origin/{BRANCH}")
    if code != 0:
        return {"ok": False, "error": "không lấy được code máy chính: " + out[-400:], "backup": backup}
    pulled = _changed_between(old, _head())
    parts = []
    if pulled:
        parts.append(f"đã lấy {len(pulled)} file mới từ máy chính ({main_machine()})")
    if files:
        parts.append(f"bỏ {len(files)} file sửa trên máy phụ (đã sao lưu vào {os.path.relpath(backup, BASE_DIR)})"
                     if backup else f"bỏ {len(files)} thay đổi trên máy phụ")
    return {"ok": True, "message": "; ".join(parts) or "code đã khớp máy chính", "pulled": pulled, "pushed": 0,
            "committed": 0, "discarded": files, "backup": backup, "requirements": _install_requirements(pulled)}


def startup_pull() -> dict:
    """At Tool Manager start: fast-forward to the newest code when this machine has nothing pending."""
    st = status(fetch=True)
    if not st.get("ok") or st.get("fetch_error") or st["changes"] or st["ahead"] or not st["behind"]:
        return {"ok": True, "pulled": [], "status": st}
    old = _head()
    code, out = _git("merge", "--ff-only", "-q", f"origin/{BRANCH}")
    if code != 0:
        return {"ok": False, "error": out[-300:], "status": st}
    pulled = _changed_between(old, _head())
    return {"ok": True, "pulled": pulled, "requirements": _install_requirements(pulled), "status": status(fetch=False)}


# ---------------------------------------------------------------- rule THU-VIEN.md: code must run on the other machine
OK_MARK = "may-phu-ok"   # `# may-phu-ok` at the end of a line: a deliberate fallback value, skip it
_HARD_PATH = re.compile(r"""["'][A-Za-z]:[\\/]+(Python|Tool|Users)""")   # C:\Python314, E:\Tool, C:\Users\<ten>
_IMPORT = re.compile(r"^\s*(?:import\s+(.+)|from\s+([A-Za-z_]\w*)[\w.]*\s+import\b)")
_PY_FILE = re.compile(r"\.pyw?$", re.I)
_SKIP_DIRS = ("_claude_tmp/", "_sync_backup/", "claude-cli/")
# import name -> pip name, when they differ
_PIP_NAME = {"cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml", "webview": "pywebview", "sklearn": "scikit-learn",
             "bs4": "beautifulsoup4", "dotenv": "python-dotenv", "socketio": "python-socketio", "engineio": "python-engineio",
             "dateutil": "python-dateutil", "win32api": "pywin32", "win32con": "pywin32", "win32gui": "pywin32",
             "win32com": "pywin32", "pythoncom": "pywin32", "pywintypes": "pywin32", "serial": "pyserial",
             "Crypto": "pycryptodome", "jwt": "pyjwt", "OpenSSL": "pyopenssl", "docx": "python-docx", "pptx": "python-pptx",
             "fitz": "pymupdf", "nacl": "pynacl", "attr": "attrs", "websocket": "websocket-client", "google": "google",
             "pkg_resources": "setuptools", "_cffi_backend": "cffi"}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _tool_of(file_rel: str) -> str:
    """First path component ("DataBase", "Creater Vid"); "" for files at the repo root (Tool Manager)."""
    return file_rel.split("/", 1)[0] if "/" in file_rel else ""


def _requirements(tool: str) -> set[str] | None:
    path = os.path.join(BASE_DIR, tool, "requirements.txt")
    if not os.path.isfile(path):
        return None
    names = set()
    with open(path, encoding="utf-8", errors="replace") as f:
        for ln in f:
            m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", ln.split("#", 1)[0])
            if m:
                names.add(_norm(m.group(1)))
    return names


def _in_requirements(name: str, reqs: set[str]) -> bool:
    if _norm(name) in reqs or _norm(_PIP_NAME.get(name, name)) in reqs:
        return True
    return name == "cv2" and any(r.startswith("opencv") for r in reqs)


def _is_local_module(name: str, file_rel: str) -> bool:
    """A module of the repo itself: next to the file, in its tool, at the root, or in another tool (sys.path tricks)."""
    dirs = [os.path.join(BASE_DIR, os.path.dirname(file_rel)), os.path.join(BASE_DIR, _tool_of(file_rel)), BASE_DIR]
    try:
        dirs += [os.path.join(BASE_DIR, d) for d in os.listdir(BASE_DIR)
                 if not d.startswith(".") and os.path.isdir(os.path.join(BASE_DIR, d))]
    except OSError:
        pass
    return any(os.path.isfile(os.path.join(d, name + ".py")) or os.path.isdir(os.path.join(d, name)) for d in dirs)


def _used_in_head(name: str, tool: str) -> bool:
    """The committed code of this tool already imports `name` (so it is not a new library)."""
    pat = f"^[[:space:]]*(import|from)[[:space:]]+{re.escape(name)}([[:space:].,]|$)"
    specs = [f"{tool}/*.py", f"{tool}/*.pyw"] if tool else [":(glob)*.py", ":(glob)*.pyw"]
    return _git("grep", "-q", "-E", pat, "HEAD", "--", *specs)[0] == 0


def _is_tracked(file_rel: str) -> bool:
    return _git("cat-file", "-e", f"HEAD:{file_rel}")[0] == 0


def _file_lines(file_rel: str, staged: bool) -> list[str]:
    if staged:
        code, out = _git("show", f":{file_rel}")
        return out.splitlines() if code == 0 else []
    try:
        with open(os.path.join(BASE_DIR, file_rel), encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return []


def _added_lines(file_rel: str, staged: bool) -> list[tuple[int, str]]:
    """(line number, text) of the lines this commit adds. A file new to Git: all of its lines."""
    if not staged and not _is_tracked(file_rel):
        return list(enumerate(_file_lines(file_rel, False), 1))
    args = ["diff", "--cached", "-U0", "--no-color", "--", file_rel] if staged else \
           ["diff", "-U0", "--no-color", "HEAD", "--", file_rel]
    code, out = _git(*args)
    if code != 0:
        return []
    added, lineno = [], 0
    for ln in out.splitlines():
        if ln.startswith("@@"):
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", ln)
            lineno = int(m.group(1)) if m else 0
        elif ln.startswith("+") and not ln.startswith("+++"):
            added.append((lineno, ln[1:]))
            lineno += 1
        elif ln.startswith(" "):
            lineno += 1
    return added


def _is_optional_import(lines: list[str], idx: int) -> bool:
    """An indented import whose enclosing block is `try:` (optional library, guarded by except ImportError)."""
    if idx < 0 or idx >= len(lines):
        return False
    indent = len(lines[idx]) - len(lines[idx].lstrip())
    if indent == 0:
        return False
    for j in range(idx - 1, -1, -1):
        s = lines[j].strip()
        if not s or s.startswith("#"):
            continue
        if len(lines[j]) - len(lines[j].lstrip()) < indent:
            return s.startswith("try")
    return False


def _files_to_check(staged: bool, files: list[str] | None) -> list[str]:
    if files:
        rel = [os.path.relpath(os.path.abspath(f), BASE_DIR).replace("\\", "/") for f in files]
    elif staged:
        code, out = _git("diff", "--cached", "--name-only", "--diff-filter=AMR")
        rel = [ln.strip().strip('"') for ln in out.splitlines() if ln.strip()] if code == 0 else []
    else:
        rel = local_changes()
    return [f for f in rel if _PY_FILE.search(f) and not f.startswith(_SKIP_DIRS)]


def check_code(staged: bool = False, files: list[str] | None = None) -> list[dict]:
    """Problems in the lines being added to .py files, per THU-VIEN.md; [] when the code is fine for the other machine.
    Each problem: {file, line, short, msg}. `staged`: the index (what `git commit` would take); else the working tree."""
    stdlib = getattr(sys, "stdlib_module_names", None)
    problems: list[dict] = []
    for file_rel in _files_to_check(staged, files):
        added = _added_lines(file_rel, staged)
        if not added:
            continue
        lines = _file_lines(file_rel, staged)
        tool = _tool_of(file_rel)
        reqs = _requirements(tool) if tool else None
        seen_imports: set[str] = set()
        for lineno, text in added:
            if OK_MARK in text:
                continue
            m = _HARD_PATH.search(text)
            if m:
                problems.append({"file": file_rel, "line": lineno, "short": f"đường dẫn cứng {m.group(0)[1:]}…",
                                 "msg": f"đường dẫn cứng {text.strip()[:80]} — dùng BASE_DIR / .venv của tool / biến môi trường "
                                        f"({RULES_DOC} rule 1-2); nếu là giá trị dự phòng có kiểm tra thì thêm  # {OK_MARK}"})
            for name in (_import_names(text) if stdlib is not None else []):
                if name in seen_imports or name in stdlib or name == "__future__" or _is_local_module(name, file_rel):
                    continue
                seen_imports.add(name)
                if reqs is not None and _in_requirements(name, reqs):
                    continue
                if _is_optional_import(lines, lineno - 1) or _used_in_head(name, tool):
                    continue
                problems.append(_import_problem(file_rel, lineno, name, tool, reqs))
    return problems


def _import_names(text: str) -> list[str]:
    """Top-level module names a line imports: `import a.b, c as d` -> [a, c]; `from x.y import z` -> [x]."""
    m = _IMPORT.match(text)
    if not m:
        return []
    if m.group(2):
        return [m.group(2)]
    names = []
    for part in m.group(1).split("#", 1)[0].split(","):
        w = part.strip().split()
        if w and re.match(r"[A-Za-z_]\w*$", w[0].split(".", 1)[0]):
            names.append(w[0].split(".", 1)[0])
    return names


def _import_problem(file_rel: str, lineno: int, name: str, tool: str, reqs: set[str] | None) -> dict:
    where = tool or "gốc repo (Tool Manager)"
    if reqs is None:
        why = (f"{where} chưa có requirements.txt nên máy phụ không tự cài được: tạo {tool}/requirements.txt "
               f"(ghi đủ thư viện tool đang dùng) rồi thêm {_PIP_NAME.get(name, name)}" if tool else
               "Tool Manager chạy bằng Python mở nó, không có requirements.txt: chỉ dùng thư viện chuẩn")
    else:
        why = f"chưa có trong {tool}/requirements.txt: thêm {_PIP_NAME.get(name, name)} vào đó trong cùng commit"
    return {"file": file_rel, "line": lineno, "short": f"import {name} mới",
            "msg": f"import {name}: thư viện mới của {where}, {why} ({RULES_DOC} rule 3); "
                   f"thư viện tùy chọn thì import trong try/except ImportError"}


def format_problems(problems: list[dict], short: bool = False, limit: int = 3) -> str:
    if short:
        s = "; ".join(f"{p['file']}:{p['line']} {p['short']}" for p in problems[:limit])
        return s + (f" … +{len(problems) - limit}" if len(problems) > limit else "")
    return "\n".join(f"{p['file']}:{p['line']}: {p['msg']}" for p in problems)


def _cli(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if not argv or argv[0] != "check":
        print("Dùng: python _sync.py check [--staged] [file.py ...]\n"
              "  soát các dòng .py mới thêm theo THU-VIEN.md (đường dẫn cứng, thư viện chưa ghi requirements.txt)\n"
              "  --staged: soát phần đã `git add` (hook pre-commit dùng); mặc định: file đang sửa trong cây làm việc")
        return 2
    staged = "--staged" in argv
    files = [a for a in argv[1:] if not a.startswith("--")]
    problems = check_code(staged=staged, files=files or None)
    if not problems:
        print(f"OK: không thấy gì vi phạm {RULES_DOC}")
        return 0
    print(f"{len(problems)} chỗ máy phụ sẽ không chạy được (xem {RULES_DOC}):")
    print(format_problems(problems))
    print(f"Sửa rồi chạy lại. Giá trị dự phòng cố ý: thêm  # {OK_MARK}  cuối dòng. Cố commit: git commit --no-verify.")
    return 1


# ---------------------------------------------------------------- after a pull
def tool_dirs_changed(files: list[str]) -> set[str]:
    return {f.split("/", 1)[0] for f in files if "/" in f}


def _python_for(tool_dir: str) -> str:
    venv = os.path.join(tool_dir, ".venv", "Scripts", "python.exe")
    if os.path.exists(venv):
        return venv
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        exe = exe[:-len("pythonw.exe")] + "python.exe"
    return exe


def _install_requirements(files: list[str]) -> list[dict]:
    """A requirements.txt that came from the other machine is installed into that tool's interpreter."""
    out = []
    for f in files:
        if os.path.basename(f).lower() != "requirements.txt":
            continue
        tool_dir = os.path.join(BASE_DIR, os.path.dirname(f))
        if not os.path.exists(os.path.join(BASE_DIR, f)):
            continue
        py = _python_for(tool_dir)
        try:
            p = subprocess.run([py, "-m", "pip", "install", "-q", "-r", os.path.join(BASE_DIR, f)], cwd=tool_dir,
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800,
                               creationflags=_NO_WINDOW)
            out.append({"file": f, "ok": p.returncode == 0, "log": ((p.stdout or "") + (p.stderr or ""))[-500:]})
        except Exception as e:  # noqa: BLE001
            out.append({"file": f, "ok": False, "log": str(e)})
    return out


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
