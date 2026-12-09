"""Gửi Gmail tới địa chỉ ngẫu nhiên trong pool."""
from __future__ import annotations

from gpm_bot import gmail
from gpm_bot.ai import Summarizer, one_line
from gpm_bot.browser import close_quietly
from gpm_bot.human import Cancelled
from gpm_bot.webshare import ProxySlow

from . import Param, TaskContext, TaskSpec


def run(ctx: TaskContext) -> dict:
    cfg, log, human = ctx.cfg, ctx.log, ctx.human
    want = ctx.params["so_thu"]
    pool = gmail.pool_of(cfg)
    if not pool:
        raise RuntimeError("Pool email đang trống. Nhập danh sách địa chỉ ở tab Cài đặt")
    ai = Summarizer(cfg)
    ctx.progress("Mở Gmail", 0, want)
    page, me = gmail.open_gmail(ctx.context, human, log)
    sent = 0
    last_error = ""
    only_slow = True  # mọi lần lỗi đều do Gmail tải chậm, chưa bấm gửi thư nào
    try:
        targets = pool if cfg["gmail"].get("allow_self") else [a for a in pool if a != me]
        if not targets:
            raise RuntimeError("Pool chỉ có địa chỉ của chính profile này, không còn ai để gửi")
        for i in range(want):
            human.check()
            to = human.rng.choice(targets)
            subject, body = gmail.compose_mail(cfg, ai, human, log)
            ctx.progress(f"Soạn thư {i + 1}/{want} gửi {to}", i, want)
            try:
                gmail.send_mail(page, human, to, subject, body, ctx.dry_run)
            except Cancelled:
                raise
            except Exception as e:
                only_slow = only_slow and isinstance(e, gmail.GmailSlow)
                msg = last_error = one_line(str(e))[:220]
                log.warning(f"Gửi tới {to} lỗi: {msg}")
                gmail.log_activity(ctx.out_dir, ctx.profile["name"], "gửi", to, subject, f"lỗi: {msg}")
                continue
            sent += 1
            log.info(("Chạy thử, đã soạn rồi hủy nháp: " if ctx.dry_run else "Đã gửi: ") + f"{to} | {subject}")
            gmail.log_activity(ctx.out_dir, ctx.profile["name"], "gửi", to, subject,
                               "chạy thử" if ctx.dry_run else "đã gửi")
            if i < want - 1:
                human.pause(8, 20)
    finally:
        close_quietly(page)
    if not sent:
        if only_slow and not ctx.dry_run:  # chưa gửi được gì: đổi proxy rồi chạy lại là an toàn
            raise ProxySlow(f"Proxy quá chậm, không gửi được thư nào: {last_error}")
        raise RuntimeError(f"Không gửi được thư nào: {last_error}")
    verb = "soạn thử" if ctx.dry_run else "gửi"
    return {"sent": sent, "wanted": want, "summary": f"Đã {verb} {sent}/{want} thư"}


TASK = TaskSpec(
    name="gmail_send",
    label="Gmail: gửi thư trong pool",
    description="Mỗi profile gửi thư tới địa chỉ chọn ngẫu nhiên trong pool email (trừ chính nó). "
                "Nội dung do AI viết hoặc lấy ngẫu nhiên từ mẫu trong Cài đặt.",
    params=[Param("so_thu", "Số thư mỗi profile", "int", 1, min=1, max=5)],
    run=run,
    side_effect="gửi email thật",
    default_dry_run=True,
    precheck=gmail.precheck,
)
