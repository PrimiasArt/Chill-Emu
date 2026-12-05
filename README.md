# ⚡ Chill Emu — Trình giả lập Android chơi Game PC siêu nhẹ

**Chill Emu** là bộ giao diện và điều khiển chơi game Android cá nhân trên Windows (phong cách BlueStacks nhưng **0 quảng cáo, 0 bloatware, tắt là sạch 100% tiến trình ngầm**), kết hợp trực tiếp với nhân ảo hóa phần cứng **WHPX + GPU Host (OpenGL/Vulkan)** và giao thức **gRPC Multi-Touch độ trễ < 2ms**.

---

## 🚀 Cài đặt & Khởi động nhanh

### Yêu cầu hệ thống
- Windows 10/11 (đã bật Windows Hypervisor Platform / Hyper-V)
- Python 3.10+
- Android SDK (có sẵn `emulator`, `platform-tools`, và ít nhất 1 `system-images` Google Play `x86_64`)

### Cài đặt thư viện
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

### Khởi chạy
- **Chạy trực tiếp bản `.exe` (khuyên dùng):** Nhấn đúp **`dist\ChillEmu\ChillEmu.exe`** (hoặc shortcut **`Chill Emu.lnk`** / **`run_chill_emu.bat`** ở thư mục gốc).
- **Đóng gói lại file `.exe` từ mã nguồn:**
  ```powershell
  .\.venv\Scripts\pip install pyinstaller
  .\.venv\Scripts\python.exe build_exe.py            # Bản thư mục khởi động tức thì -> dist\ChillEmu\ChillEmu.exe
  .\.venv\Scripts\python.exe build_exe.py --onefile  # Bản 1 file duy nhất -> dist\ChillEmu.exe
  ```
- Hoặc chạy trực tiếp bằng Python:
  ```powershell
  .\.venv\Scripts\python.exe main.py
  ```
- Mở thêm cửa sổ treo nhiều tài khoản độc lập (Multi-Instance):
  ```powershell
  .\dist\ChillEmu\ChillEmu.exe --avd ChillEmu_2 --autostart
  ```

---

## 🎮 Tính năng nổi bật

1. **Tự động xoay Màn Dọc (`9:16`) & Màn Ngang (`16:9`) theo từng Game:**
   - Tự động phát hiện hướng màn hình mà tựa game yêu cầu (`Portrait` hay `Landscape`), điều khiển cảm biến gRPC thời gian thực và tự động thu gọn cửa sổ thành khung điện thoại dọc (`9:16`) hoặc mở rộng thành màn hình chơi game ngang (`16:9`) không viền đen, không tai thỏ.
   - Hỗ trợ nút **`🔄`** lật nhanh Dọc / Ngang hoặc khóa hướng cố định ngay trên thanh tiêu đề.

2. **Đăng nhập Google & Tải Game trên Play Store mượt mà:**
   - Tích hợp sẵn **Google Play Store** chính chủ.
   - **Smart Keymap Bypass:** Khi đang ở Google Play Store, trang đăng nhập Google, màn hình chính hoặc khi bàn phím ảo/ô nhập văn bản (`IME` / `TextViewFocus` / WebView) xuất hiện, Chill Emu **tự động tạm ngắt gán phím `WASD`** để bạn gõ Email, ký tự `@`, chữ hoa và mật khẩu tự nhiên 100%.
   - **Đồng bộ Clipboard & Nút Dán nhanh (`📋`):** Tự động đồng bộ Clipboard từ Windows sang Android, kèm nút **`📋`** trên Sidebar để điền nhanh Email/Mật khẩu phức tạp chỉ với 1 cú nhấp.
   - Hỗ trợ **Kéo - Thả (Drag & Drop)** trực tiếp file `.apk`, `.xapk`, `.apks` vào cửa sổ để cài đặt.

3. **Keymapping Đa điểm thời gian thực (< 2ms qua gRPC) & Tự nhớ theo Game:**
   - Có sẵn bố cục mặc định riêng cho cả **Màn Ngang (`default_landscape`)** và **Màn Dọc (`default_portrait`)**, đồng thời **tự động lưu & chuyển đổi cấu hình phím riêng cho từng tựa game**.
   - **Cụm di chuyển 8 hướng `WASD`** + **8 khe chạm kỹ năng đồng thời** (`Space`, `Q`, `E`, `R`, `Shift`, `F`...).
   - **3 chế độ nút bấm** *(Click chuột phải vào nút trong chế độ `🎯` Chỉnh phím)*:
     - **Chạm / Giữ chuẩn (Tap & Hold)**
     - **Click liên thanh khi giữ phím (Rapid Tap)**
     - **Treo máy Auto-Click Bật/Tắt (AFK Toggle)** — tự động click liên tục ngay cả khi `Alt+Tab` sang ứng dụng khác.

4. **Quản lý Cấu hình & Multi-Instance (`🗂`):**
   - Dựng sẵn 3 chế độ phần cứng: **Eco Treo máy (720p • 30 FPS)**, **Cân bằng (900p • 60 FPS)**, **Ultra (1080p • 120 FPS)**.
   - Hỗ trợ tải tự động nhân **Android 14 (4KB Page Size + Google Play)** ngay trong ứng dụng để đạt độ tương thích game ARM64 (`libndk_translation`) cao nhất.

---

## ⌨ Phím tắt tiện lợi

| Phím tắt | Chức năng |
| :--- | :--- |
| **`F11`** | Bật / Tắt chế độ Toàn màn hình (Fullscreen) |
| **`F12`** | Ẩn / Hiện lớp gợi ý phím mờ trên màn hình game |
| **`F10`** | **Boss Key:** Ẩn nhanh cửa sổ xuống khay hệ thống (System Tray) |
| **`Esc`** *(trong chế độ Chỉnh phím)* | Lưu bố cục phím hiện tại và quay lại chơi game |
| **`Delete`** *(trong chế độ Chỉnh phím)* | Xóa nút phím đang chọn |
