# Bộ tool — quy tắc khi sửa code bộ tool

Code đi qua Git tới các máy khác; Python, `.venv`, model, ffmpeg thì không. Mọi thay đổi phải chạy được trên máy phụ.
Đọc [THU-VIEN.md](THU-VIEN.md) trước khi sửa chỗ gọi subprocess Python hoặc thêm thư viện; [DONG-BO.md](DONG-BO.md)
cho máy chính / máy phụ và thư mục data.

- Không gọi cứng đường dẫn Python, ổ đĩa, thư mục user. Dùng `BASE_DIR` / `TOOLS_ROOT`, `.venv` của tool có kiểm tra
  tồn tại, `_data_root.py`, biến môi trường. Giá trị dự phòng cố ý thì ghi `# may-phu-ok` cuối dòng.
- Thêm thư viện cho một tool: ghi `requirements.txt` của tool đó trong cùng commit (tool chưa có thì tạo) và sửa
  bảng mục 2 của THU-VIEN.md. Thư viện tùy chọn: import trong `try/except ImportError`, vẫn chạy khi thiếu.
- Trước khi commit: `python _sync.py check --staged` phải báo OK (hook `pre-commit` trên máy chính cũng chạy nó).
  Không dùng `--no-verify` trừ khi người dùng yêu cầu.
- Chỉ máy chính (`_sync_main.json`, hiện là KINGOFPENTACLES) commit và đẩy code. Không `pip install --user`.
- File thử nghiệm để trong `_claude_tmp/` (đã có trong `.gitignore`) và xóa sau khi xong.
