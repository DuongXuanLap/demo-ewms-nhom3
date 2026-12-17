# Bản demo EWMS – Nhóm 3 KTPMK22B

Hệ thống quản lý kho thương mại điện tử (bản demo cho Chương 5 của báo cáo).
Viết bằng **Python 3 + SQLite**, chỉ dùng thư viện chuẩn: **không cần cài thêm gói nào**.

## 1. Yêu cầu

- Python 3.8 trở lên (khuyến nghị 3.12). Kiểm tra: mở CMD, gõ `py -3 --version`.
  Nếu chưa có, tải tại python.org và tích chọn *Add python.exe to PATH* khi cài.
- Trình duyệt bất kỳ (Chrome, Edge, Firefox).

## 2. Chạy demo

**Cách nhanh (Windows):** nháy đúp `chay_demo.bat`. Trình duyệt tự mở trang demo.

**Cách dùng dòng lệnh:**

```
cd D:\do_an\demo_ewms        (thư mục chứa mã nguồn)
py -3 app.py                  chạy demo, mở http://127.0.0.1:8000
py -3 app.py --reset          xóa dữ liệu, tạo lại dữ liệu mẫu (nên làm trước khi trình diễn)
py -3 app.py --port 8080      đổi cổng nếu 8000 đang bận
```

Dừng máy chủ: bấm `Ctrl+C` trong cửa sổ CMD.
Trên macOS/Linux thay `py -3` bằng `python3`.

### Tài khoản mẫu

| Tài khoản | Mật khẩu | Vai trò | Thấy các chức năng |
|---|---|---|---|
| thukho | thukho123 | Thủ kho | Tổng quan, nhập kho, giữ/xuất/hủy giữ, hàng hoàn, lịch sử |
| quanly | quanly123 | Quản lý kho | Tất cả, gồm danh mục SKU và điều chỉnh tồn |
| kiemtoan | kiemtoan123 | Kiểm toán viên | Tổng quan, lịch sử sự kiện, đối soát (chỉ đọc) |

Phân quyền được kiểm tra ở backend: gọi thẳng URL không có quyền sẽ nhận lỗi 403.
Đăng nhập sai 5 lần liên tiếp thì tài khoản bị khóa tạm 15 phút.

### Dữ liệu mẫu

2 kho (K01 Hà Nội, K02 TP.HCM), 2 SKU (SP-9988 Tai nghe Bluetooth X1, SP-1203 Ốp lưng điện
thoại A5). Tồn đầu kỳ: SP-9988/K01 = 10, SP-9988/K02 = 42, SP-1203/K01 = 250.
Dữ liệu lưu trong tệp `ewms.sqlite3` (tự tạo khi chạy lần đầu, giữ nguyên khi tắt/mở lại).

## 3. Kịch bản trình diễn khi bảo vệ (Bảng 5.7 của báo cáo)

Chạy `py -3 app.py --reset` trước để có số liệu sạch.

| Bước | Thao tác | Kết quả mong đợi |
|---|---|---|
| 1 | Đăng nhập `thukho`. Ở *Tổng quan tồn kho* gõ SP-9988, chọn kho K01, bấm Lọc | Tồn vật lý 10, đã giữ 0, khả dụng 10 |
| 2 | *Giữ hàng & Xuất kho*: giữ đơn DH-A, SP-9988, K01, số lượng 7. Sau đó giữ DH-B, cùng SKU/kho, số lượng 7 | DH-A thành công, khả dụng còn 3. DH-B bị từ chối "Không đủ tồn khả dụng: cần 7, còn 3" (HTTP 409) |
| 3 | Ở dòng DH-A nhập 7 rồi bấm *Xuất* (ghi lại số Event ID hiện ra, ví dụ #5). Sang *Hàng hoàn & QC*, chọn DH-A, số lượng 2, Đạt QC | Sau xuất: vật lý 3, đã giữ 0. Sau hoàn: vật lý 5 |
| 4 | Đăng xuất, đăng nhập `kiemtoan`. *Đối soát kiểm kê*: SP-9988, K01, mốc = Event ID của lần xuất, số kiểm đếm 2 | Tồn tái tạo 3, chênh lệch −1. Lịch sử vẫn giữ cả sự kiện xuất và hoàn |
| 5 | So sánh menu của `kiemtoan` và `quanly`. Thử mở `http://127.0.0.1:8000/inbound` bằng `kiemtoan` | Kiểm toán chỉ thấy tổng quan, lịch sử, đối soát; mở trang nhập kho bị 403. Quản lý thấy thêm danh mục và điều chỉnh |

Mẹo: ở *Lịch sử sự kiện* bấm "Đối soát tại mốc" trên một dòng để tự điền SKU, kho và Event ID.
Chứng minh cạnh tranh thực sự (hai yêu cầu cùng lúc) bằng bài kiểm thử tự động TC-05 ở mục 4.

## 4. Chạy kiểm thử tự động

Nháy đúp `chay_kiem_thu.bat`, hoặc:

```
py -3 test_ewms.py        12 bài kiểm thử (dùng CSDL tạm, không ảnh hưởng dữ liệu demo)
py -3 bench_replay.py     đo thời gian replay trên 10.001 sự kiện, 20 lần (QAS-6)
```

Kết quả mong đợi: `Ran 12 tests ... OK`. Số đo replay phụ thuộc máy; hãy dùng số đo trên máy
của nhóm khi điền vào báo cáo (mục 5.2.2).

| Bài | Nhóm (Bảng 5.5) | Ca kiểm thử (Bảng 5.6) |
|---|---|---|
| test_01 | Nghiệp vụ | TC-01, TC-04, TC-10 |
| test_02 | Nghiệp vụ | TC-12, TC-13, TC-14 |
| test_03 | Nghiệp vụ | TC-08, TC-09, TC-11 |
| test_04 | Đồng thời | TC-05 (QAS-7) |
| test_05 | Quyền và dữ liệu | TC-16, TC-17, TC-18 |
| test_06 | Quyền và dữ liệu | TC-02, TC-03 |
| test_07 | Idempotency và nhật ký | TC-06, TC-07 |
| test_08 | Idempotency và nhật ký | TC-21 |
| test_09 | Quản trị | TC-19, TC-20 |
| test_10 | Đối soát | TC-15 (QAS-6) |
| test_11 | Khôi phục | NFR-RELI-01 |
| test_12 | HTTP | TC-22, mã 400/401/403/409 qua HTTP |

## 5. Cấu trúc mã nguồn

| Tệp | Trách nhiệm | Tương ứng kiến trúc mục tiêu |
|---|---|---|
| app.py | Máy chủ HTTP, đăng nhập, phiên, token biểu mẫu (CSRF), định tuyến, giao diện, ánh xạ lỗi sang mã HTTP | Client + API Gateway |
| inventory.py | Quy tắc nghiệp vụ: nhập, giữ, xuất, hủy, hoàn, điều chỉnh, danh mục, phân quyền, idempotency, replay, đối soát | Inventory Service |
| database.py | Lược đồ, chỉ mục, trigger chặn sửa/xóa sổ cái, giao dịch BEGIN IMMEDIATE, dữ liệu mẫu | Balance & Ledger, PostgreSQL |
| test_ewms.py | 12 bài kiểm thử tự động | Gói tests |
| bench_replay.py | Đo hiệu năng replay | Kiểm thử QAS-6 |

Các quyết định kiến trúc được kiểm chứng:

- **Không giữ vượt tồn (QAS-7):** mọi lệnh ghi mở giao dịch `BEGIN IMMEDIATE` (khóa ghi),
  kiểm tra khả dụng rồi cập nhật; bảng `stock` có `CHECK (physical >= reserved)` làm lớp chặn thứ hai.
- **Sổ cái bất biến (Event Sourcing):** số dư và sự kiện được ghi trong cùng một giao dịch;
  trigger chặn `UPDATE`/`DELETE` trên bảng `events`.
- **Chống xử lý trùng:** mỗi biểu mẫu mang một `request_key`; gửi lại (F5, mất mạng) trả về ID cũ,
  cùng mã nhưng khác nội dung bị từ chối 409.
- **Tái dựng số dư tại mốc (QAS-6, CQRS):** đối soát cộng các biến động có `id <= mốc`
  qua chỉ mục `(sku, warehouse, id)`, không ghi dữ liệu.

Mã lỗi HTTP: 400 dữ liệu sai, 401 chưa đăng nhập, 403 sai quyền hoặc sai token,
404 không tồn tại, 409 xung đột tồn hoặc trạng thái, 503 CSDL bận.

API JSON (đã đăng nhập): `GET /api/stock?q=&warehouse=`, `GET /api/events?sku=&warehouse=`,
`GET /history.csv` xuất lịch sử ra CSV.
