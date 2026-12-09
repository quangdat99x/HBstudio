"""Tác vụ mẫu: đọc tin Google News -> tóm tắt bằng AI -> ghi Google Sheet."""
from __future__ import annotations

import csv
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import quote_plus, urlparse

from gpm_bot.ai import FALLBACK_NOTE, AiError, Summarizer, fallback_summary, one_line
from gpm_bot.browser import close_quietly
from gpm_bot.human import Cancelled
from gpm_bot.saver import Blocker
from gpm_bot.webshare import ProxyDead, ProxySlow
from gpm_bot.sheets import SheetTable, write_table

from . import Param, TaskContext, TaskSpec

SEARCH_URL = "https://news.google.com/search?q={q}&hl=en-US&gl=US&ceid=US:en"
HEADERS = ["STT", "Ngày đăng", "Nguồn", "Tiêu đề bài", "Tóm tắt nội dung", "Link"]

# Tên miền của các nguồn paywall quen thuộc, để chặn cả khi tên nguồn trên Google News viết khác.
PAYWALL_DOMAINS = {
    "wsj": "wsj.com", "the wall street journal": "wsj.com", "financial times": "ft.com",
    "the economist": "economist.com", "the new york times": "nytimes.com", "bloomberg": "bloomberg.com",
}

LIST_JS = r"""() => {
  const seen = new Set(), out = [];
  for (const a of document.querySelectorAll('a[href*="/read/"]')) {
    const title = (a.innerText || '').trim();
    if (!title || seen.has(a.href)) continue;
    seen.add(a.href);
    let el = a, time = null;
    for (let i = 0; i < 6 && el.parentElement && !time; i++) { el = el.parentElement; time = el.querySelector('time'); }
    const lines = time ? (el.innerText || '').split('\n').map(s => s.trim()).filter(Boolean) : [];
    out.push({href: a.href, title, datetime: time ? (time.getAttribute('datetime') || '') : '', source: lines[0] || ''});
  }
  return out;
}"""

CONTENT_JS = r"""(maxChars) => {
  const seen = new Set(), parts = [];
  for (const p of document.querySelectorAll('article p, main p, [class*=article] p, [class*=story] p')) {
    const t = (p.innerText || '').replace(/\s+/g, ' ').trim();
    if (t.length > 60 && !seen.has(t)) { seen.add(t); parts.push(t); }
  }
  let text = parts.join(' ');
  if (text.length < 200) text = (document.body.innerText || '').replace(/\s+/g, ' ').trim();
  return text.slice(0, maxChars);
}"""


class ArticleError(RuntimeError):
    pass


def _fmt_date(iso: str) -> str:
    """datetime của thẻ <time> (ISO, UTC) -> dd/mm/yyyy theo giờ máy."""
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%d/%m/%Y")
    except (ValueError, AttributeError):
        return ""


def _tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 2}


def _is_paywall(source: str, url: str, blocked: list[str]) -> bool:
    src = source.lower().strip()
    host = urlparse(url).netloc.lower() if url else ""
    for name in blocked:
        n = name.lower().strip()
        if n and (n == src or n in src):
            return True
        dom = PAYWALL_DOMAINS.get(n)
        if dom and host.endswith(dom):
            return True
    return False


def pick_candidates(items: list[dict], cfg: dict, log) -> list[dict]:
    """Lọc paywall và bài trùng tiêu đề; giữ nguyên thứ tự của Google News."""
    nd = cfg["news_digest"]
    out, kept_tokens = [], []
    for it in items:
        if _is_paywall(it["source"], "", nd["paywall_sources"]):
            log.info(f"Bỏ qua (paywall): {it['source']} | {it['title'][:70]}")
            continue
        tk = _tokens(it["title"])
        if nd.get("dedupe_similar_titles") and any(
                tk and len(tk & k) / len(tk | k) >= 0.6 for k in kept_tokens):
            log.info(f"Bỏ qua (trùng chủ đề): {it['source']} | {it['title'][:70]}")
            continue
        kept_tokens.append(tk)
        out.append(it)
    return out


def _href(page) -> str:
    """URL thật của trang. Không dùng page.url: khi gắn qua CDP vào profile GPM, giá trị này có lúc
    không cập nhật sau redirect bằng JavaScript của Google News."""
    try:
        return page.evaluate("location.href")
    except Exception:
        return page.url


def _wait_left_google(page, ctx: TaskContext, timeout: float = 35) -> None:
    """Chờ Google News redirect sang trang gốc của bài."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        href = _href(page)
        if "google.com/sorry" in href:
            raise ArticleError("Google yêu cầu xác minh (captcha)")
        if href.startswith("http") and "news.google.com" not in href and "consent.google" not in href:
            return
        ctx.human.sleep(0.5)
    raise ArticleError("Google News không chuyển sang trang gốc")


def _read_article(page, art: dict, ctx: TaskContext, saver: Blocker) -> dict:
    """Mở bài bằng link news.google.com/read/... (Google tự redirect), đọc như người rồi lấy nội dung."""
    saver.goto(page, art["href"], 45000)
    _wait_left_google(page, ctx)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=20000)
    except Exception:
        pass
    if _is_paywall("", _href(page), ctx.cfg["news_digest"]["paywall_sources"]):
        raise ArticleError("trang gốc thuộc nguồn paywall")
    dwell = ctx.human.read_article(page)  # BẮT BUỘC: 10–20 giây có cuộn, trước khi lấy nội dung
    text = page.evaluate(CONTENT_JS, int(ctx.cfg["news_digest"]["max_chars"]))
    url = _href(page)  # URL gốc sau redirect, không phải link Google News
    ctx.log.info(f"Đã đọc {dwell:.1f}s, lấy {len(text)} ký tự: {urlparse(url).netloc}")
    if len(text) < 200:
        raise ArticleError("nội dung quá ngắn (có thể bị chặn hoặc paywall)")
    return {"text": text, "url": url, "dwell": round(dwell, 1)}


def _back_to_list(page, search_url: str, ctx: TaskContext, saver: Blocker) -> None:
    try:
        page.go_back(wait_until="domcontentloaded", timeout=20000)
    except Cancelled:
        raise
    except Exception:
        pass
    if "news.google.com/search" not in _href(page):  # go_back rơi vào trang trung gian thì vào lại danh sách
        saver.goto(page, search_url, 45000)
    ctx.human.pause(*ctx.cfg["human"]["between_articles"])


def _timeline(rows: list[dict]) -> str:
    def key(r):
        try:
            return datetime.strptime(r["date"], "%d/%m/%Y")
        except ValueError:
            return datetime.max
    return " -> ".join(f"{r['date'][:5]}: {r['title']}" for r in sorted(rows, key=key))


def _save_local(ctx: TaskContext, keyword: str, rows: list[dict], synth: dict, sheet: dict | None) -> str:
    """Lưu bản sao CSV (mở bằng Excel) và JSON (cho tab Kết quả của giao diện)."""
    ctx.out_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w\-]+", "_", ctx.profile["name"]).strip("_") or ctx.profile["id"][:8]
    base = ctx.out_dir / f"news_digest_{safe}_{datetime.now():%H%M%S}"
    with open(f"{base}.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(HEADERS + ["Ghi chú"])
        for i, r in enumerate(rows, 1):
            w.writerow([i, r["date"], r["source"], r["title"], r["summary"], r["url"], r["note"]])
        w.writerow([])
        w.writerow(["TỔNG HỢP"])
        w.writerow(["Diễn biến", synth["dien_bien"]])
        w.writerow(["Tác động", synth["tac_dong"]])
        w.writerow(["Cần theo dõi", synth["theo_doi"]])
    with open(f"{base}.json", "w", encoding="utf-8") as f:
        json.dump({
            "task": "news_digest", "profile": ctx.profile["name"], "keyword": keyword,
            "finished_at": datetime.now().isoformat(timespec="seconds"), "dry_run": ctx.dry_run,
            "sheet": sheet, "rows": rows, "synthesis": synth,
        }, f, ensure_ascii=False, indent=2)
    return f"{base}.csv"


def run(ctx: TaskContext) -> dict:
    cfg, log, human = ctx.cfg, ctx.log, ctx.human
    keyword, want = ctx.params["tu_khoa"], ctx.params["so_bai"]
    search_url = SEARCH_URL.format(q=quote_plus(keyword))
    ai = Summarizer(cfg)
    if not ai.enabled:
        log.warning(f"Không dùng AI ({ai.reason}): cột tóm tắt sẽ là 600 ký tự đầu bài")
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ai")
    page = ctx.context.new_page()  # tab riêng của tác vụ; không đụng tab có sẵn của profile
    rows: list[dict] = []
    try:
        # --- 1. danh sách bài ---
        ctx.progress("Mở Google News", 0, want)
        saver = Blocker(page, cfg, log)
        try:
            saver.goto(page, search_url, 60000)
        except Exception as e:
            if "net::ERR_" in str(e) and "ERR_BLOCKED_BY" not in str(e):
                raise ProxyDead("Không tải được Google News qua proxy của profile") from None
            if "Timeout" in str(e):
                raise ProxySlow("Google News tải quá chậm qua proxy của profile") from None
            raise
        try:
            page.wait_for_selector('a[href*="/read/"]', timeout=30000)
        except Exception:
            raise RuntimeError(f"Google News không trả về bài nào cho '{keyword}' (đang ở {page.url[:80]})") from None
        human.glance(page)
        items = page.evaluate(LIST_JS)
        for it in items:
            it["date"] = _fmt_date(it["datetime"])
        cands = pick_candidates(items, cfg, log)
        log.info(f"Google News: {len(items)} bài, còn {len(cands)} bài sau khi lọc; cần {want}")

        # --- 2. đọc từng bài; AI tóm tắt chạy nền trong lúc trình duyệt đọc bài kế tiếp ---
        for art in cands:
            if len(rows) >= want:
                break
            human.check()
            ctx.progress(f"Đọc bài {len(rows) + 1}/{want}: {art['source']}", len(rows), want)
            log.info(f"Mở bài: {art['source']} | {art['title'][:80]}")
            try:
                got = _read_article(page, art, ctx, saver)
            except Cancelled:
                raise
            except Exception as e:
                log.warning(f"Bỏ bài này ({str(e).splitlines()[0][:120]}), thử bài khác")
                _back_to_list(page, search_url, ctx, saver)
                continue
            row = {"date": art["date"], "source": art["source"], "title": one_line(art["title"]),
                   "url": got["url"], "dwell": got["dwell"], "text": got["text"], "summary": "", "note": ""}
            row["_future"] = pool.submit(ai.summarize, row["title"], row["text"]) if ai.enabled else None
            rows.append(row)
            _back_to_list(page, search_url, ctx, saver)
        if not rows:
            raise RuntimeError("Không đọc được bài nào")
        if len(rows) < want:
            log.warning(f"Chỉ đọc được {len(rows)}/{want} bài")
    finally:
        close_quietly(page)
        if not rows:
            pool.shutdown(wait=False, cancel_futures=True)

    try:
        # --- 3. gom kết quả tóm tắt ---
        ctx.progress("Chờ AI tóm tắt", len(rows), want)
        for r in rows:
            fut, text = r.pop("_future"), r.pop("text")
            try:
                if fut is None:
                    raise AiError(ai.reason)
                r["summary"] = fut.result(timeout=400)
            except Exception as e:
                if fut is not None:
                    log.warning(f"AI lỗi ở bài '{r['title'][:50]}': {e}")
                r["summary"], r["note"] = fallback_summary(text), FALLBACK_NOTE
        # --- 4. tổng hợp ---
        synth = {"dien_bien": _timeline(rows), "tac_dong": "", "theo_doi": ""}
        if ai.enabled and any(not r["note"] for r in rows):
            ctx.progress("AI viết phần tổng hợp", len(rows), want)
            try:
                synth = ai.synthesize(keyword, rows)
            except Exception as e:
                log.warning(f"AI lỗi ở phần tổng hợp: {e}")
        for k in ("tac_dong", "theo_doi"):
            synth[k] = synth[k] or "(chưa tổng hợp: không có AI)"
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # --- 5. ghi Google Sheet ---
    sheet = None
    if ctx.dry_run:
        log.info("Chạy thử: bỏ qua bước ghi Google Sheet")
    else:
        ctx.progress("Ghi Google Sheet", len(rows), want)
        has_note = any(r["note"] for r in rows)
        table = SheetTable(
            headers=HEADERS + (["Ghi chú"] if has_note else []),
            rows=[[str(i), r["date"], r["source"], r["title"], r["summary"], r["url"]]
                  + ([r["note"]] if has_note else []) for i, r in enumerate(rows, 1)],
            text_cols={1}, wrap_cols={2, 3, 4, 5}, link_cols={5},
            footer_title="TỔNG HỢP",
            footer_rows=[("Diễn biến", synth["dien_bien"]), ("Tác động", synth["tac_dong"]),
                         ("Cần theo dõi", synth["theo_doi"])],
        )
        t0 = time.monotonic()
        sheet = write_table(cfg["sheets"]["mode"], context=ctx.context, human=human, cfg=cfg, log=log,
                            title=datetime.now().strftime("%d-%m-%Y"), table=table)
        log.info(f"Ghi Sheet mất {time.monotonic() - t0:.0f}s")

    csv_path = _save_local(ctx, keyword, rows, synth, sheet)
    log.info(f"Đã lưu {csv_path}")
    return {
        "rows": len(rows), "wanted": want, "csv": csv_path,
        "summary": f"{len(rows)}/{want} bài" + (", đã ghi Sheet" if sheet else ", chạy thử không ghi Sheet"),
        "sheet_url": sheet["url"] if sheet else "",
        "sheet_verified": sheet["verified"] if sheet else None,
        "unsummarized": sum(1 for r in rows if r["note"]),
        "min_dwell": min(r["dwell"] for r in rows),
    }


TASK = TaskSpec(
    name="news_digest",
    label="Đọc tin Google News → tóm tắt → Google Sheet",
    description="Tìm tin theo từ khóa, đọc từng bài như người thật (10–20 giây, có cuộn), "
                "tóm tắt tiếng Việt bằng AI rồi ghi ra Google Sheet đặt tên theo ngày.",
    params=[
        Param("tu_khoa", "Từ khóa", "text", "Jensen Huang"),
        Param("so_bai", "Số bài", "int", 5, min=1, max=20),
    ],
    run=run,
    side_effect="tạo một Google Sheet mới trong Drive của profile",
)
