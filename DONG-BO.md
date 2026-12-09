# Đồng bộ bộ tool giữa các máy

Code của bộ tool (thư mục Tool, ổ nào cũng được) nằm trong một repo GitHub private (remote `origin`, nhánh `main`). Chỉ có code đi qua Git:
database (`studio.db`, `creater.db`), `.venv`, model Whisper/AI, ffmpeg, log, `work/`, `output/` và file bí mật
(`.env`, `cookies.txt`, `proxies.txt`) ở lại từng máy (xem `.gitignore`). Vì vậy mỗi máy có dữ liệu, kho highlight và
cài đặt (vd `media_root`) riêng.

## Thư mục data: chỗ để khác nhau, format giống nhau
Mỗi máy chọn một thư mục data (Tool Manager → **📁 Thư mục data**, lưu trong `data_root.local.json`, không lên Git).
Bên trong luôn cùng một format trên mọi máy:

```
<thư mục data>\YouTube\Full\              video tập đầy đủ + <tên video>.transcript.json
<thư mục data>\YouTube\Full\<MÃ - Show>\  như trên, chia theo show (vd `WHYFILES - The Why Files`, `JRE - Joe Rogan Experience`)
<thư mục data>\YouTube\Cutlists\          cutlist_<TẬP>.json
<thư mục data>\YouTube\Cutlists\_highlight_usage.json   số lần mỗi đoạn đã dùng trong video tổng hợp (Studio)
<thư mục data>\YouTube\Output\Clips\<tập>\    clip, bản zoom, nối hook, phim tài liệu, thumbnail, _studio.json
<thư mục data>\YouTube\Output\Tong-hop\        video tổng hợp (parts\ = file trung gian lúc ghép)
<thư mục data>\VideoLab\creater-projects\<dự án>\   dự án Creater Vid (có project.json)
```

**Data gốc và video tạo ra tách riêng.** `Full\` + `Cutlists\` là data gốc: video tập và kết quả chọn nội dung, luôn
giữ (sổ đếm số lần dùng highlight `_highlight_usage.json` cũng nằm ở `Cutlists\`, nên xoá video tổng hợp không mất số đếm). `Output\` là mọi video tool tạo ra (cắt, zoom, nối hook, phim tài liệu, tổng hợp): xoá lúc nào cũng được vì
làm lại được từ data gốc. Pipeline **không tự cắt clip** nữa: chạy xong chọn nội dung là dừng (transcript → chọn
nội dung → kho highlight). Cần đoạn nào thì vào trang tập bấm **✂ Cắt đoạn này** (hoặc tick nhiều đoạn → ✂ Cắt đoạn
đã chọn): Video Cutter cắt đúng đoạn đó (kèm hook) từ video Full vào `Output\Clips\<tập>\`. Bấm 🔍 Zoom ở đoạn chưa
cắt thì tool tự cắt trước rồi zoom. Máy còn dùng bố cục cũ (`YouTube\Clips`, `YouTube\Tong-hop`): Studio tự chuyển
vào `Output\` và sửa đường dẫn trong database ở lần khởi động đầu tiên sau khi lấy code mới.

Chuyển data sang máy kia: chép đúng thư mục con sang thư mục data của máy kia (ví dụ chép
`D:\DATA TOOL\YouTube\Output\Clips\Joe Rogan Experience #2562 - …` vào `<data máy kia>\YouTube\Output\Clips\`).
Không cần bấm gì:
- **Studio** (mỗi phút, chờ chép xong): nạp cutlist, transcript và thư mục clip vào Kho highlight. File `_studio.json`
  trong thư mục clip mang theo những thứ chỉ database biết: Title / metadata đã viết, các bản thumbnail, trạng thái
  từng đoạn, phần phân tích, cả show podcast nếu máy kia chưa có. Gộp kiểu cộng dồn: máy nhận giữ nguyên cái nó đã có,
  thêm cái còn thiếu. Chép ngược lại cũng được.
- **Video tải bằng phần mềm khác**: thả vào đúng thư mục show trong `Full\` (vd `Full\WHYFILES - The Why Files\`).
  Studio tự nhận là tập mới của show đó (tên file kiểu gì cũng được, tự đánh số tập tiếp theo nếu tên không có số) và
  chạy pipeline sau khi file chép xong khoảng 30 giây. Thư mục show tự được tạo khi Studio chạy; thêm show mới ở
  Cài đặt thì thư mục của nó có ở lần khởi động Studio tiếp theo. Video thả thẳng vào `Full\` vẫn chạy như cũ nếu tên
  file khớp mẫu tên của một show.
- Video thả vào `Full\` mà có sẵn transcript bên cạnh thì **chỉ được index**, không chạy Whisper / Claude (không tốn
  tiền). Muốn chọn đoạn thì bấm Chạy ở trang tập.
- **Creater Vid**: thư mục dự án chép vào `creater-projects\` tự thành dự án (tiêu đề, cài đặt, trạng thái các bước
  lấy từ `project.json`). Lịch sử chat với Claude của dự án ở lại máy cũ.
- Đổi ổ / chuyển thư mục data: chép hoặc chuyển cả thư mục, chọn lại ở Tool Manager. Đường dẫn trong database tự trỏ
  sang chỗ mới lúc tool khởi động.
- Muốn nạp ngay không chờ: Studio, gửi `POST /api/portable` (hoặc nhờ Claude "index data chép vào Studio").

## Danh sách show đi theo code
Danh sách show podcast (trang Cài đặt của Studio) nằm trong file `DataBase\studio\shows.json` và đi qua Git:
- **Máy chính**: thêm / sửa / xoá show ở Cài đặt → Studio tự ghi lại `shows.json` → bấm Đồng bộ là lên GitHub.
- **Máy phụ**: bấm **⬇ Lấy code máy chính** là xong. Studio đang chạy tự nhận file mới trong vòng 15 giây (không cần
  khởi động lại): show thiếu được thêm, show đã có lấy đúng cài đặt của máy chính; show chỉ máy phụ có thì giữ nguyên,
  show máy chính đã xoá thì không tự xoá (có thể còn tập). Trang Hàng đợi chỉ cần dán link và chọn show.
- Sửa show trên máy phụ không có tác dụng lâu: lần `shows.json` thay đổi tiếp theo sẽ ghi đè lại. Sửa trên máy chính.

## Cài đặt riêng từng máy
- Có thư mục data thì `media_root` (Studio) và `projects_root` (Creater Vid) đi theo nó, trang Cài đặt chỉ hiện để xem.
  Máy chưa chọn thư mục data thì vẫn dùng đường dẫn trong Cài đặt như cũ.
- File cài đặt chung (`cpu_budget.json`, `voice-dub/settings.json`, `news-digest/config.json`) chỉ là mặc định.
  Máy nào cần khác thì tạo `<tên>.local.json` cạnh nó, chỉ ghi các khoá muốn đổi (vd `cpu_budget.local.json`:
  `{"render_concurrency": 6}`). File `.local.json` không lên GitHub. voice-dub tự ghi giọng đã chọn vào đó.
- Video / âm thanh (`*.mp4`, `*.wav`, `*.mp3`...) không bao giờ đi qua Git; file mới trên 50 MB bị nút Đồng bộ bỏ qua.

## Máy chính / máy phụ
Chỉ **máy chính** (tên máy ghi trong `_sync_main.json`, hiện là `KINGOFPENTACLES`) được commit và đẩy code lên GitHub.
Mọi máy khác là **máy phụ**: chỉ lấy code của máy chính về, không bao giờ đẩy ngược lên, nên không còn xung đột.
- Trên máy phụ, Tool Manager tự khoá Git của máy đó: `git commit` bị hook chặn, `git push` trỏ vào địa chỉ giả nên
  không đi đâu được (kể cả Claude hay người gõ lệnh tay trên máy phụ).
- Muốn sửa tool thì sửa trên máy chính. Lỡ sửa trên máy phụ: bấm **⬇ Lấy code máy chính**, các file sửa được sao lưu
  vào `<Tool>\_sync_backup\<thời gian>-may-phu\` rồi bỏ, code về đúng bản GitHub. Cần giữ thì chép file sao lưu sang
  máy chính, sửa ở đó rồi đồng bộ.
- Đổi máy chính: trên máy chính hiện tại sửa `main_machine` trong `_sync_main.json` thành tên máy mới (`COMPUTERNAME`),
  bấm Đồng bộ, rồi mở lại Tool Manager ở hai máy.

## Dùng hằng ngày
- Máy chính: sửa code (tự sửa, hoặc nhờ Claude sửa) rồi bấm **🔄 Đồng bộ code (máy chính)**: commit thay đổi → đẩy
  lên GitHub.
- Máy phụ: mở Tool Manager là tự kéo bản mới (khi máy đó không có sửa dở dang); 15 phút kiểm tra lại một lần. Hoặc bấm
  **⬇ Lấy code máy chính**. Tool đang chạy mà có code mới thì tự khởi động lại. Có `requirements.txt` mới thì tự
  `pip install` vào đúng venv của tool.
- Đổi `run.pyw` / `_sync.py` thì đóng và mở lại Tool Manager để dùng bản mới.

## Chuyển thư mục Tool sang ổ khác
Đóng Tool Manager và mọi tool, chuyển cả thư mục, rồi bấm đúp `_setup\sau-khi-chuyen-thu-muc.bat`: sửa PATH ffmpeg và
shortcut Tool Manager (taskbar, Start menu). Liên kết `film\node_modules` của dự án Creater tự nối lại khi chạy bước
dựng phim tiếp theo. Các `.venv` vẫn chạy; riêng `pip.exe` trong đó nhớ chỗ cũ, dùng `python -m pip`.

## Nối một máy vào repo (một lần)
1. Cài Git nếu chưa có: `_setup\cai-git.bat`.
2. Máy đã có bộ tool chép từ trước: chép `_setup\noi-github.bat` + `noi-github.ps1` vào `<Tool>\_setup\`, bấm đúp
   `noi-github.bat`, dán link repo. Script sao lưu mọi file code khác bản GitHub vào `_sync_backup\<thời gian>\`,
   chuyển lịch sử Git cũ của DataBase / Creater Vid sang `.git-cu\`, rồi lấy đúng bản GitHub. Dữ liệu không bị đụng.
3. Máy mới tinh: `git clone <link> <thư mục Tool>`, chạy `_setup\cai-dat.bat`, tạo `.venv` cho từng tool từ
   `requirements.txt`, `npm install` trong `Creater Vid\engine`, chép ffmpeg và model (`video-cutter-portable\whisper_models`,
   `podcast-zoom-tool\models\whisper`, `bgremove\hf`) từ máy cũ, tạo lại `.env` / `cookies.txt` / `proxies.txt`.
4. Mở Tool Manager, bấm **📁 Thư mục data**, chọn thư mục data của máy đó (tool tự tạo `YouTube\…` và
   `VideoLab\creater-projects` bên trong).

Lần đầu đẩy hoặc kéo, Git mở trình duyệt để đăng nhập GitHub (Git Credential Manager), sau đó nhớ luôn.
Lịch sử Git cũ của DataBase và Creater Vid được giữ trong repo dưới `refs/archive/*`.
