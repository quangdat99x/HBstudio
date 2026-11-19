# Python và thư viện của bộ tool: rule trước khi đẩy code

Mọi máy kéo cùng một code từ GitHub, nhưng **Python và thư viện không đi theo Git**: `.venv`, model, ffmpeg ở lại từng
máy (xem `.gitignore`). Mỗi máy lại cài Python ở chỗ khác nhau. Code chỉ chạy được ở mọi máy khi nó **không giả định
thư viện nằm ở đâu**. File này ghi mỗi tool chạy bằng Python nào, cần thư viện gì, và rule phải giữ khi sửa code trên
máy chính. Rule được kiểm tra tự động trước mỗi lần commit / Đồng bộ (mục 5).

Liên quan: [DONG-BO.md](DONG-BO.md) (máy chính / máy phụ), [_sync.py](_sync.py) (đồng bộ và kiểm tra rule).

## 1. Các Python trên một máy

| Python | Chỗ | Ghi chú |
|---|---|---|
| Python 3.14 "chính" | `C:\Python314` (do `_setup\cai-dat.bat` cài) | Máy chính: có đủ thư viện. **Máy phụ: `Lib\site-packages` không ghi được nếu không có quyền Admin**, nên `pip install` lặng lẽ rơi vào thư mục user (`%APPDATA%\Python\Python314`). Tiến trình do Tool Manager / Studio bật **không thấy** thư mục user đó. |
| pythoncore-3.14 | `%LOCALAPPDATA%\Python\pythoncore-3.14-64` (Python Install Manager, `py` / `pyw.exe`) | Có thể là Python đang chạy Tool Manager (`run.pyw`). Máy phụ: có đủ flask, yt-dlp, faster-whisper, CUDA. |
| Python 3.12 (`C:\Python312` hoặc pythoncore-3.12) | | Chỉ để tạo các `.venv` 3.12. |

**Tool Manager** (`run.pyw`) chạy bằng Python nào mở nó (`sys.executable`). Nó bật mỗi tool bằng
`<tool>\.venv\Scripts\python.exe` nếu có, nếu không thì bằng chính Python của nó.

## 2. Từng tool

| Tool (cổng) | Chạy bằng | Thư viện cần | `requirements.txt` | Ghi chú |
|---|---|---|---|---|
| Youtube Dowloader (5001) | `.venv` nếu có, nếu không thì Python của Tool Manager / Studio | flask, flask-socketio, yt-dlp[default], yt-dlp-ejs, pywebview | có | Máy phụ: `.venv` 3.14 `--system-site-packages` trên pythoncore-3.14. Cần Node.js hoặc Deno cho yt-dlp. |
| Video Cutter (5002) | như trên | flask, pywebview, faster-whisper, av<19 (torch: tùy chọn, chỉ để dò GPU) | có | Cũng là nơi chứa `whisper_worker.py` + `ffmpeg\` |
| Podcast Zoom (5003) | `.venv` **Python 3.12** (bắt buộc) | flask, opencv-python, mediapipe, numpy<2, pywebview | có | Python 3.14 lỗi "connection" |
| Studio / DataBase (5004) | `DataBase\.venv` 3.12 | flask, ... | **chưa có** | Gọi Whisper và yt-dlp **bằng Python khác** (mục 3) |
| Creater Vid (5010) | `Creater Vid\.venv` 3.12 | | **chưa có** | Whisper lời dẫn: cài đặt `whisper_python`. Tách nền / parallax: `bgremove\.venv` |
| bgremove | `bgremove\.venv` 3.12 | torch (CUDA), transformers, pymatting, BiRefNet trong `bgremove\hf` | **chưa có** | Không phải server, Creater gọi |
| Video Watcher (5011), Lồng Tiếng (5013) | Python của Tool Manager | | **chưa có** | Video Watcher dùng module `core` của Downloader |

Khi máy phụ kéo về một `requirements.txt` có thay đổi, Tool Manager tự `pip install` vào `.venv` của tool đó (hoặc
Python của Tool Manager nếu tool không có `.venv`). Tool **chưa có** `requirements.txt` thì không được tự cài gì: thêm
thư viện cho các tool đó là máy phụ chắc chắn thiếu, phải tạo `requirements.txt` cho tool trước (rule 3).

## 3. Việc chạy bằng Python riêng (dễ lỗi nhất)

| Việc | Code | Cần | Chọn Python hiện tại |
|---|---|---|---|
| Whisper của Studio | `DataBase/studio/pipeline/transcribe.py` | faster_whisper, ctranslate2, av (+ wheel nvidia-* cu12 cho GPU) | `config.PY_CUTTER` = `C:\Python314\python.exe`, không có thì `python` trên PATH |
| Theo dõi kênh của Studio | `DataBase/studio/channel_watch.py` | yt_dlp | như trên |
| Studio bật Downloader / Cutter | `DataBase/studio/pipeline/tools.py` | flask (+ flask_socketio, yt_dlp) | `config.PY_CUTTER` |
| Whisper của Creater Vid | `Creater Vid/creater/worker.py`, `health.py` | faster_whisper, ctranslate2, av, numpy | cài đặt `whisper_python`, mặc định `C:\Python314\python.exe` (`creater/config.py`) |

Đây là chỗ máy phụ hay hỏng nhất: `C:\Python314` trên máy phụ có thể **không có** faster-whisper hay yt-dlp (mục 1),
trong khi pythoncore-3.14 hoặc `.venv` của Cutter / Downloader thì có. Hướng sửa (chưa làm, việc riêng): một module
`_pyfind.py` ở gốc repo chọn Python bằng cách **chạy thật `import <module>`** theo thứ tự `.venv` của tool →
`C:\Python314` → `pythoncore-3.*` → `python` trên PATH, nhớ kết quả; `config.PY_CUTTER` và `whisper_python` đi qua đó.
Cho tới khi có, **không thêm chỗ gọi cứng mới**.

## 4. Rule khi sửa code trên máy chính

1. **Không gọi cứng đường dẫn Python** (`C:\Python314\python.exe`, `pythoncore-…`) cho một việc cần thư viện. Dùng
   `.venv` của tool (`<tool>\.venv\Scripts\python.exe`, có kiểm tra tồn tại), `sys.executable` khi chính tool đó có
   thư viện, hoặc dò Python import được module (mục 3). Hai chỗ cũ còn gọi cứng (`PY_CUTTER`, `whisper_python`) đã có
   phương án dự phòng, giữ nguyên tới khi sửa chung.
2. **Không gọi cứng ổ đĩa / thư mục user** (`E:\Tool`, `K:\…`, `C:\Users\<tên>`). Dùng `TOOLS_ROOT` / `BASE_DIR`
   (đường dẫn tương đối theo file), `_data_root.py` cho thư mục data, và `os.environ["APPDATA"/"LOCALAPPDATA"]`.
3. **Thêm thư viện mới cho một tool:** ghi vào `requirements.txt` của tool đó trong cùng commit (tool chưa có thì tạo,
   ghi đủ các thư viện tool đang dùng), và sửa bảng ở mục 2. Máy phụ không tự có thư viện mới: nó chỉ cài từ
   `requirements.txt` vừa kéo về. Thư viện **tùy chọn** thì import trong `try/except ImportError` và code vẫn chạy
   được khi thiếu.
4. **Không thêm `.venv`, model, ffmpeg, `*.local.json` vào Git.** Mỗi máy tự có.
5. **Thông báo lỗi phải đúng:** khi bắt `ImportError`, ghi tên module thật bị thiếu (`e.name`) và Python đang chạy
   (`sys.executable`). Ví dụ `whisper_worker.py` báo "Chưa cài faster-whisper" cho mọi ImportError, nên khó dò.
6. **Sửa chỗ gọi subprocess Python** thì chạy thử bằng chính app (bấm trong Studio / Creater), không chỉ chạy từ
   terminal: terminal và Tool Manager có thể thấy thư viện khác nhau.

## 5. Kiểm tra tự động trước khi đẩy code

`_sync.py` kiểm tra các dòng **mới thêm** trong file `.py` sắp commit, theo rule 1, 2 và 3:
- đường dẫn cứng dạng `X:\Python…`, `X:\Tool…`, `X:\Users…` (rule 1, 2);
- `import` một thư viện ngoài mà tool đó chưa dùng ở đâu và chưa ghi trong `requirements.txt` của tool (rule 3).
  Import nằm trong `try:` được coi là tùy chọn, không báo.

Chạy ở ba chỗ, cùng một code:
- nút **🔄 Đồng bộ code (máy chính)** trong Tool Manager: có vi phạm thì không commit, không đẩy, báo lỗi ở dòng
  trạng thái Git;
- `git commit` trên máy chính (hook `pre-commit` do `_sync.py` tự cài, kể cả Claude commit từ terminal);
- tay: trong `C:\Tool` chạy `python _sync.py check` (file đang sửa) hoặc `python _sync.py check --staged`.

Một dòng cố ý giữ đường dẫn cứng làm **giá trị dự phòng** (đã có kiểm tra tồn tại / biến môi trường đè được) thì thêm
`# may-phu-ok` ở cuối dòng, kiểm tra sẽ bỏ qua dòng đó. Ngày 19/11/2026 các chỗ như vậy đang có:
- `C:\Python314`: `DataBase/studio/config.py` (`PY_CUTTER`) và `Creater Vid/creater/config.py` (`whisper_python`).
- `C:\Users\nguye\...`: mặc định khi không đọc được `APPDATA` / `LOCALAPPDATA`, trong `DataBase/studio/config.py`.
- `E:\Tool\bgremove\hf`: dự phòng khi thiếu `BGREMOVE_HF`, trong `Creater Vid/engine/scripts/cutout.py`.
- Chuỗi thông báo trong `_sync.py`.

Trường hợp thật sự cần commit dù còn vi phạm: `git commit --no-verify` (chỉ khi đã hiểu máy phụ sẽ thiếu gì).

## 6. Máy phụ thiếu thư viện thì làm gì

- Không sửa code trên máy phụ: Tool Manager sẽ đưa code về đúng bản GitHub (file sửa được sao lưu vào
  `_sync_backup\`). Sửa trên máy chính.
- Tool thiếu module: tạo hoặc cài vào `.venv` của tool đó. Ví dụ Downloader và Cutter trên máy phụ:

      <pythoncore-3.14>\python.exe -m venv --system-site-packages "C:\Tool\<tool>\.venv"
      "C:\Tool\<tool>\.venv\Scripts\python.exe" -m pip install -r "C:\Tool\<tool>\requirements.txt"

- Không `pip install --user` vào `C:\Python314` để sửa lỗi cho Studio: tiến trình của Tool Manager không thấy thư mục
  user.
