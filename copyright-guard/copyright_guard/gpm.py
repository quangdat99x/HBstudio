"""Client cho API cục bộ của GPM Login Global (mặc định http://127.0.0.1:9495)."""
import subprocess

import requests


IN_USE_MESSAGE = ("Profile đang được mở thủ công trong GPM nên tool không điều khiển được. "
                  "Hãy đóng profile rồi bấm theo dõi lại.")


class GpmError(Exception):
    pass


class GpmClient:
    def __init__(self, base_url):
        self.base = base_url.rstrip("/")

    def _get(self, path, timeout=20, **params):
        try:
            r = requests.get(f"{self.base}{path}", params=params or None, timeout=timeout)
            data = r.json()
        except requests.RequestException as e:
            raise GpmError(f"Không kết nối được GPM Login ({self.base}). Hãy mở GPM Login trước.") from e
        except ValueError as e:
            raise GpmError("GPM Login trả về dữ liệu không hợp lệ.") from e
        if not data.get("success"):
            raise GpmError(data.get("message") or "GPM Login báo lỗi.")
        return data.get("data")

    def _paged(self, path):
        items, page = [], 1
        while True:
            data = self._get(path, page=page, page_size=100)
            items.extend(data.get("data") or [])
            if page >= int(data.get("last_page") or 1):
                return items
            page += 1

    def groups(self):
        return [{"id": g["id"], "name": g["name"]} for g in self._paged("/api/v1/groups")]

    def profiles(self):
        out = []
        for p in self._paged("/api/v1/profiles"):
            note = (p.get("note") or "").replace("<br>", " · ").strip(" ·")
            out.append({
                "id": p["id"],
                "name": (p.get("name") or "").strip(),
                "group_id": p.get("group_id"),
                "note": note,
                "storage_path": p.get("storage_path") or "",
                "has_proxy": bool(p.get("raw_proxy")),
            })
        return out

    def start(self, profile_id):
        """Mở profile, trả về cổng remote debugging để Playwright kết nối."""
        try:
            data = self._get(f"/api/v1/profiles/start/{profile_id}", timeout=180)
        except GpmError as e:
            if "ProfileInUse" in str(e):
                raise GpmError(IN_USE_MESSAGE) from None
            raise
        port = (data or {}).get("remote_debugging_port")
        if not port:
            raise GpmError("GPM mở profile nhưng không trả về cổng điều khiển.")
        return int(port)

    def stop(self, profile_id):
        return self._get(f"/api/v1/profiles/stop/{profile_id}", timeout=60)


def debug_port_alive(port):
    try:
        return requests.get(f"http://127.0.0.1:{port}/json/version", timeout=5).ok
    except requests.RequestException:
        return False


def is_profile_running(storage_path):
    """True nếu đang có trình duyệt GPM chạy với thư mục dữ liệu của profile này.

    Trả về None khi không xác định được (khi đó tool sẽ không tự đóng profile).
    """
    if not storage_path:
        return None
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
             "Where-Object { $_.CommandLine -notmatch '--type=' } | "
             "ForEach-Object { $_.CommandLine }"],
            capture_output=True, text=True, timeout=25, creationflags=0x08000000,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    needle = "\\" + storage_path.lower().strip("\\/")
    for line in out.splitlines():
        low = line.lower()
        if "--user-data-dir=" in low and (needle + '"' in low or needle + " " in low):
            return True
    return False
