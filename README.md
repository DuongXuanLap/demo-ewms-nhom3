# EWMS Demo – Hệ thống Quản lý Kho Thương mại Điện tử (Nhóm 3 · KTPMK22B)

Bản demo **EWMS (E-commerce Warehouse Management System)** cho môn *Kiến trúc và Thiết kế Phần mềm* – viết bằng **Python 3 + SQLite** (chỉ dùng thư viện chuẩn, không cần cài thêm gói ngoài).

## Chạy nhanh

```powershell
py -3 app.py
```

- Truy cập trên trình duyệt: `http://127.0.0.1:8000`
- Reset dữ liệu mẫu sạch trước khi trình diễn: `py -3 app.py --reset`
- Đổi cổng (nếu cổng `8000` bận): `py -3 app.py --port 8080`
- Trên Windows có thể nháy đúp `chay_demo.bat` để chạy nhanh và `chay_kiem_thu.bat` để chạy kiểm thử.

## Tài khoản mẫu có sẵn

| Vai trò | Tài khoản | Mật khẩu | Phạm vi chính |
|---|---|---|---|
| Quản lý kho | `quanly` | `quanly123` | Toàn quyền hệ thống (UC-01..UC-08, API OMS) |
| Nhân viên kho (Thủ kho) | `thukho` | `thukho123` | Tổng quan, nhập kho & phân vị trí (UC-02), lấy hàng & xuất kho (UC-05), hàng hoàn, lịch sử |
| Nhân viên QC | `qc01` | `qc01123` | Giao diện chuyên biệt kiểm định hàng hoàn (UC-06 / MH-06), đơn hàng đã xuất, lịch sử kiểm định |
| Kiểm toán viên | `kiemtoan` | `kiemtoan123` | Chỉ đọc: tổng quan, lịch sử sự kiện lọc ngày/CSV (MH-07), đối soát & Snapshot (UC-07 / MH-08) |
| Hệ thống đơn hàng (OMS) | `oms` | `oms123` | Cổng OMS: giữ chỗ có hạn giữ (UC-03), hủy/giải phóng quá hạn (UC-04), ATS & API Playground (`/api-docs`) |

Ngoài ra hệ thống hỗ trợ **Đăng ký tài khoản mới (`/register`)**, chống brute-force đăng nhập (khóa 15 phút sau 5 lần sai) và bảo vệ CSRF cho mọi biểu mẫu.

## Các ca sử dụng & quyết định kiến trúc đã hiện thực

- **UC-01 (MH-03):** Quản lý Danh mục **SKU** (ĐVT, đổi tên, xóa mềm chặn BR-11), **Kho** và **Vùng / Ô kệ** kèm sức chứa.
- **UC-02 (MH-04):** Nhập kho và phân vị trí ô kệ, kiểm tra đúng kho và sức chứa còn trống trong giao dịch `BEGIN IMMEDIATE`.
- **UC-03 & UC-04:** Giữ chỗ chống bán vượt tồn (`0 <= reserved <= physical` bằng khóa ghi + `CHECK`), hạn giữ mặc định 30 phút (AS-06), tiến trình nền `ExpiryScheduler` tự động giải phóng lượt giữ quá hạn và chống xử lý trùng (`request_key`).
- **UC-05 (MH-05):** Lấy hàng & xác nhận xuất trọn lượt giữ (BR-06), đối chiếu SKU khi quét và giải phóng sức chứa ô kệ.
- **UC-06 (MH-06):** Phiếu kiểm định hàng hoàn nhập đồng thời `Số lượng đạt QC` (+vật lý) và `Số lượng hỏng` (cách ly, `Δ = 0`), chặn hoàn vượt lượng xuất (BR-08).
- **UC-07 (MH-07 & MH-08):** Sổ cái sự kiện bất biến (trigger chặn `UPDATE`/`DELETE`), lọc theo khoảng ngày, xuất CSV, chốt **Snapshot số dư** và tái dựng (replay) đối soát chỉ đọc.
- **UC-08 (MH-09):** Điều chỉnh tồn theo biên bản có lý do, chặn giảm tồn vật lý thấp hơn lượng đang giữ (BR-10).
- **API OMS (Phụ lục C):** `/api/v1/balances`, `/api/v1/events`, `/api/v1/reservations`, `/api/v1/reservations/{ref}/release` (và `/api/stock`, `/api/orders`, `/api/oms/*`).

## Chạy kiểm thử tự động

```powershell
py -3 test_ewms.py      # 20 bài kiểm thử đơn vị, đồng thời, phân quyền & HTTP
py -3 bench_replay.py   # Đo hiệu năng replay trên 10.001 sự kiện (QAS-6)
```

Xem chi tiết kịch bản bảo vệ trong [`HUONG_DAN_CHAY.md`](HUONG_DAN_CHAY.md).
