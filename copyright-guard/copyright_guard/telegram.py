"""Gửi thông báo qua Telegram Bot API."""
import html

import requests

MAX_LEN = 3900


def esc(text):
    return html.escape(str(text or ""), quote=False)


def _chunks(text):
    """Cắt theo dòng để không vượt giới hạn 4096 ký tự của Telegram."""
    buf = ""
    for line in text.split("\n"):
        if len(buf) + len(line) + 1 > MAX_LEN and buf:
            yield buf
            buf = ""
        buf += (("\n" if buf else "") + line[:MAX_LEN])
    if buf:
        yield buf


def send(cfg, text):
    """Trả về (ok, thông báo lỗi). Không ném exception để không làm hỏng vòng theo dõi."""
    tg = (cfg or {}).get("telegram") or {}
    token, chat_id = (tg.get("bot_token") or "").strip(), str(tg.get("chat_id") or "").strip()
    if not token or not chat_id:
        return False, "Chưa điền bot token hoặc chat ID."
    for part in _chunks(text):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": part, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
                timeout=20,
            )
            data = r.json()
        except requests.RequestException as e:
            return False, f"Không gọi được Telegram: {type(e).__name__}"
        except ValueError:
            return False, "Telegram trả về dữ liệu không hợp lệ."
        if not data.get("ok"):
            return False, data.get("description") or "Telegram từ chối tin nhắn."
    return True, ""
