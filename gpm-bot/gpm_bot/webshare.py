"""Tự thay proxy chết bằng proxy Webshare.

Nguyên tắc:
  1. Chỉ thay khi proxy hiện tại CHẮC CHẮN chết: GPM không mở được và thử trực tiếp 3 lần đều hỏng.
  2. Ứng viên phải sống (3/3 lần gọi HTTPS) và IP thoát không đổi giữa các lần.
  3. Không trùng profile khác: không trùng tài khoản proxy/phiên sticky, và không trùng IP thoát.
  4. Ghi lịch sử (proxy cũ + mới) TRƯỚC khi sửa, rồi đọc lại từ GPM để xác nhận.
Nút "Gắn proxy" (assign_proxies) dùng chung quy tắc 2-4 cho các profile người dùng chọn.
Không ghi mật khẩu hay API key ra log.
"""
from __future__ import annotations

import csv
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import quote

import requests

from . import config
from .gpm_api import GpmError

BACKBONE = "p.webshare.io"
SESSION = re.compile(r"^(.*)-([a-z]{2})-(\d+)$", re.I)
IP_URL = "https://ipv4.webshare.io/"
CHECK_URL = "https://www.google.com/generate_204"
PAGE_SIZE = 100
MAX_PAGES = 5        # số trang lấy ngẫu nhiên từ danh sách
MAX_CANDIDATES = 40  # số ứng viên thử tối đa cho một profile
IP_TTL = 600

_lock = threading.Lock()            # mỗi lúc chỉ một profile chọn proxy, tránh hai profile lấy cùng một cái
_ips: dict[str, tuple[float, str]] = {}


class ProxyError(RuntimeError):
    pass


class ProxyDead(RuntimeError):
    """Tác vụ không tải được trang ĐẦU TIÊN qua proxy (chưa gửi/ghi gì, chạy lại an toàn)."""


class ProxySlow(ProxyDead):
    """Proxy vẫn sống nhưng quá chậm, tác vụ hết giờ chờ khi CHƯA gửi/ghi gì (chạy lại an toàn)."""


# ------------------------------------------------------------------ chuỗi proxy
def parse(raw: str) -> dict | None:
    raw = (raw or "").strip()
    scheme, sep, rest = raw.partition("://")
    if not sep:
        scheme, rest = "http", raw
    parts = rest.split(":", 3)
    if len(parts) < 2 or not parts[0] or not parts[1].isdigit():
        return None
    return {"scheme": scheme.lower(), "host": parts[0], "port": parts[1],
            "user": parts[2] if len(parts) > 2 else "", "pw": parts[3] if len(parts) > 3 else ""}


def key_of(raw: str) -> str:
    """Khóa so trùng. Proxy sticky của Webshare (user-VN-123) là cùng một proxy dù đi qua host nào."""
    p = parse(raw)
    if not p:
        return ""
    if SESSION.match(p["user"]):
        return "session:" + p["user"].lower()
    return f"{p['host']}:{p['port']}:{p['user']}".lower()


def label(raw: str) -> str:
    """Tên rút gọn để ghi log, không có mật khẩu."""
    p = parse(raw)
    if not p:
        return "(không có)"
    m = SESSION.match(p["user"])
    return f"{p['host']}:{p['port']}" + (f" phiên {m.group(2).upper()}-{m.group(3)}" if m else "")


def country_of(raw: str) -> str:
    p = parse(raw)
    m = SESSION.match(p["user"]) if p else None
    return m.group(2).upper() if m else ""


# ------------------------------------------------------------------ kiểm tra sống
def _get(raw: str, url: str) -> requests.Response:
    p = parse(raw)
    if not p or p["scheme"] not in ("http", "https"):
        raise ValueError("loại proxy không kiểm tra được")
    auth = f"{quote(p['user'], safe='')}:{quote(p['pw'], safe='')}@" if p["user"] else ""
    url_p = f"http://{auth}{p['host']}:{p['port']}"
    with requests.Session() as s:
        s.trust_env = False
        return s.get(url, proxies={"http": url_p, "https": url_p}, timeout=15)


def exit_ip(raw: str) -> str:
    try:
        r = _get(raw, IP_URL)
        ip = r.text.strip()
        return ip if r.status_code == 200 and re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip) else ""
    except Exception:
        return ""


def is_dead(raw: str) -> bool:
    """True chỉ khi thử trực tiếp 3 lần đều hỏng. Loại proxy không kiểm tra được thì coi như không chắc -> False."""
    p = parse(raw)
    if not p or p["scheme"] not in ("http", "https"):
        return False
    for i in range(3):
        if i:
            time.sleep(2)
        try:
            if _get(raw, CHECK_URL).status_code < 400:
                return False
        except Exception:
            pass
    return True


def check_live(raw: str, max_ms: float = 0) -> str:
    """Trả về IP thoát nếu proxy sống ổn định (và đủ nhanh khi có max_ms), ngược lại trả về chuỗi rỗng."""
    first = exit_ip(raw)
    if not first:
        return ""
    times = []
    for _ in range(2):
        t0 = time.monotonic()
        try:
            if _get(raw, CHECK_URL).status_code >= 400:
                return ""
        except Exception:
            return ""
        times.append((time.monotonic() - t0) * 1000)
    if max_ms and min(times) > max_ms:  # lấy lần nhanh nhất: lần đầu có khi chậm vì bắt tay kết nối
        return ""
    return first if all(exit_ip(raw) == first for _ in range(2)) else ""


# ------------------------------------------------------------------ API Webshare
class Webshare:
    def __init__(self, conf: dict):
        self.key = (conf.get("api_key") or "").strip()
        self.base = (conf.get("api_base") or "https://proxy.webshare.io").rstrip("/")
        self.mode = conf.get("mode") or "backbone"
        self.plan = str(conf.get("plan_id") or "").strip()
        self.max_ms = conf.get("max_latency_ms", 2500)
        if not self.key:
            raise ProxyError("Chưa nhập API key Webshare trong Cài đặt")

    def pick_plan(self) -> None:
        """Tài khoản có thể có nhiều gói; không chỉ rõ thì Webshare dùng gói mặc định, có khi không phải residential."""
        if self.plan:
            return
        want = self.mode == "backbone"
        plans = [p for p in self._api("/api/v2/subscription/plan/", {"page_size": 100}).get("results") or []
                 if p.get("status") == "active" and (p.get("proxy_subtype") == "residential") == want]
        if not plans:
            raise ProxyError(f"Tài khoản Webshare không có gói {'residential' if want else 'datacenter/ISP'} nào đang hoạt động")
        self.plan = str(max(plans, key=lambda p: p["id"])["id"])  # nhiều gói cùng loại: lấy gói mới nhất

    def page(self, n: int, country: str) -> dict:
        self.pick_plan()
        params = {"mode": self.mode, "page": n, "page_size": PAGE_SIZE}
        if country:
            params["country_code__in"] = country
        if self.plan:
            params["plan_id"] = self.plan
        return self._api("/api/v2/proxy/list/", params)

    def _api(self, path: str, params: dict) -> dict:
        for attempt in range(3):
            try:
                r = requests.get(self.base + path, params=params, timeout=30,
                                 headers={"Authorization": f"Token {self.key}"})
            except requests.RequestException as e:
                if attempt == 2:
                    raise ProxyError(f"Không gọi được Webshare: {type(e).__name__}") from None
                time.sleep(2)
                continue
            if r.status_code == 200:
                return r.json()
            if r.status_code in (401, 403):
                raise ProxyError("API key Webshare không hợp lệ, hoặc Plan ID không thuộc gói đang hoạt động")
            if (r.status_code == 429 or r.status_code >= 500) and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            hint = " (thử đổi Loại gói trong Cài đặt)" if r.status_code == 400 else ""
            raise ProxyError(f"Webshare trả lỗi {r.status_code}{hint}")
        raise ProxyError("Webshare không phản hồi")

    def to_raw(self, it: dict) -> str:
        user, pw = it.get("username") or "", it.get("password") or ""
        if it.get("valid") is False or not user or not pw:
            return ""
        if self.mode == "backbone":  # chỉ nhận proxy có phiên cố định; không có phiên thì IP sẽ đổi liên tục
            return f"{BACKBONE}:80:{user}:{pw}" if SESSION.match(user) else ""
        return f"{it['proxy_address']}:{it['port']}:{user}:{pw}" if it.get("proxy_address") and it.get("port") else ""

    def candidates(self, country: str):
        """Lần lượt sinh proxy theo thứ tự ngẫu nhiên, lấy từ các trang ngẫu nhiên của danh sách."""
        first = self.page(1, country)
        pages = max(1, -(-int(first.get("count") or 0) // PAGE_SIZE))
        order = random.sample(range(1, pages + 1), min(MAX_PAGES, pages))
        for n in order:
            items = (first if n == 1 else self.page(n, country)).get("results") or []
            random.shuffle(items)
            for it in items:
                if country and (it.get("country_code") or "").upper() != country:
                    continue
                raw = self.to_raw(it)
                if raw:
                    yield raw


# ------------------------------------------------------------------ thay proxy
def _cached_ip(raw: str) -> str:
    k = key_of(raw)
    at, ip = _ips.get(k, (0.0, ""))
    if time.time() - at > (IP_TTL if ip else 60):  # proxy chết: 1 phút sau mới thử lại, để gắn hàng loạt không chờ lặp
        ip = exit_ip(raw)
        _ips[k] = (time.time(), ip)
    return ip


def _write_history(profile: dict, old: str, new: str, ip: str) -> None:
    path = config.CONFIG_DIR / "proxy_history.csv"  # có mật khẩu proxy, đã nằm trong .gitignore
    is_new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["Thời điểm", "Profile", "ID", "Proxy cũ", "Proxy mới", "IP mới"])
        w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), profile["name"], profile["id"], old, new, ip])


def _pick(gpm, api: Webshare, profile: dict, old: str, country: str, everyone: dict, log, check) -> str:
    """Chọn một proxy Webshare sống, không trùng profile nào khác, rồi ghi vào profile. Gọi khi đang giữ _lock."""
    others = [r for pid, r in everyone.items() if pid != profile["id"] and r]
    used_keys = {key_of(r) for r in others} | {key_of(old)}
    used_ips = {p["host"] for p in map(parse, others) if p}
    with ThreadPoolExecutor(8) as pool:
        used_ips |= {ip for ip in pool.map(_cached_ip, others) if ip}
    log.info(f"Tìm proxy Webshare ({country or 'mọi nước'}), so trùng với {len(others)} profile đang có proxy")
    tried = dup = slow = 0
    max_ms = float(api.max_ms or 0)
    for raw in api.candidates(country):
        check()
        if key_of(raw) in used_keys:
            dup += 1
            continue
        if tried >= MAX_CANDIDATES:
            break
        tried += 1
        ip = check_live(raw, max_ms)
        if not ip:
            slow += 1
            continue
        if ip in used_ips:
            dup += 1
            continue
        now = gpm.raw_proxies()  # kiểm lại ngay trước khi sửa: có thể vừa có ai đổi proxy bằng tay
        if now.get(profile["id"]) != old:
            raise ProxyError("proxy của profile vừa được đổi ở nơi khác nên giữ nguyên")
        if key_of(raw) in {key_of(r) for pid, r in now.items() if pid != profile["id"]}:
            dup += 1
            continue
        _write_history(profile, old, raw, ip)
        gpm.set_proxy(profile["id"], raw)
        _ips[key_of(raw)] = (time.time(), ip)
        log.info(f"Đã gắn proxy: {label(old)} -> {label(raw)}, IP {ip} (thử {tried}, bỏ {dup} trùng)")
        return label(raw)
    raise ProxyError(f"không tìm được proxy Webshare sống, đủ nhanh và không trùng "
                     f"(đã thử {tried}, {slow} chết/chậm, bỏ {dup} trùng)")


def replace_proxy(gpm, cfg: dict, profile: dict, log, check=lambda: None, slow: bool = False) -> str:
    """Thay proxy chết (hoặc quá chậm khi slow=True) của một profile.

    Trả về tên rút gọn của proxy mới; ném ProxyError nếu không thay.
    """
    conf = cfg["webshare"]
    api = Webshare(conf)
    with _lock:
        everyone = gpm.raw_proxies()
        old = everyone.get(profile["id"], "")
        if not old:
            raise ProxyError("profile không dùng proxy nên không tự thêm")
        if slow:  # sống nhưng trình duyệt hết giờ chờ: đó chính là lý do phải thay, không cần chờ nó chết hẳn
            log.info("Proxy quá chậm, tìm proxy thay thế")
        elif not is_dead(old):
            raise ProxyError("proxy vẫn kết nối được khi thử trực tiếp nên giữ nguyên")
        else:
            log.info("Proxy chết, tìm proxy thay thế")
        country = country_of(old) or (conf.get("country") or "").strip().upper()
        return _pick(gpm, api, profile, old, country, everyone, log, check)


def assign_proxies(gpm, cfg: dict, profiles: list[dict], replace: bool, logger_for, check=lambda: None,
                   on_item=lambda i, status, detail: None) -> None:
    """Nút 'Gắn proxy': gắn cho từng profile một proxy Webshare sống, không trùng với proxy đang dùng ở mọi profile.

    profiles: [{id, name}]. Profile đang có proxy chỉ bị thay khi replace=True (giữ đúng nước của proxy cũ).
    Mỗi profile lỗi độc lập; check() ném ngoại lệ để dừng giữa chừng.
    """
    conf = cfg["webshare"]
    api = Webshare(conf)
    default = (conf.get("country") or "").strip().upper()
    for i, prof in enumerate(profiles):
        check()
        log = logger_for(prof["name"])
        on_item(i, "running", "Đang tìm proxy")
        try:
            with _lock:
                everyone = gpm.raw_proxies()
                if prof["id"] not in everyone:
                    raise ProxyError("không còn profile này trong GPM Login")
                old = everyone[prof["id"]]
                if old and not replace:
                    on_item(i, "skipped", "Đang có proxy, giữ nguyên")
                    continue
                new = _pick(gpm, api, prof, old, country_of(old) or default, everyone, log, check)
            on_item(i, "done", new)
        except (ProxyError, GpmError) as e:
            log.error(f"Chưa gắn được proxy: {e}")
            on_item(i, "error", str(e))


def test(cfg: dict) -> str:
    """Nút 'Kiểm tra Webshare': chỉ đọc danh sách, không sửa profile nào."""
    conf = cfg["webshare"]
    country = (conf.get("country") or "").strip().upper()
    api = Webshare(conf)
    d = api.page(1, country)
    items = d.get("results") or []
    usable = [r for r in map(api.to_raw, items) if r]
    if not usable:
        raise ProxyError(f"Key đúng nhưng không có proxy dùng được (tổng {d.get('count', 0)}). Kiểm tra Loại gói và Quốc gia")
    live = sum(1 for r in random.sample(usable, min(3, len(usable))) if check_live(r))
    return f"Webshare: {d.get('count', 0)} proxy {country}, thử {min(3, len(usable))} cái, sống {live}"
