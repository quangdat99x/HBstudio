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
| Studio / DataBase (5004) | `DataBase\.venv` 3.12 | flask, requests | có | Gọi Whisper và yt-dlp **bằng Python khác** (mục 3), không cài vào `.venv` này |
| Creater Vid (5010) | `Creater Vid\.venv` 3.12 | flask, playwright (nối CDP vào GPM, không cần `playwright install`), telethon | có | Whisper lời dẫn (`voice-build.py`): cài đặt `whisper_python`. Tách nền / parallax / bản đồ (`cutout.py`, `parallax\`, `build_maps.py`): `bgremove\.venv`. Engine Remotion: `npm install`. Blender (tùy chọn, cách dựng Mô phỏng sự việc; `reconeconkit.py` chạy bằng Python của Blender, không cần pip): `config.blender_exe(cài đặt blender_exe)` tự tìm, thiếu thì chỉ cách dựng đó không chạy |
| bgremove | `bgremove\.venv` 3.12 | torch==2.11.0+cu128, torchvision==0.26.0+cu128 (`--extra-index-url …/whl/cu128`, ghim chặt để pip không kéo bản CPU), transformers<5, timm, kornia, einops (BiRefNet `trust_remote_code`), pymatting, scipy, numpy, opencv-python-headless, pillow; model BiRefNet + Depth-Anything trong `bgremove\hf` | có | Không phải server, Creater gọi |
| Video Watcher (5011) | Python của Tool Manager (hiện `C:\Python314`) | flask, pillow, yt-dlp[default], faster-whisper, av<19 (numpy: tùy chọn) | có | Dùng module `core` của Downloader; cài vào Python của Tool Manager |
| Lồng Tiếng / voice-dub (5013) | Python của Tool Manager | flask, numpy, faster-whisper, av<19 (chạy `whisper_worker.py` của Cutter bằng chính Python này) | có | ElevenLabs qua urllib, dịch qua Claude CLI; ffmpeg của Cutter |
| 4G Proxy / 4g-proxy (8686) | **Node.js** (`node` trên PATH hoặc `%ProgramFiles%\nodejs`), không dùng Python | chỉ module có sẵn của Node, không `npm install` | không cần | Cấu hình + token GPM ở `4g-proxy\data\` (không lên Git). Đóng Tool Manager proxy vẫn chạy, tắt bằng Stop |
| Canh Bản Quyền / copyright-guard (5015) | Python của Tool Manager | flask, requests, websockets>=13 (pywebview: tùy chọn, chỉ khi chạy riêng `pythonw app.py`) | có | Cần GPM Login đang mở (API cục bộ cổng 9495). Điều khiển YouTube Studio trong profile GPM qua cổng DevTools bằng chuột giả lập (`copyright_guard/cdp.py`, `human.py`). **Không dùng Playwright**: nó ép Studio sang nền sáng và làm trang tải lại. Cài đặt + token Telegram ở `config.local.json`, trạng thái ở `data/` (đều không lên Git) |
| GPM Bot / gpm-bot (8765) | Python của Tool Manager | playwright (nối CDP vào GPM, không cần `playwright install`), requests, PyYAML, flask, anthropic, openai, pywebview (gspread: tùy chọn, chỉ khi `sheets.mode: api`) | có | Tool Manager chạy `app.py --server --port 8765` (không qua `_tool_server.py`); nút Stop gọi `/api/stop` và chờ lượt chạy dừng để profile GPM được đóng. Cần GPM Login đang mở. Cài đặt ở `config/settings.yaml`, `config/service_account.json`; `cache/` (cache Chrome từng profile), `logs/`, `output/` ở lại máy (`gpm-bot/.gitignore`). Shortcut riêng `GPM Bot.lnk` do `Tao-shortcut.vbs` tạo trên từng máy |

Khi máy phụ kéo về một `requirements.txt` có thay đổi, Tool Manager tự `pip install` vào `.venv` của tool đó (hoặc
Python của Tool Manager nếu tool không có `.venv`). Từ 19/11/2026 mọi tool trong bảng đều có `requirements.txt`; tool mới
thì tạo file đó trước khi thêm thư viện (rule 3), vì tool **chưa có** `requirements.txt` không được tự cài gì và máy phụ
chắc chắn thiếu. Phiên bản ghi dạng `>=` theo bản đang chạy trên máy chính; chỗ dễ vỡ (torch CUDA của bgremove,
`av<19`, `numpy<2` của Podcast Zoom) thì ghim chặt kèm chú thích ngay trong file.

## 3. Việc chạy bằng Python riêng (dễ lỗi nhất)

Mọi chỗ này đi qua **[`_pyfind.py`](_pyfind.py)** ở gốc repo (từ 19/11/2026): `find(modules, prefer)` thử lần lượt từng
Python bằng cách **chạy thật `python -c "import <module>…"`** (subprocess, không hiện cửa sổ, có timeout) theo thứ tự
`prefer` (`.venv` của tool có thư viện) → `C:\Python314\python.exe` → mọi `%LOCALAPPDATA%\Python\pythoncore-3.*` (mới
nhất trước) → `python` trên PATH. Python đầu tiên import được đủ module thì dùng và **nhớ trong tiến trình**; không có
thì trả `None` và không nhớ (lần sau thử lại). `missing_message(modules, prefer)` cho thông báo lỗi nêu **module thiếu ở
từng Python đã thử**. Mỗi tool nạp nó theo đường dẫn `TOOLS_ROOT / "_pyfind.py"` (như `_data_root.py`). Chạy tay để
xem máy này chọn gì: `python _pyfind.py faster_whisper ctranslate2 av`.

| Việc | Code | Cần | Chọn Python hiện tại |
|---|---|---|---|
| Whisper của Studio | `DataBase/studio/pipeline/transcribe.py` | faster_whisper, ctranslate2, av (+ wheel nvidia-* cu12 cho GPU) | `config.cutter_python(PY_MODULES_WHISPER)` → `_pyfind.find`, `prefer` = `.venv` của Cutter rồi của Downloader; `None` thì báo `config.python_missing(...)` |
| Theo dõi kênh của Studio | `DataBase/studio/channel_watch.py` | yt_dlp | `config.cutter_python(PY_MODULES_YTDLP)`, như trên |
| Studio bật Downloader / Cutter | `DataBase/studio/pipeline/tools.py` | Downloader: flask, flask_socketio, yt_dlp. Cutter: flask, faster_whisper | `.venv` của tool nếu có, không thì `config.cutter_python(modules)` |
| Whisper của Creater Vid | `Creater Vid/creater/worker.py`, `health.py` | faster_whisper, ctranslate2, av, numpy | `config.whisper_python(cài đặt)`: cài đặt `whisper_python` nếu Python đó import được faster_whisper, không thì `_pyfind.whisper_python()`; mặc định cài đặt để trống (`creater/config.py`) |

Đây là chỗ máy phụ hay hỏng nhất: `C:\Python314` trên máy phụ có thể **không có** faster-whisper hay yt-dlp (mục 1),
trong khi pythoncore-3.14 hoặc `.venv` của Cutter / Downloader thì có; `_pyfind` bỏ qua Python thiếu module và lấy
cái có. Thêm việc mới cần chạy bằng Python khác: gọi `_pyfind.find(<module cần>, prefer=<.venv của tool>)`, không gọi
cứng đường dẫn; khi `None` thì báo lỗi bằng `missing_message` (rule 5).

## 4. Rule khi sửa code trên máy chính

1. **Không gọi cứng đường dẫn Python** (`C:\Python314\python.exe`, `pythoncore-…`) cho một việc cần thư viện. Dùng
   `.venv` của tool (`<tool>\.venv\Scripts\python.exe`, có kiểm tra tồn tại), `sys.executable` khi chính tool đó có
   thư viện, hoặc `_pyfind.find(<module>, prefer=<.venv của tool>)` để lấy Python import được module thật (mục 3).
   Đường dẫn `C:\Python314` chỉ còn một chỗ: danh sách thử của `_pyfind.py` (có `# may-phu-ok`).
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
- tay: trong thư mục Tool chạy `python _sync.py check` (file đang sửa) hoặc `python _sync.py check --staged`.

Một dòng cố ý giữ đường dẫn cứng làm **giá trị dự phòng** (đã có kiểm tra tồn tại / biến môi trường đè được) thì thêm
`# may-phu-ok` ở cuối dòng, kiểm tra sẽ bỏ qua dòng đó. Ngày 19/11/2026 các chỗ như vậy đang có:
- `C:\Python314`: `_pyfind.py` (một mục trong danh sách Python được thử; kiểm tra tồn tại rồi mới dùng).
- `C:\Users\nguye\...`: mặc định khi không đọc được `APPDATA` / `LOCALAPPDATA`, trong `DataBase/studio/config.py`.
- `E:\Tool\bgremove\hf`: dự phòng khi thiếu `BGREMOVE_HF`, trong `Creater Vid/engine/scripts/cutout.py`.
- Chuỗi thông báo trong `_sync.py`.

Trường hợp thật sự cần commit dù còn vi phạm: `git commit --no-verify` (chỉ khi đã hiểu máy phụ sẽ thiếu gì).

## 6. Máy phụ thiếu thư viện thì làm gì

- Không sửa code trên máy phụ: Tool Manager sẽ đưa code về đúng bản GitHub (file sửa được sao lưu vào
  `_sync_backup\`). Sửa trên máy chính.
- Tool thiếu module: tạo hoặc cài vào `.venv` của tool đó. Ví dụ Downloader và Cutter trên máy phụ:

      <pythoncore-3.14>\python.exe -m venv --system-site-packages "<Tool>\<tool>\.venv"
      "<Tool>\<tool>\.venv\Scripts\python.exe" -m pip install -r "<Tool>\<tool>\requirements.txt"

- Không `pip install --user` vào `C:\Python314` để sửa lỗi cho Studio: tiến trình của Tool Manager không thấy thư mục
  user.
