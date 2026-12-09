"""Thao tác trên YouTube Studio theo đúng luồng một người dùng sẽ làm.

Đi qua giao diện bằng chuột (lớp Human): menu Content -> lọc Claims -> rê vào ô thông báo ->
View details -> Take action -> Trim out segment -> Save -> tích ô xác nhận -> Confirm changes.
Selector dựa vào id/tên thẻ của Studio chứ không dựa vào chữ hiển thị, nên chạy được với
mọi ngôn ngữ giao diện. Các đoạn JS dùng hàm tiện ích trong cdp.PRELUDE (vis/all/one/txt).
"""
import json
import re
import time
from urllib.parse import quote

from .cdp import CdpError
from .config import DEBUG_DIR
from .human import HumanError

STUDIO = "https://studio.youtube.com"
CLAIM_FILTER = quote(json.dumps(
    [{"name": "HAS_COPYRIGHT_CLAIM", "value": "VIDEO_HAS_COPYRIGHT_CLAIM"}], separators=(",", ":")))

# Studio tạo hộp thoại mới mỗi lần mở và để lại hộp cũ bị ẩn trong trang,
# nên luôn lấy bản đang hiển thị của từng loại hộp thoại.
DLG = "(host => one(host + ' tp-yt-paper-dialog#dialog'))"
DETAILS, ACTIONS, EDIT, SAVE = (
    "ytcr-video-content-details-dialog", "ytcr-video-actions-dialog", "ytcr-editing-tool-dialog", "ytve-save-dialog")
# "Claim overview": bấm View details ở danh sách thì Studio mở nó dạng lớp phủ ngay trên danh sách.
HOME = "ytcr-video-home-dialog"
CLAIM_ROWS = "all('ytcr-video-content-list-row')"
TRIM_ID = "#action-card-NON_TAKEDOWN_CLAIM_OPTION_TRIM"


def _in_dialog(host, inner):
    """Finder: phần tử `inner` bên trong hộp thoại `host` đang hiển thị."""
    return f"() => {{ const d = {DLG}('{host}'); return d ? one({json.dumps(inner)}, d) : null; }}"


def _dialog_open(host):
    return f"() => !!{DLG}('{host}')"


ROW_BTN = "(a) => { const r = " + CLAIM_ROWS + "[a.i]; return r ? r.querySelector(a.sel) : null; }"


def _list_row_part(inner):
    """Finder: một phần (`inner`, biểu thức JS dùng biến r) của hàng video có id cho trước trong danh sách."""
    return ("(id) => { const a = document.querySelector('ytcp-video-row a[href*=\"/video/' + id + '/\"]');"
            " const r = a ? a.closest('ytcp-video-row') : null; return r ? (" + inner + ") : null; }")


LIST_ROW = _list_row_part("r")
NOTICE_CELL = _list_row_part("r.querySelector('.tablecell-restrictions .ytcpVideoNoticesNoticesContent')"
                             " || r.querySelector('.tablecell-restrictions')")
ROW_TITLE = _list_row_part("r.querySelector('a#video-title')")
# Nút View details trong tooltip của ĐÚNG hàng đó (tooltip của hàng bên cạnh có thể còn hiện một nhịp).
TIP_BUTTON = _list_row_part(
    "(() => { const c = r.querySelector('.tablecell-restrictions .ytcpVideoNoticesNoticesContent');"
    " const tid = c && c.getAttribute('aria-describedby'); const tip = tid && document.getElementById(tid);"
    " const b = (tip || r).querySelector('ytcp-video-notices-tooltip-body #primary-action-button');"
    " return b && vis(b) ? b : null; })()")


class StudioError(Exception):
    pass


class NotLoggedIn(StudioError):
    pass


def _need(value, message):
    if not value:
        raise StudioError(message)
    return value


# ---------- vào Studio và danh sách video ----------
def open_studio(h):
    """Đảm bảo tab đang ở Studio cấp kênh. Trả về {'id': channel_id, 'name': tên kênh}."""
    tab = h.tab
    if "studio.youtube.com/channel/" not in tab.url():
        tab.navigate(STUDIO + "/")  # lần đầu mở tab, giống gõ địa chỉ / bấm bookmark
    info = tab.wait_for(r"""() => {
      if (location.hostname === 'accounts.google.com') return {login: true};
      const m = /studio\.youtube\.com\/channel\/([\w-]+)/.exec(location.href);
      if (!m || !one("ytcp-navigation-drawer a[href*='/videos']")) return null;
      return {id: m[1], name: txt(document.querySelector('#entity-name'))};
    }""", timeout=60)
    if not info:
        raise StudioError(f"Không vào được YouTube Studio (đang ở {tab.url().split('?')[0][:80]}).")
    if info.get("login"):
        raise NotLoggedIn("Profile chưa đăng nhập Google/YouTube.")
    if not info.get("name"):
        time.sleep(2)
        info["name"] = tab.evaluate("() => txt(document.querySelector('#entity-name'))") or ""
    return info


_LIST_JS = r"""() => [...document.querySelectorAll('ytcp-video-row')].map(r => {
  const a = r.querySelector('a#video-title') || r.querySelector('a[href*="/video/"]');
  const m = /\/video\/([^\/]+)/.exec(a ? a.getAttribute('href') : '');
  const t = s => txt(r.querySelector(s));
  return {id: m ? m[1] : null, title: t('#video-title'), duration: t('.timestamp-badge .label'),
          restriction: t('.tablecell-restrictions'), visibility: t('.tablecell-visibility'), date: t('.tablecell-date')};
}).filter(v => v.id)"""

_ON_FILTERED_LIST = "() => location.pathname.includes('/videos/') && location.href.includes('HAS_COPYRIGHT_CLAIM')"


_LIST_STATE = r"""() => {
  const rows = [...document.querySelectorAll('ytcp-video-row')];
  const ids = rows.map(r => { const a = r.querySelector('a[href*="/video/"]'); const m = a && /\/video\/([^\/]+)/.exec(a.getAttribute('href')); return m ? m[1] : '?'; });
  return {filtered: location.pathname.includes('/videos/') && location.href.includes('HAS_COPYRIGHT_CLAIM'),
          chip: all('ytcp-filter-bar ytcp-chip').length > 0, rows: rows.length,
          frame: !!one('ytcp-table-footer, ytcp-video-section'),
          unnoticed: rows.filter(r => !r.querySelector('.tablecell-restrictions .ytcpVideoNoticesNoticesContent')).length,
          sig: ids.join(',') + '|' + txt(document.querySelector('ytcp-table-footer .page-description'))};
}"""


def _list_sig(tab):
    try:
        return (tab.evaluate(_LIST_STATE) or {}).get("sig")
    except CdpError:
        return None


def _wait_list(tab, stale_sig=None, timeout=60):
    """Chờ tới khi danh sách ĐÃ LỌC thật sự hiển thị xong. Trả về True nếu có hàng, False nếu trống.

    Sau khi bấm lọc, danh sách cũ (chưa lọc) còn nằm trên màn hình cho tới khi kết quả về, lâu hay
    mau tuỳ mạng của profile. Vì vậy chỉ coi là xong khi: URL đã có bộ lọc, chip lọc đã hiện, mọi hàng
    đều có ô thông báo, nội dung khác với danh sách cũ (`stale_sig`) và đứng yên được vài giây.
    """
    start = time.time()
    last_sig, stable_since = None, 0.0
    while time.time() - start < timeout:
        try:
            st = tab.evaluate(_LIST_STATE)
        except CdpError as e:
            if "Mất kết nối" in str(e):
                raise
            st = None
        ok = bool(st) and st["filtered"] and st["chip"] and st["frame"] and not st["unnoticed"]
        # Kết quả lọc trùng y hệt danh sách cũ là chuyện hiếm; chờ 12 giây rồi mới chấp nhận.
        if ok and st["sig"] == stale_sig and time.time() - start < 12:
            ok = False
        if ok:
            if st["sig"] != last_sig:
                last_sig, stable_since = st["sig"], time.time()
            elif time.time() - stable_since >= (2.5 if st["rows"] else 5):
                return st["rows"] > 0
        else:
            last_sig = None
        time.sleep(0.5)
    raise StudioError("Danh sách video đã lọc theo Claims không tải xong (mạng của profile chậm hoặc Studio lỗi).")


def open_claim_list(h, channel_id):
    """Mở Content rồi lọc theo Claims bằng chuột. Lượt sau chỉ cần tải lại trang đang lọc sẵn."""
    tab = h.tab
    if tab.evaluate(_ON_FILTERED_LIST):
        h.pause(0.6, 1.4)
        # Tải lại trang rồi chờ tới khi trang MỚI thật sự thay trang cũ, kẻo đọc nhầm danh sách của lượt trước.
        origin = tab.evaluate("() => performance.timeOrigin")
        tab.reload()
        _need(tab.wait_for("(o) => performance.timeOrigin !== o && document.readyState !== 'loading'", origin, timeout=90),
              "Tải lại danh sách video không xong (mạng của profile chậm).")
        return _wait_list(tab)
    stale = None
    try:
        h.click("() => one(\"ytcp-navigation-drawer a[href*='/videos']\")", what="menu Content")
        _need(tab.wait_for("() => location.pathname.includes('/videos') && !!one('ytcp-filter-bar #text-input')",
                           timeout=40), "Trang Content không tải được.")
        tab.wait_for("() => document.querySelectorAll('ytcp-video-row').length", timeout=25)
        h.think()
        h.click("() => one('ytcp-filter-bar #text-input')", what="ô lọc")
        stale = _list_sig(tab)  # danh sách chưa lọc đang hiện, để nhận biết lúc kết quả lọc thay thế nó
        h.click("() => one(\"tp-yt-paper-item[test-id*='HAS_COPYRIGHT_CLAIM']\")", timeout=10, what="mục lọc Claims")
    except HumanError:
        # Giao diện lọc không như mong đợi: mở thẳng danh sách đã lọc (giống bấm bookmark).
        stale = None
        tab.navigate(f"{STUDIO}/channel/{channel_id}/videos/upload?filter={CLAIM_FILTER}")
        time.sleep(1.5)
    return _wait_list(tab, stale)


def list_claimed_videos(h, channel_id, max_pages=10):
    """Danh sách video đang có claim bản quyền."""
    tab = h.tab
    if not open_claim_list(h, channel_id):
        return []
    h.think()
    videos, seen = [], set()
    for _ in range(max_pages):
        for v in tab.evaluate(_LIST_JS) or []:
            if v["id"] not in seen:
                seen.add(v["id"])
                videos.append(v)
        nxt = "() => { const b = one('ytcp-table-footer #navigate-after'); return b && b.getAttribute('aria-disabled') !== 'true' ? b : null; }"
        if not h.rect(nxt):
            break
        before = _list_sig(tab)
        try:
            h.click(nxt, what="nút trang tiếp theo")
        except HumanError:
            break  # không sang được trang sau: lượt này chỉ xử lý các trang đã đọc
        _wait_list(tab, before)
        h.think()
    return videos


def back_to_list(h):
    """Đóng lớp phủ Claim overview (nút X), hoặc quay lại bằng lịch sử trình duyệt nếu đang ở trang riêng."""
    tab = h.tab
    for host in (SAVE, EDIT, ACTIONS, DETAILS, HOME):  # đóng từ hộp trong cùng ra ngoài
        if tab.evaluate(_dialog_open(host)):
            _close_dialog(h, host)
    if tab.evaluate(_ON_FILTERED_LIST):
        return
    hist = tab.send("Page.getNavigationHistory")
    entries, cur = hist.get("entries", []), hist.get("currentIndex", 0)
    target = next((e for e in reversed(entries[:cur])
                   if "/videos/" in e.get("url", "") and "HAS_COPYRIGHT_CLAIM" in e.get("url", "")), None)
    h.pause(0.5, 1.2)
    if target:
        tab.send("Page.navigateToHistoryEntry", {"entryId": target["id"]})
    else:
        tab.evaluate("() => history.back()")
    _need(tab.wait_for(_ON_FILTERED_LIST, timeout=30), "Không quay lại được danh sách video.")
    tab.wait_for("() => document.querySelectorAll('ytcp-video-row').length", timeout=25)
    h.pause(0.8, 1.6)


# ---------- trang bản quyền của một video ----------
_CLAIMS_JS = "() => " + CLAIM_ROWS + """.map(r => {
  const b = r.querySelector('#actions-button');
  return {title: txt(r.querySelector('#title-text')), category: txt(r.querySelector('.claim-category-text')),
          type: txt(r.querySelector('.content-type-text')), impact: txt(r.querySelector('.impact-text')),
          can_act: !!b && b.getAttribute('aria-disabled') !== 'true'};
})"""


def open_video_claims(h, video_id, title=""):
    """Từ danh sách: rê vào ô thông báo của video rồi bấm View details. Trả về danh sách claim."""
    tab = h.tab
    on_video = f"() => location.pathname.includes('/video/{video_id}/')"
    _need(h.rect(LIST_ROW, video_id), "Không thấy video trong danh sách đã lọc.")
    opened = f"() => !!{DLG}('{HOME}') || location.pathname.includes('/video/{video_id}/')"
    for _ in range(3):
        try:
            h.hover(NOTICE_CELL, video_id, what="ô thông báo bản quyền")
            # Đi thẳng từ ô thông báo xuống nút, lượn ra ngoài là tooltip tự đóng.
            h.click(TIP_BUTTON, video_id, timeout=6, what="nút View details", direct=True)
            if tab.wait_for(opened, timeout=20):
                break
        except HumanError:
            h.pause(0.8, 1.6)
    if not tab.evaluate(opened):
        # Tooltip không dùng được: đi đường khác, bấm tiêu đề video rồi vào mục Copyright ở menu trái.
        h.click(ROW_TITLE, video_id, what="tiêu đề video")
        _need(tab.wait_for(on_video, timeout=30), "Không mở được trang của video.")
    if tab.evaluate(on_video) and not tab.evaluate("() => /\\/(copyright|claims)/.test(location.pathname)"):
        h.think()
        h.click("() => one(\"ytcp-navigation-drawer a[href*='/copyright'], ytcp-navigation-drawer a[href*='/claims']\")",
                what="mục Copyright của video")
    elif title and not tab.evaluate(on_video):
        # Lớp phủ phải đúng là của video vừa rê chuột vào, tránh thao tác nhầm video bên cạnh.
        same = f"(t) => {{ const d = {DLG}('{HOME}'); return !!d && txt(d).includes(t); }}"
        if not tab.wait_for(same, re.sub(r"\s+", " ", title).strip()[:60], timeout=10):
            back_to_list(h)
            raise StudioError("Claim overview mở ra không khớp với video đang kiểm tra.")
    return read_claims(h, video_id)


def read_claims(h, video_id):
    """Đọc các claim trong phần Claim overview đang mở. Trả về [] khi video không còn claim."""
    tab = h.tab
    if not tab.wait_for(f"() => {CLAIM_ROWS}.length", timeout=25):
        _need(tab.evaluate(f"() => !!{DLG}('{HOME}') || (location.pathname.includes('/video/{video_id}/')"
                           " && !!one('ytcr-video-home-page, ytcp-navigation-drawer'))"),
              "Phần Claim overview của video không tải được.")
        return []
    h.think()
    return tab.evaluate(_CLAIMS_JS) or []


def claims_signature(claims):
    """Dấu vân tay của bộ claim, đổi khi YouTube gỡ/thêm claim (ví dụ sau khi cắt xong)."""
    return " || ".join(sorted(f"{c['title']}~{c['type']}~{c['impact']}" for c in claims))


def is_processing(claims):
    """Video đang được YouTube xử lý: mọi nút Take action đều bị khoá."""
    return bool(claims) and not any(c["can_act"] for c in claims)


def _close_dialog(h, host):
    tab = h.tab
    try:
        h.click(_in_dialog(host, ".close-button, #cancel-button"), timeout=6, what="nút đóng hộp thoại")
    except HumanError:
        tab.key("Escape", "Escape", 27)
    if not tab.wait_for(f"() => !{DLG}('{host}')", timeout=10):
        tab.key("Escape", "Escape", 27)
        tab.wait_for(f"() => !{DLG}('{host}')", timeout=8)
    h.pause(0.5, 1.1)


def read_segments(h, index):
    """Bấm View details của claim thứ index, đọc các khoảng thời gian bị nhận, rồi đóng lại."""
    tab = h.tab
    h.click(ROW_BTN, {"i": index, "sel": ".details-button"}, what="nút View details của claim")
    _need(tab.wait_for(_dialog_open(DETAILS), timeout=30), "Hộp chi tiết claim không mở.")
    found = f"() => {{ const d = {DLG}('{DETAILS}'); return d ? all('dd.content-found-in a', d).map(txt).filter(Boolean) : []; }}"
    tab.wait_for(f"() => ({found})().length", timeout=12)
    h.think()
    segs = tab.evaluate(found) or []
    _close_dialog(h, DETAILS)
    return segs


def _capture_debug(tab, tag):
    """Lưu ảnh màn hình khi một bước thao tác thất bại để dễ chẩn đoán."""
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        safe_tag = re.sub(r"[^\w-]", "_", tag)
        path = DEBUG_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_{safe_tag}.png"
        tab.screenshot(str(path))
        return str(path)
    except Exception:  # noqa: BLE001
        return ""


_ENABLED = "(el => !!el && el.getAttribute('aria-disabled') !== 'true' && !el.hasAttribute('disabled'))"


def trim_claim(h, index, dry_run=False):
    """Take action -> Trim out segment -> Save -> tích ô xác nhận -> Confirm, cho claim thứ index.

    Trả về dict:
      {'result': 'submitted', 'segments': [...]}        đã gửi lệnh cắt, YouTube bắt đầu xử lý
      {'result': 'dry_run', 'segments': [...]}          chạy thử, đã bấm Hủy
      {'result': 'unavailable', 'reason': '...'}        YouTube không cho cắt claim này
      {'result': 'error', 'reason': '...', 'debug': ''} thao tác thất bại giữa chừng
    """
    tab = h.tab
    step = "mở hộp thoại chọn cách giải quyết"
    try:
        if not tab.evaluate(f"(a) => {_ENABLED}(({ROW_BTN})(a))", {"i": index, "sel": "#actions-button"}):
            return {"result": "unavailable", "reason": "Nút Take action đang bị khoá (video đang được xử lý)."}
        h.click(ROW_BTN, {"i": index, "sel": "#actions-button"}, what="nút Take action")
        _need(tab.wait_for(_dialog_open(ACTIONS), timeout=30), "Hộp chọn cách giải quyết không mở.")
        h.think()

        card = _in_dialog(ACTIONS, TRIM_ID)
        state = tab.evaluate(f"() => {{ const c = ({card})(); return c ? "
                             f"{{disabled: c.hasAttribute('disabled'), note: txt(c.querySelector('.action-description-text'))}} : null; }}")
        if not state or state["disabled"]:
            reason = (state or {}).get("note") or "YouTube không đưa ra lựa chọn cắt đoạn cho claim này."
            _close_dialog(h, ACTIONS)
            return {"result": "unavailable", "reason": reason}

        step = "chọn Trim out segment"
        h.click(card, what="lựa chọn Trim out segment")
        cont = _in_dialog(ACTIONS, "#confirm-button")
        _need(tab.wait_for(f"() => {_ENABLED}(({cont})())", timeout=15), "Nút Continue không bật lên.")
        h.click(cont, what="nút Continue")

        step = "mở hộp thoại cắt đoạn"
        _need(tab.wait_for(_dialog_open(EDIT), timeout=45), "Hộp thoại cắt đoạn không mở.")
        times = (f"() => {{ const d = {DLG}('{EDIT}'); if (!d) return []; const s = all('#start-time-input #display', d).map(txt),"
                 f" e = all('#end-time-input #display', d).map(txt); return s.map((v, i) => v + ' → ' + (e[i] || '?')); }}")
        _need(tab.wait_for(f"() => ({times})().length", timeout=30), "Không đọc được mốc thời gian trong hộp thoại cắt đoạn.")
        h.think()
        segments = tab.evaluate(times) or []

        if dry_run:
            h.click(_in_dialog(EDIT, "#cancel-button"), what="nút Cancel")
            tab.wait_for(f"() => !{DLG}('{EDIT}')", timeout=10)
            return {"result": "dry_run", "segments": segments}

        step = "bấm Save"
        save = _in_dialog(EDIT, "#continue-button")
        _need(tab.wait_for(f"() => {_ENABLED}(({save})())", timeout=15), "Nút Save đang bị khoá.")
        h.click(save, what="nút Save")

        step = "tích ô xác nhận thay đổi vĩnh viễn"
        opened = tab.wait_for(f"() => {DLG}('{SAVE}') ? 'confirm' : (!{DLG}('{EDIT}') ? 'closed' : null)", timeout=30)
        _need(opened, "Không thấy hộp xác nhận sau khi bấm Save.")
        if opened == "confirm":
            h.think()
            checked = f"() => {{ const d = {DLG}('{SAVE}'); const c = d && d.querySelector('#confirm-checkbox #checkbox'); return !!c && c.getAttribute('aria-checked') === 'true'; }}"
            # Ô vuông thật sự vẽ ở đâu thì bấm vào đó; không được thì bấm dòng chữ bên cạnh.
            for inner in ("#confirm-checkbox #checkbox-container", "#confirm-checkbox #checkbox",
                          "#confirm-checkbox .label", "#confirm-checkbox"):
                if tab.evaluate(checked):
                    break
                box = _in_dialog(SAVE, inner)
                if h.rect(box):
                    h.click(box, timeout=5, what="ô xác nhận")
                    tab.wait_for(checked, timeout=3)
            _need(tab.evaluate(checked), "Không tích được ô xác nhận thay đổi vĩnh viễn.")

            step = "bấm Confirm changes"
            ok = (f"() => {{ const d = {DLG}('{SAVE}'); if (!d) return null;"
                  f" return all('.footer ytcp-button', d).filter(b => b.id !== 'cancel-button').pop() || null; }}")
            _need(tab.wait_for(f"() => {_ENABLED}(({ok})())", timeout=15), "Nút Confirm changes không bật lên sau khi tích ô.")
            h.pause(0.6, 1.4)
            h.click(ok, what="nút Confirm changes")

        step = "chờ Studio nhận lệnh cắt"
        _need(tab.wait_for(f"() => !{DLG}('{SAVE}') && !{DLG}('{EDIT}')", timeout=60),
              "Hộp thoại không đóng lại sau khi xác nhận, chưa chắc lệnh cắt đã được nhận.")
        h.pause(1.5, 2.5)
        return {"result": "submitted", "segments": segments}
    except (StudioError, HumanError, CdpError) as e:
        msg = str(e).split("\n")[0][:200]
        return {"result": "error", "reason": f"Lỗi ở bước {step}: {msg}", "debug": _capture_debug(tab, f"trim_{step}")}
