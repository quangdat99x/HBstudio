"""Studio's own ElevenLabs account (narration of Video tổng hợp, the bridging line of Phim tài liệu bổ sung, the hook
sound effect). Studio still speaks through Creater Vid's gen.py, but when the Settings page has a Studio key it is
handed to that one gen.py process (CREATER_OVERRIDE_ELEVENLABS_API_KEY / _BASE_URL): the call spends Studio's credit
and Creater's keys stay untouched. No Studio key = Creater's key, as before.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

from . import db

KEY, BASE = "studio_elevenlabs_api_key", "studio_elevenlabs_base_url"
DEFAULT_BASE = "https://api.elevenlabs.io"
_OVR = "CREATER_OVERRIDE_"


def api_key() -> str:
    return (db.get_setting(KEY) or "").strip()


def configured() -> bool:
    return bool(api_key())


def base_url(override: str | None = None) -> str:
    base = (override if override is not None else (db.get_setting(BASE) or "")).strip().rstrip("/") or DEFAULT_BASE
    return base[:-3] if base.lower().endswith("/v1") else base


def gen_env() -> dict | None:
    """Environment for a gen.py subprocess: Studio's key when there is one, else None (inherit = Creater's key)."""
    if not configured():
        return None
    env = dict(os.environ)
    env[_OVR + "ELEVENLABS_API_KEY"] = api_key()
    env[_OVR + "ELEVENLABS_BASE_URL"] = base_url()
    return env


def who() -> str:
    return "key ElevenLabs riêng của Studio" if configured() else "key ElevenLabs của Creater Vid"


def explain(msg: str) -> str:
    """Error text of a failed ElevenLabs call, with what to do when the credit ran out or the key is wrong."""
    low = msg.lower()
    if any(w in low for w in ("quota", "credit", "character limit", "insufficient", "exceeds your", "payment_required")):
        return (f"ElevenLabs hết credit ({who()}): điền key khác ở Cài đặt → ElevenLabs của Studio, rồi bấm ▶ Chạy tiếp (hoặc chạy lại). "
                f"Chi tiết: {msg}")
    if any(w in low for w in ("invalid_api_key", "unauthorized", "401", "invalid api key", "chưa có elevenlabs")):
        return f"ElevenLabs từ chối key ({who()}): sửa key ở Cài đặt → ElevenLabs của Studio, rồi bấm ▶ Chạy tiếp (hoặc chạy lại). Chi tiết: {msg}"
    return f"ElevenLabs ({who()}): {msg}"


def check(new_key: str = "", new_base: str | None = None) -> dict:
    """Plan and characters left of Studio's key (reseller addresses without /user/subscription: model list only).
    new_key / new_base = what is typed on the Settings page but not saved yet: checked, and saved when it works."""
    new_key = (new_key or "").strip()
    k = new_key or api_key()
    base = base_url(new_base)
    if not k:
        return {"ok": False, "error": "chưa có key ElevenLabs riêng của Studio (đang dùng key của Creater Vid)"}
    hdr = {"xi-api-key": k, "User-Agent": "jre-studio"}

    def get(path: str):
        req = urllib.request.Request(base + path, headers=hdr)
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    def save(res: dict) -> dict:
        if res.get("ok") and new_key:
            db.set_setting(KEY, new_key)
            if new_base is not None:
                db.set_setting(BASE, new_base.strip())
            res["saved"] = True
        return res

    try:
        s = get("/v1/user/subscription")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        if "missing_permission" in body:     # a scoped key: real, just not allowed to read the plan
            return save({"ok": True, "left": None,
                         "tier": "key hợp lệ nhưng không có quyền xem gói/credit (bật User: Read khi tạo key nếu "
                                 "muốn xem; cần quyền Text to Speech và Sound Effects để Studio dùng)"})
        try:
            get("/v1/models")
            return save({"ok": True, "tier": "không rõ (địa chỉ trung gian không báo gói)", "left": None})
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": f"HTTP {e.code}: {body}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    used, limit = s.get("character_count") or 0, s.get("character_limit") or 0
    reset = s.get("next_character_count_reset_unix")
    return save({"ok": True, "tier": s.get("tier"), "used": used, "limit": limit, "left": max(0, limit - used),
                 "reset": time.strftime("%Y-%m-%d", time.localtime(reset)) if reset else None})
