"""Giao diện web chạy trên máy (mặc định http://127.0.0.1:8765)."""
from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

from tasks import load_tasks

from . import config, webshare
from .ai import AiError, Summarizer, find_claude_cli
from .gpm_api import GpmClient, GpmError
from .logger import for_profile, get_logger, memory
from .runner import RunManager, read_jobs, write_jobs
from .telegram import TelegramBot

STATIC = Path(__file__).parent / "static"
app = Flask(__name__, static_folder=None)
manager = RunManager()
bot = TelegramBot(manager)


def _fail(msg: str, code: int = 400):
    return jsonify({"ok": False, "error": msg}), code


@app.after_request
def _no_cache(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/api/boot")
def boot():
    """Dữ liệu ban đầu: tác vụ, cấu hình (đã che key), lựa chọn đã lưu trong jobs.csv."""
    tasks = [{
        "name": t.name, "label": t.label, "description": t.description, "side_effect": t.side_effect,
        "default_dry_run": t.default_dry_run, "params": [asdict(p) for p in t.params],
    } for t in load_tasks().values()]
    return jsonify({"ok": True, "tasks": tasks, "settings": _public_settings(), "saved_jobs": read_jobs()})


@app.get("/api/profiles")
def profiles():
    cfg = config.load()
    try:
        gpm = GpmClient(cfg["gpm"]["api_url"], timeout=10)
        return jsonify({"ok": True, "version": gpm.version(), "profiles": gpm.list_profiles()})
    except GpmError as e:
        return _fail(str(e), 502)


@app.get("/api/state")
def state():
    since = request.args.get("since", 0, type=int)
    assign = {"running": _assign["running"], "items": [dict(it) for it in _assign["items"]]}
    return jsonify({"ok": True, "run": manager.snapshot(), "assign": assign, "logs": memory.since(since)})


@app.post("/api/run")
def run():
    d = request.get_json(force=True)
    jobs = [{"profile_id": p["id"], "profile_name": p["name"], "task": d["task"], "params": d.get("params", {})}
            for p in d.get("profiles", [])]
    if _assign["running"]:
        return _fail("Đang gắn proxy, đợi xong rồi chạy")
    try:
        manager.start(jobs, bool(d.get("dry_run")), d.get("concurrency"))
    except (RuntimeError, ValueError) as e:
        return _fail(str(e))
    return jsonify({"ok": True})


@app.post("/api/stop")
def stop():
    manager.stop()
    return jsonify({"ok": True})


# ------------------------------------------------------------------ gắn proxy
class _Stopped(Exception):
    pass


_assign: dict = {"running": False, "items": []}
_assign_lock = threading.Lock()
_assign_stop = threading.Event()


def _assign_check() -> None:
    if _assign_stop.is_set():
        raise _Stopped


def _assign_work(cfg: dict, profiles: list[dict], replace: bool) -> None:
    log, items = get_logger(), _assign["items"]
    log.info(f"=== Gắn proxy Webshare cho {len(profiles)} profile" + (", thay cả proxy đang có" if replace else "") + " ===")
    try:
        webshare.assign_proxies(GpmClient(cfg["gpm"]["api_url"]), cfg, profiles, replace, for_profile, _assign_check,
                                lambda i, status, detail: items[i].update(status=status, detail=detail))
    except _Stopped:
        log.warning("Đã dừng gắn proxy theo yêu cầu")
    except Exception as e:  # ví dụ API key sai: báo một lần rồi thôi
        log.error(f"Gắn proxy dừng vì lỗi: {str(e)[:300] or type(e).__name__}")
    finally:
        for it in items:
            if it["status"] in ("queued", "running"):
                it.update(status="cancelled", detail="Chưa gắn")
        c = {s: sum(1 for it in items if it["status"] == s) for s in ("done", "error", "skipped", "cancelled")}
        log.info(f"=== Gắn proxy xong: {c['done']} đã gắn, {c['error']} lỗi, {c['skipped']} giữ nguyên, {c['cancelled']} chưa gắn ===")
        _assign["running"] = False


@app.post("/api/assign-proxy")
def assign_proxy():
    d = request.get_json(force=True)
    profiles = [{"id": p["id"], "name": p.get("name") or p["id"][:8]} for p in d.get("profiles", [])]
    if not profiles:
        return _fail("Chưa chọn profile nào")
    cfg = config.load()
    try:
        webshare.Webshare(cfg["webshare"])  # thiếu API key thì báo ngay
    except webshare.ProxyError as e:
        return _fail(str(e))
    with _assign_lock:
        if _assign["running"]:
            return _fail("Đang gắn proxy rồi")
        if manager.busy:
            return _fail("Đang có lượt chạy, đợi xong rồi gắn proxy")
        _assign_stop.clear()
        _assign.update(running=True, items=[{"name": p["name"], "status": "queued", "detail": ""} for p in profiles])
        threading.Thread(target=_assign_work, args=(cfg, profiles, bool(d.get("replace"))), daemon=True).start()
    return jsonify({"ok": True})


@app.post("/api/assign-proxy/stop")
def assign_proxy_stop():
    _assign_stop.set()
    return jsonify({"ok": True})


@app.post("/api/jobs")
def save_jobs():
    d = request.get_json(force=True)
    write_jobs([{"profile": p["name"], "task": d["task"], "enabled": True, "params": d.get("params", {})}
                for p in d.get("profiles", [])])
    return jsonify({"ok": True, "path": str(config.JOBS_PATH)})


# ------------------------------------------------------------------ cấu hình
def _public_settings() -> dict:
    cfg = config.load()
    for prov in ("anthropic", "openai"):
        key = cfg["ai"][prov].pop("api_key", "")
        cfg["ai"][prov]["has_key"] = bool(key or os.environ.get(f"{prov.upper()}_API_KEY"))
    cfg["ai"]["claude_cli"]["found"] = bool(find_claude_cli(cfg["ai"]["claude_cli"].get("path", "")))
    cfg["webshare"]["has_key"] = bool(cfg["webshare"].pop("api_key", ""))
    cfg["telegram"]["has_token"] = bool(cfg["telegram"].pop("bot_token", ""))
    return cfg


@app.get("/api/settings")
def get_settings():
    return jsonify({"ok": True, "settings": _public_settings()})


@app.post("/api/settings")
def set_settings():
    patch = request.get_json(force=True)
    for prov in ("anthropic", "openai"):  # ô key để trống = giữ key cũ
        p = patch.get("ai", {}).get(prov, {})
        p.pop("has_key", None)
        if not (p.get("api_key") or "").strip():
            p.pop("api_key", None)
    patch.get("ai", {}).get("claude_cli", {}).pop("found", None)
    ws = patch.get("webshare", {})
    ws.pop("has_key", None)
    if not (ws.get("api_key") or "").strip():  # ô key để trống = giữ key cũ
        ws.pop("api_key", None)
    tg = patch.get("telegram", {})
    tg.pop("has_token", None)
    if not (tg.get("bot_token") or "").strip():  # ô token để trống = giữ token cũ
        tg.pop("bot_token", None)
    bot.configure(config.update(patch))
    return jsonify({"ok": True, "settings": _public_settings()})


@app.post("/api/test-webshare")
def test_webshare():
    try:
        return jsonify({"ok": True, "message": webshare.test(config.load())})
    except webshare.ProxyError as e:
        return _fail(str(e))


@app.post("/api/test-telegram")
def test_telegram():
    try:
        return jsonify({"ok": True, "bot": bot.test()})
    except Exception as e:
        return _fail(str(e)[:300])


@app.post("/api/test-ai")
def test_ai():
    ai = Summarizer(config.load())
    if not ai.enabled:
        return _fail(ai.reason)
    try:
        ai.ping()
    except AiError as e:
        return _fail(str(e))
    return jsonify({"ok": True, "model": ai.model})


# ------------------------------------------------------------------ kết quả
@app.get("/api/results")
def results():
    out = []
    for f in sorted(config.OUTPUT_DIR.glob("*/*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:200]:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({
            "date": f.parent.name, "file": f.name, "task": d.get("task", ""), "profile": d.get("profile", ""),
            "keyword": d.get("keyword", ""), "finished_at": d.get("finished_at", ""), "dry_run": d.get("dry_run"),
            "rows": len(d.get("rows", [])), "sheet_url": (d.get("sheet") or {}).get("url", ""),
        })
    return jsonify({"ok": True, "results": out})


def _safe(date: str, name: str) -> Path | None:
    p = (config.OUTPUT_DIR / date / name).resolve()
    return p if config.OUTPUT_DIR.resolve() in p.parents and p.exists() else None


@app.get("/api/results/<date>/<name>")
def result_detail(date: str, name: str):
    p = _safe(date, name)
    if not p or p.suffix != ".json":
        return _fail("Không tìm thấy", 404)
    return jsonify({"ok": True, "data": json.loads(p.read_text(encoding="utf-8"))})


@app.post("/api/open-folder")
def open_folder():
    date = (request.get_json(force=True) or {}).get("date", "")
    target = _safe(date, "") if date else None
    target = target or config.OUTPUT_DIR
    target.mkdir(parents=True, exist_ok=True)
    os.startfile(target)  # mở bằng Explorer trên chính máy đang chạy tool
    return jsonify({"ok": True})


def make_server(port: int | None = None):
    """Tạo máy chủ giao diện (chưa chạy) và bật Telegram nếu đã cấu hình.

    Ném OSError nếu cổng đã có chương trình khác (thường là một GPM Bot đang mở sẵn).
    """
    import socket
    from werkzeug.serving import make_server as _make
    cfg = config.load()
    host, port = cfg["ui"]["host"], int(port or cfg["ui"]["port"])
    try:  # Windows cho phép hai tiến trình cùng nghe một cổng, nên phải tự kiểm tra
        socket.create_connection((host, port), timeout=0.5).close()
        raise OSError(f"Cổng {port} đang được dùng")
    except (ConnectionRefusedError, TimeoutError):
        pass
    bot.configure(cfg)
    get_logger().info(f"Giao diện: http://{host}:{port}")
    return _make(host, port, app, threaded=True), f"http://{host}:{port}"
