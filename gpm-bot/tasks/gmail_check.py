"""Đọc thư chưa đọc từ các địa chỉ trong pool, ngẫu nhiên đánh sao và trả lời."""
from __future__ import annotations

from gpm_bot import gmail
from gpm_bot.ai import Summarizer, one_line
from gpm_bot.browser import close_quietly
from gpm_bot.human import Cancelled

from . import Param, TaskContext, TaskSpec


def run(ctx: TaskContext) -> dict:
    cfg, log, human = ctx.cfg, ctx.log, ctx.human
    want, p_star, p_reply = ctx.params["so_thu"], ctx.params["danh_sao"], ctx.params["tra_loi"]
    pool = gmail.pool_of(cfg)
    if not pool:
        raise RuntimeError("Pool email đang trống. Nhập danh sách địa chỉ ở tab Cài đặt")
    ai = Summarizer(cfg)
    name = ctx.profile["name"]
    ctx.progress("Mở Gmail", 0, want)
    search = gmail.unread_hash(pool)
    page, me = gmail.open_gmail(ctx.context, human, log, search)  # vào thẳng trang tìm kiếm: chỉ tải Gmail một lần
    read = starred = replied = 0
    try:
        senders = pool if cfg["gmail"].get("allow_self") else [a for a in pool if a != me]
        if not senders:
            raise RuntimeError("Pool chỉ có địa chỉ của chính profile này")
        ctx.progress("Tìm thư chưa đọc", 0, want)
        unread = gmail.list_unread(page, human, senders)
        log.info(f"Có {len(unread)} thư chưa đọc từ các địa chỉ trong pool")
        if ctx.dry_run:
            for r in unread[:10]:
                log.info(f"Chạy thử, thư chưa đọc: {r['sender']} | {r['subject'][:70]}")
            return {"read": 0, "wanted": want,
                    "summary": f"Chạy thử: thấy {len(unread)} thư chưa đọc từ pool, không mở thư nào"}
        picked = human.rng.sample(unread, min(want, len(unread)))
        for i, row in enumerate(picked):
            human.check()
            ctx.progress(f"Đọc thư {i + 1}/{want} của {row['sender']}", i, want)
            try:
                if i:
                    gmail.back_to_list(page, human, search, row["thread"])
                gmail.open_thread(page, human, row)
                read += 1
                done = ["đã đọc"]
                if human.chance(p_star) and gmail.star_open_thread(page, human):
                    starred += 1
                    done.append("đánh sao")
                if human.chance(p_reply):
                    gmail.reply_open_thread(page, human, gmail.compose_reply(cfg, ai, human, log, row["subject"]))
                    replied += 1
                    done.append("trả lời")
            except Cancelled:
                raise
            except Exception as e:
                msg = one_line(str(e))[:220]
                log.warning(f"Xử lý thư của {row['sender']} lỗi: {msg}")
                gmail.log_activity(ctx.out_dir, name, "đọc", row["sender"], row["subject"], f"lỗi: {msg}")
                continue
            log.info(f"{row['sender']} | {row['subject'][:60]} | {', '.join(done)}")
            gmail.log_activity(ctx.out_dir, name, "đọc", row["sender"], row["subject"], ", ".join(done))
            human.pause(3, 8)
    finally:
        close_quietly(page)
    summary = (f"Đọc {read} thư, đánh sao {starred}, trả lời {replied}" if read
               else "Không có thư chưa đọc nào từ pool")
    return {"read": read, "starred": starred, "replied": replied, "wanted": want, "summary": summary}


TASK = TaskSpec(
    name="gmail_check",
    label="Gmail: đọc thư chưa đọc, đánh sao, trả lời",
    description="Chọn ngẫu nhiên thư chưa đọc do các địa chỉ trong pool gửi tới, mở đọc, "
                "rồi đánh dấu sao và trả lời theo tỉ lệ bạn đặt.",
    params=[
        Param("so_thu", "Số thư đọc tối đa", "int", 2, min=1, max=10),
        Param("danh_sao", "Tỉ lệ đánh sao (%)", "int", 50, min=0, max=100),
        Param("tra_loi", "Tỉ lệ trả lời (%)", "int", 50, min=0, max=100),
    ],
    run=run,
    side_effect="mở thư (thành đã đọc), đánh sao và gửi thư trả lời thật",
    default_dry_run=True,
    precheck=gmail.precheck,
)
