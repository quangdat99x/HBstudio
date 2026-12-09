# GPM Bot

Tool Python tự động hóa trên profile **GPM Login**, điều khiển trực tiếp qua remote debugging (Playwright), không cần GPM Automate. Có giao diện web chạy ngay trên máy.

Tác vụ có sẵn:

| Tác vụ | Việc làm |
|---|---|
| `news_digest` | Đọc tin Google News → tóm tắt bằng AI → ghi Google Sheet |
| `gmail_send` | Gửi thư tới địa chỉ ngẫu nhiên trong pool email |
| `gmail_check` | Đọc ngẫu nhiên thư chưa đọc từ pool, đánh sao và trả lời theo tỉ lệ |

## 1. Cài đặt (làm một lần trên mỗi máy)

1. Cài Python 3.10 trở lên.
2. Bấm đúp `Cai-dat.bat` (hoặc chạy `pip install -r requirements.txt`). Không cần tải trình duyệt của Playwright vì tool gắn vào trình duyệt của GPM Login.
3. Mở GPM Login và để nó chạy.

## 2. Mở tool

Bấm đúp shortcut **GPM Bot** trong thư mục tool (do `Cai-dat.bat` tạo ra). Tool mở trong cửa sổ riêng, không cần Chrome và không hiện cửa sổ cmd. Mở lần hai khi tool đang chạy thì cửa sổ đang mở được đưa lên trước.

**Ghim vào taskbar:** bấm chuột phải vào shortcut **GPM Bot** → *Show more options* → *Pin to taskbar*. Ghim shortcut chứ đừng ghim cửa sổ đang chạy, vì Windows sẽ ghim nhầm thành Python. Nếu chuyển thư mục tool sang chỗ khác, bấm đúp `Tao-shortcut.vbs` để tạo lại shortcut rồi ghim lại. Đóng cửa sổ là thoát tool; nếu đang chạy dở, tool dừng lượt chạy và tắt các profile trước khi thoát.

- **Tab Chạy**: tích chọn profile, chọn tác vụ, nhập tham số, bấm **Chạy**. Bảng Tiến độ cho biết từng profile đang ở bước nào. Nút **Dừng** cho mọi profile dừng ở bước gần nhất rồi tắt profile.
- **Chạy thử**: làm đủ các bước chuẩn bị nhưng không ghi, không gửi. Các tác vụ Gmail mặc định bật Chạy thử; bỏ tích thì tool hỏi lại trước khi chạy thật.
- **Tab Kết quả**: xem lại các lần đọc tin đã lưu, mở thư mục `output`.
- **Tab Cài đặt**: GPM Login, AI, pool email và mẫu thư, Telegram, thời gian đọc bài, nguồn paywall, cách ghi Sheet.

### AI

Mặc định tool dùng **Claude theo tài khoản đang đăng nhập** trên máy, không cần API key: nó gọi Claude Code CLI (bản đi kèm app Claude Desktop, hoặc lệnh `claude` nếu bạn cài riêng) ở chế độ chỉ sinh văn bản. Vào **Cài đặt → AI tóm tắt**, bấm **Kiểm tra AI** để xác nhận.

- Mỗi lần tóm tắt mất khoảng 5–8 giây và tính vào hạn mức gói Claude của bạn. Nhập `haiku` ở ô Model để tốn ít hạn mức hơn; để trống là model mặc định của tài khoản.
- Máy nào chưa có Claude Desktop/Claude Code hoặc chưa đăng nhập thì chọn **Anthropic API** hoặc **OpenAI** và nhập key.
- Không có AI nào dùng được thì tool vẫn chạy: tin tức dùng 600 ký tự đầu bài làm tóm tắt, thư dùng mẫu có sẵn.

### Gmail và pool email

Vào **Cài đặt → Gmail: pool địa chỉ**, dán danh sách email (mỗi dòng một địa chỉ). Mọi thao tác chỉ diễn ra giữa các địa chỉ trong pool:

- `gmail_send`: mỗi profile chọn ngẫu nhiên một địa chỉ trong pool (trừ chính nó) cho mỗi thư.
- `gmail_check`: chỉ xét thư **chưa đọc trong hộp thư đến do địa chỉ trong pool gửi**, chọn ngẫu nhiên, mở đọc, rồi đánh sao và trả lời theo tỉ lệ phần trăm bạn đặt.

Nội dung thư: AI viết mới mỗi lần nếu có key, không thì chọn ngẫu nhiên trong các mẫu ở **Gmail: mẫu nội dung**. Đổi cách này ở ô "Nội dung thư". Mỗi thao tác được ghi vào `output/<ngày>/gmail_log.csv`.

### Tự thay proxy chết (Webshare)

Vào **Cài đặt → Webshare**, dán API key, tích **Tự thay proxy**, Lưu rồi bấm **Kiểm tra Webshare** (chỉ đọc danh sách, không sửa profile). Khi chạy, tool thay proxy của profile nếu **tất cả** đúng:

1. GPM báo proxy lỗi 3 lần (hoặc trang đầu tiên không tải được), và tool thử trực tiếp 3 lần cũng hỏng.
2. Proxy mới sống, IP không đổi giữa các lần thử, và cùng nước với proxy cũ.
3. Không trùng tài khoản/phiên proxy và không trùng IP thoát với mọi profile khác trong GPM Login của máy này. Profile khác có proxy đang chết thì không biết IP thoát, chỉ so được tài khoản.

**Nút Gắn proxy** (dưới danh sách profile, tab Chạy): tích các profile rồi bấm, tool lấy proxy từ API Webshare và gắn cho từng profile theo đúng điều kiện 2 và 3 ở trên (không cần tích **Tự thay proxy**, chỉ cần API key). Profile chưa có proxy dùng Quốc gia trong Cài đặt và có nhãn "chưa proxy" trong danh sách. Profile đang có proxy thì tool hỏi: thay bằng proxy mới (giữ đúng nước cũ) hay giữ nguyên. Không gắn được khi đang có lượt chạy; bấm lại nút để dừng giữa chừng.

Mỗi profile đổi tối đa một lần mỗi lượt rồi chạy lại. Không đổi khi Chạy thử, khi profile đang được mở sẵn, hoặc profile không dùng proxy. Proxy cũ và mới được ghi vào `config/proxy_history.csv` để khôi phục (file có mật khẩu proxy). Các laptop khác có GPM riêng nên không so trùng được giữa các máy.

### Tiết kiệm data

Bật sẵn, tắt được ở **Cài đặt → Tiết kiệm data**:

- **Giữ cache Chrome:** GPM bỏ cache mỗi lần đóng profile nên Gmail phải tải lại khoảng 10 MB. Tool đặt cache ở `cache/<id profile>` (tối đa 150 MB mỗi profile); từ lần mở thứ hai Gmail chỉ tải khoảng 2 MB. Chỉ có tác dụng khi profile do tool mở.
- **Chặn ảnh, font, video, quảng cáo:** chỉ ở tab đọc báo, không áp dụng Gmail và Sheet.
- Tác vụ đọc thư chỉ tải Gmail một lần cho mọi thư.

### Telegram

1. Nhắn `@BotFather` trên Telegram, gõ `/newbot` để tạo bot và lấy **bot token**.
2. Vào **Cài đặt → Telegram**, dán token, tích **Bật**, bấm **Lưu cài đặt**.
3. Nhắn `/start` cho bot. Bot trả lại **chat ID** của bạn. Dán ID đó vào ô Chat ID, Lưu, rồi bấm **Kiểm tra Telegram**.

Công tắc **Nhận lệnh điều khiển**: chỉ bật khi bot dành riêng cho GPM Bot trên **một máy**. Bot dùng chung với tool khác (ví dụ Creater Vid) hoặc với GPM Bot ở máy khác thì tắt đi, chỉ gửi thông báo; nếu không các nơi sẽ giành tin của nhau.

Chỉ các chat ID đã khai mới ra lệnh được và mới nhận thông báo. Tool tự báo khi một lượt bắt đầu, khi từng profile xong hoặc lỗi, và tổng kết khi cả lượt xong.

| Lệnh | Tác dụng |
|---|---|
| `/status` | Lượt chạy hiện tại, từng profile đang ở đâu |
| `/tasks` | Danh sách tác vụ |
| `/run` | Chạy mọi dòng đang bật trong `jobs.csv` |
| `/run gmail_send` | Chạy tác vụ đó trên các profile trong `jobs.csv` |
| `/run gmail_send Famr1, MKP8` | Chạy trên các profile nêu tên, tham số mặc định |
| `/dryrun ...` | Như `/run` nhưng chạy thử |
| `/stop` | Dừng lượt đang chạy |

Tool phải đang mở thì mới nhận lệnh. Danh sách profile cho `/run` lấy từ nút **Lưu vào jobs.csv** ở tab Chạy. Lưu ý: `/run` với tác vụ Gmail là chạy thật.

## 3. Chạy bằng dòng lệnh (hàng loạt, hẹn giờ)

```
python run.py                 # chạy mọi dòng đang bật trong config/jobs.csv
python run.py --dry-run       # chạy thử, không ghi/gửi/đăng/xóa
python run.py --threads 3     # số profile chạy cùng lúc
python run.py --real          # cho phép tác vụ Gmail chạy thật (mặc định chúng tự chuyển sang chạy thử)
```

`config/jobs.csv` mở được bằng Excel. Tạo nhanh bằng nút **Lưu vào jobs.csv** trên giao diện, hoặc chép từ `config/jobs.example.csv`:

| profile | task | bat | tu_khoa | so_bai |
|---|---|---|---|---|
| tên hoặc id profile | news_digest | 1 = chạy, 0 = bỏ qua | Jensen Huang | 5 |

## 4. Cấu hình

Mọi cấu hình nằm ở `config/settings.yaml` (giao diện tự tạo khi bấm Lưu; mẫu ở `config/settings.example.yaml`). File này chứa API key nên đã nằm trong `.gitignore`. Chỉ cần ghi những mục khác mặc định; mặc định xem trong `gpm_bot/config.py`.

| Mục | Ý nghĩa |
|---|---|
| `gpm.api_url` | Local API của GPM Login. GPM Login Global mặc định `http://127.0.0.1:9495` |
| `gpm.keep_open_if_already_running` | Profile bạn đang mở tay thì chạy xong tool không tắt |
| `run.concurrency` | Số profile chạy cùng lúc (mặc định 2) |
| `human.read_seconds` | Thời gian ở lại mỗi bài, mặc định 10–20 giây |
| `ai.provider` | `claude_cli` (tài khoản đăng nhập), `anthropic`, `openai` hoặc `none` |
| `sheets.mode` | `browser` (Cách A) hoặc `api` (Cách B) |
| `news_digest.paywall_sources` | Nguồn bị bỏ qua |
| `gmail.pool` | Pool địa chỉ email |
| `gmail.content_mode` | `auto`, `template` hoặc `ai` |
| `telegram.*` | Bot token, chat ID được phép, kiểu thông báo |

## 5. Tác vụ đọc tin hoạt động thế nào

1. Gọi API GPM Login để mở profile, lấy địa chỉ remote debugging rồi gắn Playwright vào **context có sẵn** (giữ nguyên cookie và đăng nhập).
2. Luôn mở **tab mới** cho tác vụ, xong thì đóng tab đó. Không đụng tab đang mở của profile.
3. Vào Google News, lấy danh sách bài, bỏ nguồn paywall và bài trùng tiêu đề.
4. Mở từng bài bằng link `news.google.com/read/...`, ở lại 10–20 giây, cuộn 4 lần rồi mới lấy nội dung. Log ghi số giây thực tế của từng bài.
5. Trong lúc trình duyệt đọc bài kế tiếp, AI tóm tắt bài vừa đọc ở luồng nền. Cuối cùng AI viết phần TỔNG HỢP.
6. Tạo Google Sheet tên `dd-mm-yyyy` trong Drive của profile, dán bảng, đọc lại `A1:F3` để kiểm tra, freeze dòng 1 và chỉnh độ rộng cột.
7. Lưu bản sao `output/<ngày>/news_digest_<profile>_<giờ>.csv`, tắt profile.

Một bài lỗi thì bỏ qua và lấy bài khác. Một profile lỗi thì ghi log rồi chạy tiếp profile khác. Profile luôn được stop, kể cả khi lỗi.

### Cách ghi Sheet

**Cách A (`browser`, mặc định)**: file nằm đúng tài khoản Google của profile. Bảng được dán bằng một sự kiện `paste` mang sẵn HTML bắn thẳng vào trang, **không dùng clipboard của Windows**, nên nhiều profile chạy song song không tranh clipboard. Nếu Sheets không nhận, tool tự chuyển sang gõ từng ô.

**Cách B (`api`)**: Google Sheets API. Cần `pip install gspread` và file service account đặt ở `config/service_account.json`. File nằm trong Drive của service account; điền `sheets.share_with` để share lại cho email của profile. Cách B chưa được chạy thử trên máy thật.

## 6. Thêm tác vụ mới

Tạo một file trong `tasks/` có biến `TASK` (xem `tasks/gmail_send.py` làm mẫu thật). Giao diện và `run.py` tự nhận, không cần sửa chỗ nào khác.

```python
from . import Param, TaskContext, TaskSpec

def run(ctx: TaskContext) -> dict:
    page = ctx.context.new_page()          # luôn mở tab mới
    try:
        ctx.progress("Mở Gmail", 0, 1)
        page.goto("https://mail.google.com")
        ctx.human.pause(2, 4)              # mọi độ trễ lấy từ ctx.human
        if ctx.dry_run:
            ctx.log.info("Chạy thử: không gửi")
        else:
            ...                            # thao tác có hậu quả thật
        return {"rows": 1, "wanted": 1}
    finally:
        page.close()

TASK = TaskSpec(
    name="gmail_send", label="Gửi Gmail", description="...",
    params=[Param("nguoi_nhan", "Người nhận"), Param("so_thu", "Số thư", "int", 1, min=1, max=20)],
    run=run,
    side_effect="gửi email thật",
    default_dry_run=True,                  # tác vụ nguy hiểm: mặc định chạy thử, hỏi lại trước khi chạy thật
)
```

`ctx` cung cấp: `context` (trình duyệt của profile), `human` (delay, cuộn, gõ chậm), `cfg`, `log`, `params`, `dry_run`, `profile`, `out_dir`, `progress(bước, xong, tổng)`.

## 7. Thư mục

```
gpm_bot/     lõi: gpm_api, browser, human, ai, sheets, gmail, telegram, runner, webui, logger, config
tasks/       mỗi file một tác vụ
config/      settings.yaml, jobs.csv
output/      kết quả theo ngày
cache/       cache Chrome của từng profile (xóa được khi tool tắt)
logs/        log theo ngày
app.py       mở giao diện (shortcut GPM Bot gọi file này bằng pythonw)
run.py       chạy hàng loạt bằng dòng lệnh
```

## 8. Lưu ý

- Profile chưa đăng nhập Google thì bước ghi Sheet báo lỗi rõ ràng; phần đọc bài vẫn lưu ra CSV khi chạy thử.
- Gmail: tool không phụ thuộc ngôn ngữ tài khoản (đã đối chiếu tiếng Việt và tiếng Anh). Nếu Google đổi giao diện, sửa ở `gpm_bot/gmail.py` và `gpm_bot/sheets.py`.
- Giao diện chỉ mở cho chính máy đang chạy (`127.0.0.1`). Mỗi laptop chạy tool riêng với GPM Login của máy đó.
- Lệnh menu của Sheets được gọi bằng tên tiếng Anh; tool mở Sheet với `hl=en`, nhưng mới thử trên tài khoản tiếng Anh. Tài khoản tiếng Việt có thể thiếu freeze và độ rộng cột.
