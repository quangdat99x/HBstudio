"""Local API của GPM Login Global (đã kiểm tra với v5.1.8, cổng mặc định 9495).

Endpoint đã xác nhận bằng cách gọi thật:
  GET /api/v1/profiles?page=N          -> {data: {data: [...], last_page}}
  GET /api/v1/groups
  GET /api/v1/profiles/start/{id}      -> {data: {remote_debugging_port, websocket_debugging_url}}
  GET /api/v1/profiles/stop/{id}
"""
from __future__ import annotations

import re
import time

import requests


class GpmError(RuntimeError):
    pass


class ProxyCheckFailed(GpmError):
    pass


class GpmClient:
    def __init__(self, api_url: str, timeout: float = 120):
        self.base = api_url.rstrip("/") + "/api/v1"
        self.timeout = timeout
        self.http = requests.Session()
        self.http.trust_env = False  # không đi qua proxy hệ thống khi gọi localhost

    def _get(self, path: str, **params) -> dict:
        try:
            r = self.http.get(self.base + path, params=params or None, timeout=self.timeout)
            body = r.json()
        except requests.RequestException as e:
            raise GpmError(f"Không gọi được GPM Login tại {self.base} (GPM Login đã mở chưa?): {e}") from e
        except ValueError as e:
            raise GpmError(f"GPM Login trả về dữ liệu không phải JSON ({path}), kiểm tra lại cổng API") from e
        if not body.get("success"):
            raise GpmError(f"GPM Login báo lỗi ở {path}: {body.get('message') or 'không rõ'}")
        return body

    def version(self) -> str:
        return self._get("/browsers/versions").get("sender", "")

    def list_groups(self) -> dict[str, str]:
        out, page = {}, 1
        while True:
            d = self._get("/groups", page=page)["data"]
            out.update({g["id"]: g["name"] for g in d["data"]})
            if page >= d.get("last_page", 1):
                return out
            page += 1

    def list_profiles(self) -> list[dict]:
        """Toàn bộ profile, đã bỏ thông tin proxy (không để lộ ra giao diện/log)."""
        groups = self.list_groups()
        out, page = [], 1
        while True:
            d = self._get("/profiles", page=page)["data"]
            for p in d["data"]:
                br = p.get("browser") or {}
                out.append({
                    "id": p["id"],
                    "name": (p.get("name") or "").strip(),
                    "group": groups.get(p.get("group_id"), ""),
                    "note": re.sub(r"<[^>]+>", " ", p.get("note") or "").strip(),
                    "browser": f"{br.get('name', '')} {br.get('version', '')}".strip(),
                    "has_proxy": bool(p.get("raw_proxy")),
                })
            if page >= d.get("last_page", 1):
                return out
            page += 1

    def raw_proxies(self) -> dict[str, str]:
        """{id: chuỗi proxy} của MỌI profile. Có mật khẩu: không ghi ra log hay giao diện."""
        out, page, total = {}, 1, 0
        while True:
            d = self._get("/profiles", page=page)["data"]
            total = d.get("total", 0)
            out.update({p["id"]: (p.get("raw_proxy") or "").strip() for p in d["data"]})
            if page >= d.get("last_page", 1):
                break
            page += 1
        if len(out) < total:  # thiếu profile thì không thể bảo đảm không trùng
            raise GpmError("GPM Login trả về thiếu profile, không so trùng proxy được")
        return out

    def set_proxy(self, profile_id: str, raw: str) -> None:
        """Chỉ đổi proxy (trường không gửi thì GPM giữ nguyên), rồi đọc lại để xác nhận."""
        try:
            body = self.http.post(f"{self.base}/profiles/update/{profile_id}", json={"raw_proxy": raw}, timeout=30).json()
        except (requests.RequestException, ValueError) as e:
            raise GpmError(f"Không cập nhật được proxy: {type(e).__name__}") from None
        if not body.get("success") or self.raw_proxies().get(profile_id) != raw:
            raise GpmError("GPM Login không lưu proxy mới")

    def start(self, profile_id: str, args: str = "") -> dict:
        """Mở profile. Trả về cổng debug, ws url và cờ already_running.

        API không cho biết profile có đang mở sẵn hay không, nên ước lượng theo thời gian phản hồi:
        profile đang mở thì API trả kết quả lưu sẵn gần như tức thì, còn mở mới mất vài giây.
        """
        for attempt in range(3):  # proxy chập chờn: thử lại vài lần. KHÔNG bỏ qua bước kiểm tra proxy của GPM
            t0 = time.monotonic()
            try:
                d = self._get(f"/profiles/start/{profile_id}", **({"addition_args": args} if args else {}))["data"]
                break
            except GpmError as e:
                if "ProxyCheckFailed" not in str(e):
                    raise
                if attempt == 2:
                    raise ProxyCheckFailed("Proxy của profile không kết nối được (đã thử 3 lần). "
                                   "Kiểm tra hoặc đổi proxy trong GPM Login") from None
                time.sleep(4)
        took = time.monotonic() - t0
        port = d.get("remote_debugging_port")
        if not port:
            raise GpmError("Profile không có cổng remote debugging (nhân Firefox không hỗ trợ CDP)")
        return {
            "port": port,
            "address": f"127.0.0.1:{port}",
            "ws_url": d.get("websocket_debugging_url") or f"http://127.0.0.1:{port}",
            "already_running": took < 0.7,
        }

    def stop(self, profile_id: str) -> None:
        self._get(f"/profiles/stop/{profile_id}")
