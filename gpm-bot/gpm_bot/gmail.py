"""Thao tác Gmail trong trình duyệt của profile: gửi, tìm thư chưa đọc, mở đọc, đánh sao, trả lời.

Gmail bỏ qua hl=en nếu tài khoản đặt ngôn ngữ khác, nên KHÔNG tìm theo chữ hiển thị (Compose, Reply...).
Selector dưới đây dựa trên class/thuộc tính, đã đối chiếu trên Gmail tiếng Việt và tiếng Anh.
"""
from __future__ import annotations

import csv
import re
import threading
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import config, mail_pool
from .ai import AiError, Summarizer, one_line
from .human import Human
from .webshare import ProxyDead, ProxySlow

BASE = "https://mail.google.com/mail/u/0/?hl=en"
ROWS = 'div[role="main"] tr.zA'
BODY = 'div[role="textbox"][g_editable="true"]'
COMPOSE = '[gh="cm"]:visible'
SLOW = 90000  # qua proxy chậm, khung soạn thư có lúc hơn 30 giây mới hiện
SENT_TEXT = re.compile(r"Message sent|Đã gửi thư|Thư đã gửi|Đã gửi", re.I)

_log_lock = threading.Lock()


class GmailError(RuntimeError):
    pass


class GmailSlow(GmailError):
    """Hết giờ chờ Gmail tải (proxy chậm). Chưa gửi/ghi gì."""


# ------------------------------------------------------------------ mở Gmail
def open_gmail(context, human: Human, log, hash_: str = "#inbox"):
    """Mở Gmail ở tab mới. Trả về (page, địa chỉ email của tài khoản đang đăng nhập)."""
    page = context.new_page()
    try:
        _goto(page, human, BASE + hash_, first=True)
        try:
            page.wait_for_selector('div[role="main"]', timeout=SLOW)
        except Exception:
            href = page.evaluate("location.href")
            if "accounts.google." in href or "workspace.google.com" in href:
                raise GmailError("Profile chưa đăng nhập Gmail") from None
            if "mail.google.com" in href:
                raise ProxySlow("Gmail tải quá chậm qua proxy của profile (hết giờ chờ hộp thư)") from None
            raise GmailError(f"Không mở được Gmail (đang ở {href[:80]})") from None
        human.pause(2.0, 4.0)
        m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", page.title())
        me = m.group(0).lower() if m else ""
        if not me:
            log.warning("Không đọc được địa chỉ của tài khoản từ tiêu đề trang Gmail")
        return page, me
    except Exception:
        page.close()
        raise


def _goto(page, human: Human, url: str, first: bool = False) -> None:
    """Mở trang, thử lại tối đa 3 lần khi proxy rớt kết nối."""
    for attempt in range(3):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=SLOW)
            return
        except Exception as e:
            if attempt == 2 or not re.search(r"net::ERR_|Timeout", str(e)):
                if first and "net::ERR_" in str(e):
                    raise ProxyDead("Không tải được Gmail qua proxy của profile (đã thử 3 lần)") from None
                if first and "Timeout" in str(e):
                    raise ProxySlow("Gmail tải quá chậm qua proxy của profile (đã thử 3 lần)") from None
                if re.search(r"net::ERR_|Timeout", str(e)):
                    raise GmailSlow("Không tải được Gmail qua proxy của profile (đã thử 3 lần)") from None
                raise GmailError(f"Không mở được Gmail: {one_line(str(e))[:120]}") from None
            human.pause(3, 6)


def _open_compose(page, human: Human):
    """Mở khung soạn thư. Gmail chưa tải xong thì bỏ qua cú bấm, nên nếu không thấy khung thì tải lại trang và bấm lại."""
    box = page.locator('input[peoplekit-id]:visible').first
    for attempt in range(3):
        if attempt:
            human.check()
            _goto(page, human, "about:blank")
            _goto(page, human, BASE + "#inbox")
        try:
            page.locator(COMPOSE).first.click(timeout=SLOW)
            box.wait_for(timeout=50000)
            return box
        except Exception:
            human.pause(2, 4)
    raise GmailSlow("Không mở được khung soạn thư sau 3 lần (Gmail tải quá chậm qua proxy)")


def _wait_sent(page) -> None:
    """Chờ Gmail xác nhận đã gửi: link 'Xem thư' (#link_vsm) không phụ thuộc ngôn ngữ, hoặc dòng thông báo."""
    toast = page.locator("#link_vsm:visible").or_(page.locator("span.bAq:visible").filter(has_text=SENT_TEXT))
    try:
        toast.first.wait_for(timeout=60000)
    except Exception:
        raise GmailError("Đã bấm gửi nhưng không thấy Gmail xác nhận; kiểm tra mục Đã gửi trước khi chạy lại") from None


# ------------------------------------------------------------------ gửi thư
def send_mail(page, human: Human, to: str, subject: str, body: str, dry_run: bool) -> None:
    """Soạn và gửi một thư. Chạy thử: soạn đủ rồi hủy nháp, không gửi."""
    box = _open_compose(page, human)
    human.pause(1.0, 2.2)
    box.click()
    human.type_text(page, to)
    human.pause(0.4, 0.9)
    page.keyboard.press("Tab")  # chốt địa chỉ thành chip người nhận
    human.pause(0.5, 1.0)
    page.locator('input[name="subjectbox"]:visible').first.click()
    human.type_text(page, subject)
    human.pause(0.5, 1.2)
    page.locator(f'{BODY}:visible').first.click()
    human.type_text(page, body)
    human.pause(1.0, 2.5)
    if dry_run:
        page.locator('div.oh[role="button"]:visible').first.click()
        human.pause(0.8, 1.5)
        return
    page.keyboard.press("Control+Enter")
    _wait_sent(page)
    human.pause(1.5, 3.0)


# ------------------------------------------------------------------ thư chưa đọc
_ROWS_JS = """(sel) => [...document.querySelectorAll(sel)].map(r => ({
  thread: (r.querySelector('[data-thread-id]') || {getAttribute() {}}).getAttribute('data-thread-id') || '', visible: r.offsetParent !== null, unread: r.classList.contains('zE'),
  sender: ((r.querySelector('span[email]') || {}).getAttribute?.('email') || '').toLowerCase(),
  subject: ((r.querySelector('span.bog') || {}).innerText || '').trim(),
})).filter(r => r.visible)"""


def unread_hash(senders: list[str]) -> str:
    """Địa chỉ trang tìm thư chưa đọc từ pool. Mở thẳng trang này ngay từ đầu thì Gmail chỉ phải tải một lần."""
    return "#search/" + quote("is:unread in:inbox from:(" + " OR ".join(senders) + ")", safe="")


def list_unread(page, human: Human, senders: list[str]) -> list[dict]:
    """Đọc danh sách thư chưa đọc trên trang tìm kiếm ĐANG mở (không tải lại)."""
    try:
        page.locator(f'{ROWS}:visible, div[role="main"] td.TC:visible').first.wait_for(timeout=SLOW)
    except Exception:
        raise ProxySlow("Gmail không tải xong kết quả tìm kiếm (mạng/proxy quá chậm)") from None
    human.pause(2.5, 4.0)
    allowed = {s.lower() for s in senders}
    rows = page.evaluate(_ROWS_JS, ROWS)
    return [r for r in rows if r["unread"] and r["thread"] and r["sender"] in allowed]


def back_to_list(page, human: Human, search: str, thread: str) -> None:
    """Quay về danh sách bằng cách đổi #hash (Gmail không tải lại); không thấy thư cần mở thì mới tải lại trang."""
    page.evaluate("h => { location.hash = h }", search)
    row = page.locator(f'{ROWS}:visible:has([data-thread-id="{thread}"])').first
    try:
        row.wait_for(timeout=25000)
    except Exception:
        page.goto("about:blank")
        _goto(page, human, BASE + search)
        try:
            row.wait_for(timeout=SLOW)
        except Exception:
            raise GmailError("Không quay lại được danh sách thư") from None
    human.pause(1.5, 3.0)


def open_thread(page, human: Human, row: dict) -> None:
    """Mở thư ở dòng đã chọn rồi đọc vài giây có cuộn."""
    sel = f'{ROWS}:visible:has([data-thread-id="{row["thread"]}"]) span.bog'  # theo mã thư, không theo thứ tự dòng
    page.locator(sel).first.click()
    page.locator('div[role="main"] h2.hP:visible').first.wait_for(timeout=SLOW)
    human.pause(2.5, 5.0)
    human.scroll(page, human.rng.uniform(150, 400))
    human.pause(2.0, 5.0)


def star_open_thread(page, human: Human) -> bool:
    """Đánh dấu sao thư đang mở. Trả về False nếu thư đã có sao."""
    star = page.locator('div[role="main"] .zd[role="checkbox"][aria-checked="false"]:visible').last  # thư mới nhất trong chuỗi
    if not star.count():
        return False
    star.click()
    human.pause(0.8, 1.6)
    return True


def reply_open_thread(page, human: Human, body: str) -> None:
    """Trả lời thư đang mở."""
    page.locator('div[role="main"] span.ams.bkH:visible').last.click()
    editor = page.locator(f'div[role="main"] {BODY}:visible').last
    editor.wait_for(timeout=SLOW)
    human.pause(0.8, 1.6)
    editor.click()
    human.type_text(page, body)
    human.pause(1.0, 2.2)
    page.keyboard.press("Control+Enter")
    _wait_sent(page)
    human.pause(1.5, 3.0)


# ------------------------------------------------------------------ nội dung thư
def _use_ai(cfg: dict, ai: Summarizer) -> bool:
    mode = cfg["gmail"].get("content_mode", "auto")
    if mode == "template":
        return False
    if mode == "ai" and not ai.enabled:
        raise GmailError(f"Chế độ nội dung là 'chỉ AI' nhưng {ai.reason}")
    return ai.enabled


def _custom(cfg: dict, key: str) -> list:
    """Mẫu người dùng tự sửa trong Cài đặt (bỏ qua nếu vẫn là mẫu mặc định)."""
    vals = cfg["gmail"].get(key) or []
    return [] if vals == config.DEFAULTS["gmail"][key] else vals


def compose_mail(cfg: dict, ai: Summarizer, human: Human, log) -> tuple[str, str]:
    g = cfg["gmail"]
    if _use_ai(cfg, ai):
        try:
            for _ in range(2):
                hint, topic = mail_pool.ai_hint(human.rng)
                avoid = ", ".join(f'"{x}"' for x in mail_pool.recent_subjects()[-15:])
                raw = ai.ask_raw(
                    f"Write a short, casual email between two acquaintances in {g['language']}. {hint} "
                    "Do not address the recipient by name and do not invent names; "
                    "no placeholders such as [Name], no links. Vary the greeting and sign-off. "
                    + (f"Do NOT reuse any of these subjects: {avoid}. " if avoid else "")
                    + "Answer in exactly this format:\nSUBJECT: <subject line>\nBODY: <email body>")
                m = re.search(r"SUBJECT:\s*(.+?)\s*\nBODY:\s*(.+)", raw, re.S)
                if not m:
                    log.warning("AI viết thư sai định dạng")
                    continue
                subject, body = one_line(m.group(1)), m.group(2).strip()
                if mail_pool.seen(body) or mail_pool.base_subject(subject) in mail_pool.recent_subjects():
                    log.info("AI viết trùng thư cũ, viết lại")
                    continue
                mail_pool.remember(subject, body, topic)
                return subject, body
            log.warning("AI viết trùng/sai định dạng, dùng kho nội dung")
        except AiError as e:
            if g.get("content_mode") == "ai":
                raise GmailError(f"AI lỗi: {e}") from e
            log.warning(f"AI lỗi ({e}), dùng kho nội dung")
    subs, bodies = _custom(cfg, "subjects"), _custom(cfg, "bodies")
    if subs and bodies and human.chance(15):
        subject, body = human.rng.choice(subs), human.rng.choice(bodies)
        if not mail_pool.seen(subject + body):
            mail_pool.remember(subject, subject + body)
            return subject, body
    subject, body, topic = mail_pool.make_mail(human.rng)
    mail_pool.remember(subject, body, topic)
    return subject, body


def compose_reply(cfg: dict, ai: Summarizer, human: Human, log, subject: str) -> str:
    g = cfg["gmail"]
    if _use_ai(cfg, ai):
        try:
            tone = human.rng.choice(["warm", "cheerful", "relaxed", "brief", "chatty", "a little busy but kind"])
            text = ai.ask_raw(
                f"Write a short, {tone} reply in {g['language']} to an email whose subject is "
                f"\"{subject}\". {human.rng.choice(['1', '1 to 2', '2 to 3'])} sentences, actually respond to the topic, "
                "do not start with 'Thanks', no placeholders, no names. Reply text only.").strip()
            if text and not mail_pool.seen(text):
                mail_pool.remember(body=text)
                return text
            log.info("AI trả lời trùng, dùng kho nội dung")
        except AiError as e:
            if g.get("content_mode") == "ai":
                raise GmailError(f"AI lỗi: {e}") from e
            log.warning(f"AI lỗi ({e}), dùng kho nội dung")
    reps = _custom(cfg, "replies")
    if reps and human.chance(15):
        text = human.rng.choice(reps)
        if not mail_pool.seen(text):
            mail_pool.remember(body=text)
            return text
    text = mail_pool.make_reply(human.rng, subject)
    mail_pool.remember(body=text)
    return text


def pool_of(cfg: dict) -> list[str]:
    seen, out = set(), []
    for a in cfg["gmail"].get("pool") or []:
        a = str(a).strip().lower()
        if re.fullmatch(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", a) and a not in seen:
            seen.add(a)
            out.append(a)
    return out


def precheck(cfg: dict) -> str:
    return "" if pool_of(cfg) else "Pool email đang trống. Nhập danh sách địa chỉ ở tab Cài đặt rồi bấm Lưu cài đặt"


# ------------------------------------------------------------------ nhật ký hoạt động
def log_activity(out_dir: Path, profile: str, action: str, other: str, subject: str, status: str) -> None:
    """Ghi thêm một dòng vào output/<ngày>/gmail_log.csv (nhiều profile ghi chung một file)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "gmail_log.csv"
    with _log_lock:
        new = not path.exists()
        with open(path, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["Thời điểm", "Profile", "Thao tác", "Địa chỉ liên quan", "Tiêu đề", "Kết quả"])
            w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), profile, action, other, subject, status])
