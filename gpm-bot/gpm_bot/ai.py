"""Tóm tắt bằng AI. Provider cấu hình được: anthropic (API key) | claude_cli (tài khoản Claude
đang đăng nhập, không cần key) | openai | none.

Retry: cả hai SDK tự thử lại 2 lần khi lỗi mạng, 429 hoặc 5xx (max_retries=2).
Hết lượt thì ném AiError, nơi gọi sẽ dùng fallback (600 ký tự đầu bài).
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import tempfile
import time

# ----- Prompt (sửa ở đây) -----
SUMMARY_PROMPT = (
    "Tóm tắt bài báo sau bằng tiếng Việt trong 3–4 câu, viết thành MỘT đoạn duy nhất, "
    "không xuống dòng, không tab, không gạch đầu dòng. Chỉ trả về đoạn tóm tắt. "
    "Viết bằng lời của bạn, không chép nguyên câu của bài."
)

SYNTHESIS_PROMPT = (
    "Dưới đây là tóm tắt các bài báo về chủ đề \"{keyword}\", kèm ngày đăng và nguồn. "
    "Hãy viết phần tổng hợp bằng tiếng Việt, gồm ĐÚNG 3 dòng, mỗi dòng bắt đầu bằng nhãn cho sẵn, "
    "không thêm dòng nào khác, không dùng markdown:\n"
    "DIEN_BIEN: các diễn biến chính theo thứ tự thời gian, dạng `dd/mm: ... -> dd/mm: ...`\n"
    "TAC_DONG: các tác động đáng chú ý, ngăn cách bằng dấu `;`\n"
    "THEO_DOI: những điều cần theo dõi tiếp, ngăn cách bằng dấu `;`\n\n"
    "Các bài:\n{articles}"
)

FALLBACK_NOTE = "chưa tóm tắt"

# Model Claude hỗ trợ tham số `fallbacks` phía máy chủ (tự chuyển model khi bị từ chối).
_FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")
# Model đời cũ không nhận tham số effort.
_NO_EFFORT = re.compile(r"claude-(3|haiku-4-5|sonnet-4-5|sonnet-4-0|opus-4-0|opus-4-1)")


CLI_SYSTEM_PROMPT = ("You are a text-generation component inside an automation tool. "
                     "Return only the requested text, with no preamble, no questions and no markdown.")


class AiError(RuntimeError):
    pass


def find_claude_cli(configured: str = "") -> str:
    """Tìm Claude Code CLI: đường dẫn trong settings -> lệnh `claude` trên PATH -> các chỗ cài quen thuộc
    -> bản đi kèm app Claude Desktop (thư mục đổi theo phiên bản nên lấy bản mới nhất)."""
    if configured and os.path.isfile(configured):
        return configured
    found = shutil.which("claude")
    if found:
        return found
    home, local, roaming = os.path.expanduser("~"), os.environ.get("LOCALAPPDATA", ""), os.environ.get("APPDATA", "")
    for p in (os.path.join(home, ".local", "bin", "claude.exe"), os.path.join(roaming, "npm", "claude.cmd")):
        if os.path.isfile(p):
            return p
    bundled = glob.glob(os.path.join(local, "Claude-Data", "claude_*", "claude-code", "*", "*", "claude.exe"))
    return max(bundled, key=os.path.getmtime) if bundled else ""


def one_line(text: str) -> str:
    """Thay mọi whitespace (xuống dòng, tab, nhiều dấu cách) bằng một dấu cách."""
    return re.sub(r"\s+", " ", text or "").strip()


def fallback_summary(text: str) -> str:
    return one_line(text)[:600] + "..."


class Summarizer:
    def __init__(self, cfg: dict):
        ai = cfg.get("ai", {})
        self.provider = (ai.get("provider") or "none").lower()
        self.model = ""
        self.client = None
        self.reason = ""
        try:
            if self.provider == "anthropic":
                import anthropic
                key = ai["anthropic"].get("api_key") or os.environ.get("ANTHROPIC_API_KEY", "")
                if not key:
                    self.reason = "chưa nhập API key Anthropic"
                    return
                self.model = ai["anthropic"]["model"]
                self.client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=120)
            elif self.provider == "openai":
                import openai
                key = ai["openai"].get("api_key") or os.environ.get("OPENAI_API_KEY", "")
                if not key:
                    self.reason = "chưa nhập API key OpenAI"
                    return
                self.model = ai["openai"]["model"]
                self.client = openai.OpenAI(api_key=key, max_retries=2, timeout=120)
            elif self.provider == "claude_cli":
                conf = ai.get("claude_cli") or {}
                exe = find_claude_cli(conf.get("path", ""))
                if not exe:
                    self.reason = "không tìm thấy Claude Code CLI (cần cài app Claude Desktop hoặc Claude Code)"
                    return
                self.model = (conf.get("model") or "").strip()
                self.client = exe  # đường dẫn tới claude.exe
            else:
                self.reason = "AI đang tắt (provider = none)"
        except ImportError as e:
            self.reason = f"thiếu thư viện: {e.name}"

    @property
    def enabled(self) -> bool:
        return self.client is not None

    # ----- gọi model -----
    def _ask(self, prompt: str) -> str:
        if not self.enabled:
            raise AiError(self.reason)
        text = one_line(self._dispatch(prompt))
        if not text:
            raise AiError("AI trả về rỗng")
        return text

    def _dispatch(self, prompt: str) -> str:
        if self.provider == "anthropic":
            return self._ask_anthropic(prompt)
        if self.provider == "claude_cli":
            return self._ask_cli(prompt)
        return self._ask_openai(prompt)

    def _ask_cli(self, prompt: str) -> str:
        """Gọi Claude Code CLI ở chế độ in kết quả (-p). Dùng tài khoản Claude đang đăng nhập, không cần API key.

        Tắt hết công cụ và MCP để CLI chỉ sinh văn bản; không lưu phiên; chạy ở thư mục tạm
        để không nạp cấu hình dự án. Thử lại tối đa 2 lần khi lỗi.
        """
        cmd = [self.client, "-p", "--output-format", "text", "--tools", "", "--strict-mcp-config",
               "--no-session-persistence", "--system-prompt", CLI_SYSTEM_PROMPT]
        if self.model:
            cmd += ["--model", self.model]
        # Không thừa hưởng biến môi trường của một phiên Claude khác (nếu tool được mở từ trong đó)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("CLAUDE", "ANTHROPIC", "MCP_"))}
        last = ""
        for attempt in range(3):
            if attempt:
                time.sleep(3 * attempt)
            try:
                r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=240, env=env, cwd=tempfile.gettempdir(),
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired:
                last = "quá 240 giây không trả lời"
                continue
            except OSError as e:
                raise AiError(f"Không chạy được Claude CLI: {e}") from e
            out = (r.stdout or "").strip()
            if r.returncode == 0 and out:
                return out
            last = one_line(r.stderr or out)[:200] or f"mã lỗi {r.returncode}"
            if re.search(r"log ?in|logged|auth|credential|model", last, re.I):
                break  # chưa đăng nhập hoặc sai tên model: thử lại cũng vô ích
        raise AiError(f"Claude CLI lỗi: {last}")

    def _ask_anthropic(self, prompt: str) -> str:
        import anthropic
        kwargs: dict = dict(
            model=self.model,
            max_tokens=16000,
            messages=[{"role": "user", "content": prompt}],
        )
        if not _NO_EFFORT.search(self.model):
            kwargs["output_config"] = {"effort": "low"}  # tóm tắt là việc đơn giản
        try:
            if self.model in _FALLBACK_MODELS:
                resp = self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except anthropic.AuthenticationError as e:
            raise AiError("API key Anthropic không hợp lệ") from e
        except anthropic.NotFoundError as e:
            raise AiError(f"Không tìm thấy model '{self.model}'") from e
        except anthropic.RateLimitError as e:
            raise AiError("Anthropic: bị giới hạn tần suất (đã thử lại 2 lần)") from e
        except anthropic.APIStatusError as e:
            raise AiError(f"Anthropic lỗi {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise AiError("Anthropic: lỗi mạng (đã thử lại 2 lần)") from e
        if resp.stop_reason == "refusal":
            raise AiError("AI từ chối tóm tắt nội dung này")
        return "".join(b.text for b in resp.content if b.type == "text")

    def _ask_openai(self, prompt: str) -> str:
        import openai
        try:
            resp = self.client.chat.completions.create(
                model=self.model, messages=[{"role": "user", "content": prompt}])
        except openai.AuthenticationError as e:
            raise AiError("API key OpenAI không hợp lệ") from e
        except openai.NotFoundError as e:
            raise AiError(f"Không tìm thấy model '{self.model}'") from e
        except openai.RateLimitError as e:
            raise AiError("OpenAI: bị giới hạn tần suất (đã thử lại 2 lần)") from e
        except openai.APIStatusError as e:
            raise AiError(f"OpenAI lỗi {e.status_code}") from e
        except openai.APIConnectionError as e:
            raise AiError("OpenAI: lỗi mạng (đã thử lại 2 lần)") from e
        return resp.choices[0].message.content or ""

    # ----- nghiệp vụ -----
    def summarize(self, title: str, text: str) -> str:
        return self._ask(f"{SUMMARY_PROMPT}\n\nTiêu đề: {title}\n\nNội dung:\n{text}")

    def synthesize(self, keyword: str, rows: list[dict]) -> dict:
        articles = "\n".join(
            f"- [{r['date']}] {r['source']}: {r['title']}. {r['summary']}" for r in rows)
        raw = self.client and self._ask_raw(SYNTHESIS_PROMPT.format(keyword=keyword, articles=articles))
        out = {}
        for key, label in (("dien_bien", "DIEN_BIEN"), ("tac_dong", "TAC_DONG"), ("theo_doi", "THEO_DOI")):
            m = re.search(rf"{label}\s*:\s*(.+)", raw or "")
            out[key] = one_line(m.group(1)) if m else ""
        if not any(out.values()):
            raise AiError("AI trả về phần tổng hợp sai định dạng")
        return out

    def ask_raw(self, prompt: str) -> str:
        """Hỏi tự do, giữ nguyên xuống dòng (dùng cho việc viết thư)."""
        text = self._ask_raw(prompt)
        if not text:
            raise AiError("AI trả về rỗng")
        return text

    def _ask_raw(self, prompt: str) -> str:
        """Như _ask nhưng giữ nguyên xuống dòng (phần tổng hợp cần 3 dòng)."""
        if not self.enabled:
            raise AiError(self.reason)
        return self._dispatch(prompt).strip()

    def ping(self) -> str:
        return self._ask("Trả lời đúng một từ: OK")
