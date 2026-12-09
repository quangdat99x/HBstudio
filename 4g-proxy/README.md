# 4G Proxy Manager

Biến dongle 4G thành proxy cho các profile GPMLogin, đổi IP bằng một nút bấm.

## Cách dùng

1. Bấm đúp **4G Proxy Manager.vbs**. Tool chạy ngầm (không có cửa sổ đen) và mở giao diện trong một cửa sổ riêng.
   - Đóng cửa sổ giao diện thì proxy **vẫn chạy**. Bấm vào biểu tượng **4G** ở khay hệ thống (góc phải thanh taskbar) để mở lại.
   - Muốn tắt hẳn: chuột phải vào biểu tượng 4G → **Thoát**.
2. Cắm dongle → bấm **Thêm** ở khung "Phát hiện dongle mới". Tool tự nhận loại dongle.
3. Dán **token GPMLogin** (GPMLogin → cài đặt MCP/API) vào ô "Kết nối GPMLogin" — chỉ làm một lần.
4. Tick chọn profile → **Gán vào dongle**. Proxy cũ của profile được lưu lại; bấm **Gỡ 4G** là trả về như cũ.
5. **Đổi IP ngay** trên thẻ dongle, hoặc **Mở với IP mới** ngay trên dòng profile.

## Tool tự lo những gì

- **Mỗi profile một cổng riêng** (`127.0.0.1:40000`, `40001`…) để biết profile nào đang chạy, dùng bao nhiêu data.
- **Không lộ IP thật**: mọi kết nối và cả DNS đều bị ép đi qua dongle. Dongle rớt mạng thì proxy báo lỗi chứ không rơi về Wi-Fi.
- **Đổi IP thông minh**: ngắt kết nối cũ → reset dongle → chờ lên mạng → kiểm tra IP. Nếu nhà mạng cấp lại IP cũ hoặc IP vừa dùng gần đây thì tự thử lại, mỗi lần tắt sóng lâu hơn. Có giãn cách tối thiểu giữa hai lần đổi để tránh bị khóa SIM.
- **Tự đổi IP theo lịch**, có tùy chọn chỉ đổi khi không profile nào đang chạy.
- Trong lúc đang đổi IP, kết nối mới được giữ chờ chứ không báo lỗi.
- Nhắc và sửa giúp khi Windows lấy 4G làm mạng chính cho cả máy (tốn data).

## Lưu ý

- Một dongle = một IP tại một thời điểm. Các profile chung dongle sẽ chung IP; muốn nhiều IP cùng lúc thì cắm thêm dongle (tool hỗ trợ nhiều dongle, tự chia đều).
- Profile đang mở phải đóng/mở lại mới nhận proxy mới.
- Loại dongle hỗ trợ: HiMI 4G UFI (192.168.100.1), Huawei HiLink, ZTE/UFI goform, modem cổng COM (lệnh AT), tắt/bật card mạng, URL reset tùy chỉnh.
- Cấu hình (kèm token GPM và proxy cũ của profile) lưu ở `data/config.json` trên máy này — đừng chia sẻ file đó.

## Cấu trúc

- `4G Proxy Manager.vbs` + `src/launcher.ps1` — chạy ẩn, mở cửa sổ giao diện, biểu tượng khay hệ thống
- `server.js` — web server + API điều khiển
- `src/proxy.js` — proxy HTTP/HTTPS ép đi qua dongle
- `src/dongle.js` — kiểm tra IP, đổi IP, lịch tự đổi
- `src/drivers.js` — cách reset từng loại dongle
- `src/gpm.js` — kết nối GPMLogin
- `public/index.html` — giao diện
