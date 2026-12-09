"""Gắn Playwright vào profile GPM đang mở qua remote debugging."""
from __future__ import annotations

from contextlib import contextmanager

from playwright.sync_api import sync_playwright

from .gpm_api import GpmClient
from .window import place


@contextmanager
def open_profile(gpm: GpmClient, profile_id: str, log, keep_if_already_running: bool = True,
                 state: dict | None = None, args: str = "", cfg: dict | None = None):
    """Mở profile, trả về BrowserContext có sẵn của profile (giữ nguyên cookie/đăng nhập).

    Luôn ngắt kết nối và stop profile trong finally. Ngoại lệ: profile đã được mở sẵn từ trước
    (người dùng đang dùng) thì để nguyên, không tắt.
    """
    info = gpm.start(profile_id, args)
    stop_after = not (info["already_running"] and keep_if_already_running)
    if state is not None:
        state["opened_by_user"] = not stop_after
    log.info(f"Đã mở profile, remote debugging {info['address']}"
             + ("" if stop_after else " (profile đang mở sẵn, chạy xong sẽ không tắt)"))
    pw = None
    try:
        pw = sync_playwright().start()
        browser = pw.chromium.connect_over_cdp(info["ws_url"], timeout=30000)
        if not browser.contexts:
            raise RuntimeError("Không thấy context mặc định của profile")
        if stop_after and cfg is not None:  # profile người dùng tự mở thì không kéo cửa sổ đi
            place(browser.contexts[0], cfg, log)
        yield browser.contexts[0]  # KHÔNG tạo context mới: context mới mất cookie của profile
    finally:
        try:
            if pw:
                pw.stop()  # chỉ ngắt kết nối CDP, không đóng trình duyệt
        except Exception:
            pass
        if stop_after:
            try:
                gpm.stop(profile_id)
                log.info("Đã stop profile")
            except Exception as e:
                log.error(f"Stop profile lỗi: {e}")


def close_quietly(page) -> None:
    """Đóng tab do tool tự mở. Không bao giờ đụng tab có sẵn của profile."""
    try:
        if page and not page.is_closed():
            page.close()
    except Exception:
        pass
