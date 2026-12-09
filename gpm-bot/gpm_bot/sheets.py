"""Ghi bảng kết quả ra Google Sheet.

Cách A (mode: browser, mặc định): điều khiển ngay trong trình duyệt của profile, file nằm đúng
Drive của tài khoản Google đang đăng nhập ở profile.

  Điểm tối ưu so với cách làm tay: bảng được dán bằng một sự kiện `paste` tổng hợp mang sẵn
  HTML (in đậm, wrap, ngày dạng text) bắn thẳng vào trang. KHÔNG dùng clipboard của Windows,
  nên chạy song song nhiều profile không tranh clipboard và không ghi đè clipboard người dùng.
  Đọc lại để kiểm tra cũng dùng sự kiện `copy` tổng hợp theo cách tương tự.

Cách B (mode: api): Google Sheets API qua gspread + service account. File nằm trong Drive của
service account, có thể share lại cho email của profile (sheets.share_with).
"""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field

from .config import ROOT
from .human import Human

CREATE_URL = "https://docs.google.com/spreadsheets/create?hl=en"  # hl=en: ép giao diện tiếng Anh để lệnh menu ổn định


class SheetError(RuntimeError):
    pass


class NotLoggedIn(SheetError):
    pass


@dataclass
class SheetTable:
    headers: list[str]
    rows: list[list[str]]
    text_cols: set[int] = field(default_factory=set)   # cột phải giữ nguyên dạng text (vd ngày dd/mm/yyyy)
    wrap_cols: set[int] = field(default_factory=set)
    link_cols: set[int] = field(default_factory=set)
    footer_title: str = ""
    footer_rows: list[tuple[str, str]] = field(default_factory=list)  # (nhãn, nội dung một dòng)

    @property
    def ncols(self) -> int:
        return len(self.headers)


def write_table(mode: str, *, context, human: Human, cfg: dict, log, title: str, table: SheetTable) -> dict:
    """Đổi giữa Cách A và B chỉ bằng `sheets.mode` trong settings."""
    if mode == "api":
        return _write_api(cfg, log, title, table)
    return _write_browser(context, human, cfg, log, title, table)


# ====================================================================== Cách A
def _td(text: str, *, bold=False, wrap=False, as_text=False, link=False, colspan=1) -> str:
    style = "vertical-align:top;"
    if bold:
        style += "font-weight:bold;"
    if wrap:
        style += "white-space:normal;word-wrap:break-word;"
    attrs = f' style="{style}"'
    if colspan > 1:
        attrs += f' colspan="{colspan}"'
    esc = html.escape(text, quote=True)
    if as_text:  # kiểu 2 = chuỗi: Sheets không tự đổi sang ngày/số
        payload = json.dumps({"1": 2, "2": text}, ensure_ascii=False)
        attrs += " data-sheets-value='%s'" % html.escape(payload, quote=False).replace("'", "&#39;")
    inner = f'<a href="{esc}">{esc}</a>' if link and text.startswith("http") else esc
    return f"<td{attrs}>{inner}</td>"


def build_clipboard(table: SheetTable) -> tuple[str, str]:
    """Trả về (html, tsv) để đưa vào sự kiện paste."""
    n = table.ncols
    trs = ["<tr>" + "".join(_td(h, bold=True) for h in table.headers) + "</tr>"]
    tsv = ["\t".join(table.headers)]
    for row in table.rows:
        trs.append("<tr>" + "".join(
            _td(v, wrap=i in table.wrap_cols, as_text=i in table.text_cols, link=i in table.link_cols)
            for i, v in enumerate(row)) + "</tr>")
        tsv.append("\t".join(row))
    if table.footer_title:
        trs.append("<tr>" + "<td></td>" * n + "</tr>")
        trs.append("<tr>" + _td(table.footer_title, bold=True, colspan=2) + "<td></td>" * (n - 2) + "</tr>")
        tsv += ["", table.footer_title]
        for label, text in table.footer_rows:
            trs.append("<tr>" + _td(label, bold=True, colspan=2) + _td(text, wrap=True, colspan=n - 2) + "</tr>")
            tsv.append(f"{label}\t\t{text}")
    doc = ('<meta charset="utf-8"><google-sheets-html-origin><table><tbody>'
           + "".join(trs) + "</tbody></table>")
    return doc, "\n".join(tsv)


_PASTE_JS = """([html, tsv]) => {
  const dt = new DataTransfer();
  dt.setData('text/html', html); dt.setData('text/plain', tsv);
  const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
  return !document.activeElement.dispatchEvent(ev);   // true = trang đã nhận và xử lý
}"""

_COPY_JS = """() => {
  const dt = new DataTransfer();
  const ev = new ClipboardEvent('copy', {clipboardData: dt, bubbles: true, cancelable: true});
  document.activeElement.dispatchEvent(ev);
  return {plain: ev.clipboardData.getData('text/plain'), html: ev.clipboardData.getData('text/html')};
}"""


def _goto(page, human: Human, ref: str) -> None:
    """Chọn ô/vùng qua Name box (bấm vào lưới dễ chọn nhầm ô)."""
    page.locator("#t-name-box").click()
    human.type_text(page, ref)
    page.keyboard.press("Enter")
    human.pause(0.4, 0.8)


def _tool_finder(page, human: Human, command: str) -> None:
    """Chạy một lệnh menu bằng ô tìm lệnh (Alt+/), ổn định hơn dò từng menu con."""
    page.keyboard.press("Alt+/")
    human.pause(0.6, 1.0)
    human.type_text(page, command)
    human.pause(1.0, 1.6)
    page.keyboard.press("Enter")
    human.pause(0.8, 1.3)


def _dismiss_popups(page, log) -> None:
    """Đóng gợi ý 'Tables / Got it' và sidebar nếu có. Không bao giờ làm dừng tác vụ."""
    for sel in ('button:has-text("Got it"):visible', '[role="button"]:has-text("Got it"):visible',
                '[aria-label="Close"]:visible'):
        try:
            loc = page.locator(sel).first
            if loc.count():
                loc.click(timeout=2000)
                log.info("Đã đóng popup/sidebar gợi ý của Sheets")
        except Exception:
            pass


def _read_range(page, human: Human, ref: str) -> dict:
    _goto(page, human, ref)
    return page.evaluate(_COPY_JS)


def _verify(page, human: Human, table: SheetTable, log) -> tuple[bool, str]:
    """Đọc lại A1:<cột cuối>3 để xác nhận đúng cột, đúng dòng, cột text vẫn là text."""
    last_col = chr(ord("A") + table.ncols - 1)
    nrows = min(3, 1 + len(table.rows))
    got = _read_range(page, human, f"A1:{last_col}{nrows}")
    lines = [ln.split("\t") for ln in got["plain"].replace("\r\n", "\n").split("\n")]
    if not lines or [c.strip() for c in lines[0]] != table.headers:
        return False, f"dòng tiêu đề đọc lại không khớp: {lines[:1]}"
    for r, row in enumerate(table.rows[: nrows - 1], start=1):
        if r >= len(lines) or len(lines[r]) != table.ncols:
            return False, f"dòng {r + 1} sai số cột"
        for c in table.text_cols:
            want = row[c]
            if lines[r][c].strip() != want:
                return False, f"ô cột {c + 1} dòng {r + 1} bị đổi: '{lines[r][c]}' (mong muốn '{want}')"
            # ô số/ngày thật sẽ bị căn phải trong HTML mà Sheets tự xuất ra
            m = re.search(r"<td([^>]*)>%s</td>" % re.escape(html.escape(want)), got["html"])
            if m and "text-align:right" in m.group(1):
                return False, f"ô '{want}' đang là kiểu ngày/số, không phải text"
    log.info(f"Đọc lại A1:{last_col}{nrows}: đúng cột, đúng dòng, cột ngày là text")
    return True, ""


def _type_cells(page, human: Human, table: SheetTable) -> None:
    """Phương án dự phòng: gõ từng ô, Tab sang cột, Enter xuống dòng. Chậm nhưng chắc."""
    _goto(page, human, "A1")
    all_rows = [table.headers] + [
        [("'" + v) if i in table.text_cols else v for i, v in enumerate(r)] for r in table.rows]
    if table.footer_title:
        all_rows += [[""], [table.footer_title]] + [[lb, "", tx] for lb, tx in table.footer_rows]
    for row in all_rows:
        for i, v in enumerate(row):
            if v:
                page.keyboard.insert_text(v)
            if i < len(row) - 1:
                page.keyboard.press("Tab")
            human.pause(0.05, 0.2)
        page.keyboard.press("Enter")  # Sheets tự quay về cột bắt đầu
        human.pause(0.15, 0.4)
    _goto(page, human, "1:1")
    page.keyboard.press("Control+b")


def _write_browser(context, human: Human, cfg: dict, log, title: str, table: SheetTable) -> dict:
    page = context.new_page()  # tab riêng của tác vụ
    try:
        page.goto(CREATE_URL, wait_until="domcontentloaded", timeout=60000)
        try:
            page.wait_for_url(re.compile(r"/spreadsheets/d/"), timeout=45000)
        except Exception:
            if "accounts.google." in page.url or "ServiceLogin" in page.url:
                raise NotLoggedIn("Profile chưa đăng nhập Google nên không tạo được Sheet") from None
            raise SheetError(f"Không mở được Sheet mới (đang ở {page.url[:80]})") from None
        page.wait_for_selector("#t-name-box", timeout=45000)
        human.pause(2.0, 3.5)
        _dismiss_popups(page, log)

        # --- đặt tên ---
        page.locator("input.docs-title-input").click()
        human.pause(0.3, 0.6)
        page.keyboard.press("Control+a")
        human.type_text(page, title)
        page.keyboard.press("Enter")
        human.pause(0.8, 1.4)

        # --- dán bảng vào A1 ---
        doc, tsv = build_clipboard(table)
        _goto(page, human, "A1")
        handled = page.evaluate(_PASTE_JS, [doc, tsv])
        human.pause(1.5, 2.5)
        _dismiss_popups(page, log)
        ok, why = (False, "trang không nhận sự kiện paste") if not handled else _verify(page, human, table, log)
        method = "paste"
        if not ok:
            log.warning(f"Dán bảng chưa đạt ({why}); chuyển sang gõ từng ô")
            _goto(page, human, "A1:Z200")
            page.keyboard.press("Delete")
            _type_cells(page, human, table)
            ok, why = _verify(page, human, table, log)
            method = "gõ từng ô"

        # --- định dạng: freeze dòng 1, độ rộng cột ---
        fmt_errors = []
        try:
            _goto(page, human, "A1")
            _tool_finder(page, human, "Freeze 1 row")
        except Exception as e:
            fmt_errors.append(f"freeze: {str(e)[:60]}")
        for col, width in (cfg["sheets"].get("column_widths") or {}).items():
            try:
                _goto(page, human, f"{col}:{col}")
                _tool_finder(page, human, "Resize column")
                box = page.locator('[role="dialog"]:visible input[type="text"]').first
                box.wait_for(timeout=5000)
                box.fill(str(int(width)))
                page.keyboard.press("Enter")
                human.pause(0.6, 1.0)
            except Exception as e:
                page.keyboard.press("Escape")
                fmt_errors.append(f"cột {col}: {str(e)[:60]}")
        if fmt_errors:
            log.warning("Định dạng chưa đủ: " + "; ".join(fmt_errors))
        _goto(page, human, "A1")
        human.pause(2.5, 4.0)  # chờ Sheets lưu lên Drive

        sid = re.search(r"/spreadsheets/d/([^/]+)", page.evaluate("location.href")).group(1)
        url = f"https://docs.google.com/spreadsheets/d/{sid}/edit"
        log.info(f"Đã ghi Sheet '{title}' bằng cách {method}: {url}")
        return {"url": url, "verified": ok, "verify_note": why, "method": method, "format_errors": fmt_errors}
    finally:
        try:
            page.close()
        except Exception:
            pass


# ====================================================================== Cách B
def _write_api(cfg: dict, log, title: str, table: SheetTable) -> dict:
    """Google Sheets API qua gspread + service account."""
    try:
        import gspread
    except ImportError:
        raise SheetError("Cách B cần thư viện gspread: pip install gspread") from None
    sa = ROOT / cfg["sheets"]["service_account_file"]
    if not sa.exists():
        raise SheetError(f"Không thấy file service account: {sa}")
    gc = gspread.service_account(filename=str(sa))
    sh = gc.create(title)
    ws = sh.sheet1
    n = table.ncols
    values = [table.headers] + table.rows
    footer_at = None
    if table.footer_title:
        footer_at = len(values) + 2
        values += [[""] * n, [table.footer_title]] + [[lb, "", tx] for lb, tx in table.footer_rows]
    ws.update(values, "A1", value_input_option="RAW")  # RAW: ngày giữ nguyên là text
    ws.freeze(rows=1)
    ws.format("1:1", {"textFormat": {"bold": True}})
    if footer_at:
        ws.format(f"A{footer_at}:A{footer_at + len(table.footer_rows)}", {"textFormat": {"bold": True}})
    for c in table.wrap_cols:
        col = chr(ord("A") + c)
        ws.format(f"{col}:{col}", {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"})
    reqs = [{
        "updateDimensionProperties": {
            "range": {"sheetId": ws.id, "dimension": "COLUMNS",
                      "startIndex": ord(col) - 65, "endIndex": ord(col) - 64},
            "properties": {"pixelSize": int(w)}, "fields": "pixelSize"}}
        for col, w in (cfg["sheets"].get("column_widths") or {}).items()]
    if reqs:
        sh.batch_update({"requests": reqs})
    share = (cfg["sheets"].get("share_with") or "").strip()
    if share:
        sh.share(share, perm_type="user", role="writer")
    log.info(f"Đã ghi Sheet '{title}' qua API: {sh.url}")
    return {"url": sh.url, "verified": True, "verify_note": "", "method": "api", "format_errors": []}
