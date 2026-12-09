"""Tiết kiệm data: cache Chrome lưu bền ngoài GPM, và chặn phần thừa khi đọc báo."""
from __future__ import annotations

import re

from . import config

CACHE_DIR = config.ROOT / "cache"
# Dùng CDP setBlockedURLs. KHÔNG dùng page.route của Playwright vì nó tắt luôn cache HTTP.
_MEDIA = ["jpg", "jpeg", "png", "webp", "gif", "avif", "svg", "mp4", "webm", "m3u8", "m4s", "woff", "woff2", "ttf", "otf"]
_HOSTS = ["doubleclick.net", "googlesyndication.com", "googletagmanager.com", "google-analytics.com", "adnxs.com",
          "amazon-adsystem.com", "criteo.com", "criteo.net", "taboola.com", "outbrain.com", "rubiconproject.com",
          "pubmatic.com", "openx.net", "scorecardresearch.com", "chartbeat.com", "connect.facebook.net", "hotjar.com",
          "moatads.com", "permutive.com", "permutive.app", "brightcove.net", "jwplayer.com", "jwplatform.com", "jwpcdn.com",
          # mạng quảng cáo/video dự phòng: nhiều báo bật lên khi quảng cáo chính bị chặn, tải còn nặng hơn
          "html-load.cc", "html-load.com", "solidkettle.com", "pub.network", "p7cloud.net", "mmvideocdn.com", "ntv.io",
          "trinitymedia.ai", "blogherads.com", "sendtonews.com", "myfinance.com", "script.ac", "rapidedge.io",
          "usersays.com", "anyclip.com", "connatix.com", "ex.co", "primis.tech", "teads.tv", "media.net",
          "casalemedia.com", "3lift.com", "indexww.com", "quantserve.com", "imasdk.googleapis.com"]
BLOCKED = ([f"*.{e}" for e in _MEDIA] + [f"*.{e}?*" for e in _MEDIA]
           + [f"*://*.{h}/*" for h in _HOSTS] + [f"*://{h}/*" for h in _HOSTS])


def launch_args(cfg: dict, profile_id: str) -> str:
    """GPM bỏ cache mỗi lần đóng profile, nên đặt cache ở thư mục riêng của từng profile, ngoài GPM."""
    conf = cfg.get("data_saver") or {}
    if not conf.get("persist_cache", True) or not re.fullmatch(r"[\w-]+", profile_id):
        return ""
    size = max(50, int(conf.get("cache_mb", 150))) * 1024 * 1024
    return f'--disk-cache-dir="{CACHE_DIR / profile_id}" --disk-cache-size={size}'


class Blocker:
    """Chặn ảnh, font, video, quảng cáo trên MỘT tab (tab đọc báo). Không đụng Gmail, Sheets hay tab khác."""

    def __init__(self, page, cfg: dict, log):
        self.session = None
        if not (cfg.get("data_saver") or {}).get("block_news_media", True):
            return
        try:
            self.session = page.context.new_cdp_session(page)
            self.session.send("Network.enable")
            self._set(BLOCKED)
        except Exception as e:  # không chặn được thì vẫn đọc bài bình thường
            self.session = None
            log.warning(f"Không bật được tiết kiệm data khi đọc báo: {str(e).splitlines()[0][:100]}")

    def _set(self, urls: list[str]) -> None:
        self.session.send("Network.setBlockedURLs", {"urls": urls})

    @staticmethod
    def _nav(page, url: str, timeout: float) -> None:
        """page.goto, thử lại khi trang đang tự chuyển hướng (có cache thì hai lệnh dễ đụng nhau)."""
        for attempt in range(3):
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=timeout)
                return
            except Exception as e:
                if attempt == 2 or not re.search(r"interrupted by another navigation|ERR_ABORTED", str(e)):
                    raise
                page.wait_for_timeout(2500)

    def goto(self, page, url: str, timeout: float) -> None:
        """Mở trang; nếu chính trang đó vướng danh sách chặn thì mở lại một lần không chặn."""
        try:
            self._nav(page, url, timeout)
        except Exception as e:
            if not self.session or "ERR_BLOCKED_BY" not in str(e):
                raise
            self._set([])
            try:
                self._nav(page, url, timeout)
            finally:
                self._set(BLOCKED)
