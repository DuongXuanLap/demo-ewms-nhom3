"""test_ewms.py - Bộ kiểm thử tự động của bản demo EWMS (12 bài).

Chạy:  py -3 test_ewms.py      (Windows)   hoặc   python3 test_ewms.py
Mỗi bài dùng một tệp SQLite tạm riêng, không đụng tới ewms.sqlite3 đang dùng.
Ánh xạ ca kiểm thử (TC) ở Bảng 5.6 của báo cáo được ghi trong docstring từng bài.
"""
import http.client
import json
import os
import re
import shutil
import sys
import sqlite3
import tempfile
import threading
import unittest
from urllib.parse import urlencode

import app
import database
import inventory as inv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

THUKHO = {"username": "thukho", "role": "thukho"}
QUANLY = {"username": "quanly", "role": "quanly"}
KIEMTOAN = {"username": "kiemtoan", "role": "kiemtoan"}


def fresh_db(tmpdir, opening=True):
    """CSDL mới: 2 kho, 2 SKU, 3 tài khoản; opening=False thì tồn đầu kỳ bằng 0."""
    path = os.path.join(tmpdir, "test.sqlite3")
    saved = database.OPENING_STOCK
    if not opening:
        database.OPENING_STOCK = [(s, w, 0) for s, w, _ in saved]
    try:
        database.init_db(path).close()
    finally:
        database.OPENING_STOCK = saved
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ewms_")
        self.path = fresh_db(self.tmp, opening=False)
        self.conn = database.connect(self.path)

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def stock(self, sku="SP-9988", wh="K01"):
        s = inv.get_stock(self.conn, sku, wh)
        return s["physical"], s["reserved"], s["available"]

    def count_events(self, **where):
        sql = "SELECT COUNT(*) FROM events WHERE 1=1" + "".join(
            " AND %s = ?" % k for k in where)
        return self.conn.execute(sql, list(where.values())).fetchone()[0]


# ------------------------------------------------------------------ nhóm Nghiệp vụ
class TestBusiness(Base):
    def test_01_receive_reserve_ship(self):
        """TC-01, TC-04, TC-10: nhập 10, giữ 7, xuất 7."""
        eid = inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01", "Nhập hàng NCC")
        self.assertEqual(self.stock(), (10, 0, 10))
        e = self.conn.execute("SELECT * FROM events WHERE id = ?", (eid,)).fetchone()
        self.assertEqual((e["type"], e["actor"], e["reason"], e["ref"]),
                         ("IN", "thukho", "Nhập hàng NCC", "PN-01"))
        inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 7)
        self.assertEqual(self.stock(), (10, 7, 3))
        inv.ship(self.conn, THUKHO, "DH-A", 7)
        self.assertEqual(self.stock(), (3, 0, 3))
        self.assertEqual(inv.get_order(self.conn, "DH-A")["status"], "SHIPPED")

    def test_02_returns_ok_damaged_and_limit(self):
        """TC-12, TC-13, TC-14: hoàn đạt 2, hoàn hỏng 1, chặn hoàn vượt lượng xuất."""
        inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01")
        inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 7)
        inv.ship(self.conn, THUKHO, "DH-A", 7)
        inv.return_goods(self.conn, THUKHO, "DH-A", 2, True, "Khách trả")
        self.assertEqual(self.stock()[0], 5)
        eid = inv.return_goods(self.conn, THUKHO, "DH-A", 1, False, "Vỡ hộp")
        self.assertEqual(self.stock()[0], 5)
        e = self.conn.execute("SELECT * FROM events WHERE id = ?", (eid,)).fetchone()
        self.assertEqual((e["type"], e["d_physical"]), ("RETURN_DAMAGED", 0))
        before = self.count_events()
        with self.assertRaises(inv.Conflict):           # 2 + 1 + 5 = 8 > 7
            inv.return_goods(self.conn, THUKHO, "DH-A", 5, True, "Khách trả")
        self.assertEqual(self.count_events(), before)

    def test_03_cancel_and_state_rules(self):
        """TC-08, TC-09, TC-11: hủy giữ giải phóng hàng; không hủy đơn đã xuất;
        không xuất đơn đã hủy."""
        inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01")
        inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 7)
        inv.cancel(self.conn, THUKHO, "DH-A", 7, "Khách hủy")
        self.assertEqual(self.stock(), (10, 0, 10))
        with self.assertRaises(inv.Conflict):
            inv.ship(self.conn, THUKHO, "DH-A", 7)                       # TC-11
        inv.reserve(self.conn, THUKHO, "DH-B", "SP-9988", "K01", 4)
        inv.ship(self.conn, THUKHO, "DH-B", 4)
        with self.assertRaises(inv.Conflict):
            inv.cancel(self.conn, THUKHO, "DH-B", 4, "Khách hủy")         # TC-09
        self.assertEqual(self.stock(), (6, 0, 6))


# ------------------------------------------------------------------ nhóm Đồng thời
class TestConcurrency(Base):
    def test_04_two_concurrent_reservations(self):
        """TC-05 / QAS-7: hai luồng, hai kết nối, cùng giữ 7 khi khả dụng 10."""
        inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01")
        barrier = threading.Barrier(2)
        results = {}

        def worker(ref):
            c = database.connect(self.path)
            try:
                barrier.wait()
                inv.reserve(c, THUKHO, ref, "SP-9988", "K01", 7)
                results[ref] = 200
            except inv.EWMSError as e:
                results[ref] = e.http_status
            finally:
                c.close()

        ts = [threading.Thread(target=worker, args=(r,)) for r in ("DH-A", "DH-B")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(sorted(results.values()), [200, 409])
        self.assertEqual(self.stock(), (10, 7, 3))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 1)
        self.assertEqual(self.count_events(type="RESERVE"), 1)


# ------------------------------------------------------------------ nhóm Quyền và dữ liệu
class TestPermissionsAndInput(Base):
    def test_05_adjust_rules(self):
        """TC-16, TC-17, TC-18: quản lý điều chỉnh có biên bản; thủ kho bị 403;
        thiếu lý do bị 400; không giảm dưới lượng giữ (409)."""
        inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01")
        inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 7)
        with self.assertRaises(inv.Forbidden):
            inv.adjust(self.conn, THUKHO, "SP-9988", "K01", -1, "Mất mát", "BB-01")
        with self.assertRaises(inv.ValidationError):
            inv.adjust(self.conn, QUANLY, "SP-9988", "K01", -1, "", "BB-01")
        with self.assertRaises(inv.Conflict):
            inv.adjust(self.conn, QUANLY, "SP-9988", "K01", -4, "Mất mát", "BB-01")
        inv.adjust(self.conn, QUANLY, "SP-9988", "K01", -1, "Mất mát", "BB-01")
        self.assertEqual(self.stock(), (9, 7, 2))
        self.assertEqual(self.count_events(type="ADJUST"), 1)

    def test_06_invalid_input(self):
        """TC-02, TC-03: số lượng sai (400), SKU/kho không tồn tại (404); không ghi sự kiện."""
        for bad in (0, -5, "abc", "2.5"):
            with self.assertRaises(inv.ValidationError):
                inv.receive(self.conn, THUKHO, "SP-9988", "K01", bad, "PN-01")
        with self.assertRaises(inv.NotFound):
            inv.receive(self.conn, THUKHO, "SP-0000", "K01", 5, "PN-01")
        with self.assertRaises(inv.NotFound):
            inv.receive(self.conn, THUKHO, "SP-9988", "K99", 5, "PN-01")
        with self.assertRaises(inv.Forbidden):
            inv.receive(self.conn, KIEMTOAN, "SP-9988", "K01", 5, "PN-01")
        self.assertEqual(self.count_events(), 0)
        self.assertEqual(self.stock(), (0, 0, 0))


# ------------------------------------------------------------------ nhóm Idempotency và nhật ký
class TestIdempotencyAndLedger(Base):
    def test_07_idempotent_request_key(self):
        """TC-06, TC-07: gửi lại cùng mã + nội dung trả ID cũ; đổi nội dung bị 409."""
        inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01")
        e1 = inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 7, request_key="rk-1")
        e2 = inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 7, request_key="rk-1")
        self.assertEqual(e1, e2)
        self.assertEqual(self.count_events(type="RESERVE"), 1)
        with self.assertRaises(inv.Conflict):
            inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 6, request_key="rk-1")
        self.assertEqual(self.stock(), (10, 7, 3))

    def test_08_ledger_is_append_only(self):
        """TC-21: trigger chặn UPDATE/DELETE trực tiếp trên bảng events."""
        eid = inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01")
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("UPDATE events SET d_physical = 999 WHERE id = ?", (eid,))
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("DELETE FROM events WHERE id = ?", (eid,))
        e = self.conn.execute("SELECT d_physical FROM events WHERE id = ?", (eid,)).fetchone()
        self.assertEqual(e[0], 10)


# ------------------------------------------------------------------ nhóm Quản trị
class TestCatalog(Base):
    def test_09_catalog_add_rename_softdelete(self):
        """TC-19, TC-20: thêm, đổi tên, tìm theo mã/tên; chặn ngừng SKU còn tồn."""
        inv.add_product(self.conn, QUANLY, "SP-5001", "Loa mini")
        inv.rename_product(self.conn, QUANLY, "SP-5001", "Loa mini Bluetooth")
        self.assertEqual(len(inv.list_stock(self.conn, THUKHO, "SP-5001")), 2)
        self.assertEqual(len(inv.list_stock(self.conn, THUKHO, "Loa mini Blue")), 2)
        with self.assertRaises(inv.Forbidden):
            inv.add_product(self.conn, THUKHO, "SP-5002", "X")
        inv.receive(self.conn, THUKHO, "SP-5001", "K02", 3, "PN-02")
        with self.assertRaises(inv.Conflict):
            inv.set_product_active(self.conn, QUANLY, "SP-5001", False)
        self.assertEqual(inv.list_products(self.conn)[-1]["active"], 1)
        inv.set_product_active(self.conn, QUANLY, "SP-1203", False)     # không còn tồn
        self.assertEqual(len(inv.list_stock(self.conn, THUKHO, "SP-1203")), 0)


# ------------------------------------------------------------------ nhóm Đối soát và khôi phục
class TestReconcileAndRecovery(Base):
    def test_10_reconcile_at_past_event(self):
        """TC-15 / QAS-6: đối soát tại Event ID của lần xuất, kiểm đếm 2 -> tái tạo 3, lệch −1."""
        inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01")
        inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 7)
        out_id = inv.ship(self.conn, THUKHO, "DH-A", 7)
        inv.return_goods(self.conn, THUKHO, "DH-A", 2, True, "Khách trả")
        before = self.count_events()
        r = inv.reconcile(self.conn, KIEMTOAN, "SP-9988", "K01", out_id, 2)
        self.assertEqual((r["physical"], r["reserved"], r["difference"]), (3, 0, -1))
        self.assertEqual(self.count_events(), before)                   # chỉ đọc
        now = inv.replay(self.conn, "SP-9988", "K01")                   # replay toàn bộ
        self.assertEqual((now["physical"], now["reserved"]), self.stock()[:2])
        with self.assertRaises(inv.Forbidden):
            inv.reconcile(self.conn, THUKHO, "SP-9988", "K01", out_id, 2)

    def test_11_data_survives_reopen(self):
        """NFR-RELI-01: đóng và mở lại SQLite, sự kiện và số dư đã commit giữ nguyên."""
        inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01")
        inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 7)
        n = self.count_events()
        self.conn.close()
        self.conn = database.init_db(self.path)
        self.assertEqual(self.count_events(), n)
        self.assertEqual(self.stock(), (10, 7, 3))


# ------------------------------------------------------------------ nhóm HTTP
class TestHTTP(unittest.TestCase):
    """Gọi thẳng endpoint của app.py: đăng nhập, tìm/lọc, phân quyền, token, nhập, đối soát."""

    def setUp(self):
        app.LOGIN_FAILS.clear()
        self.tmp = tempfile.mkdtemp(prefix="ewms_http_")
        path = fresh_db(self.tmp, opening=True)        # SP-9988/K01 có 10
        self.srv = app.make_server("127.0.0.1", 0, path, quiet=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        app.LOGIN_FAILS.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def req(self, method, path, data=None, cookie=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Content-Type": "application/x-www-form-urlencoded"}
        if cookie:
            h["Cookie"] = cookie
        c.request(method, path, urlencode(data) if data is not None else None, h)
        r = c.getresponse()
        body = r.read().decode("utf-8")
        c.close()
        return r.status, r.getheader("Set-Cookie"), body

    def login(self, user, pw):
        st, ck, _ = self.req("POST", "/login", {"username": user, "password": pw})
        self.assertEqual(st, 303)
        cookie = ck.split(";")[0]
        _, _, body = self.req("GET", "/", cookie=cookie)
        csrf = re.search(r'name="csrf" value="([^"]+)"', body)
        return cookie, (csrf.group(1) if csrf else None)

    def csrf_of(self, cookie, page):
        _, _, body = self.req("GET", page, cookie=cookie)
        return re.search(r'name="csrf" value="([^"]+)"', body).group(1)

    def test_12_http_end_to_end(self):
        """TC-22, TC-05 qua HTTP, mã 401/403/400/409, tìm/lọc và đối soát qua HTTP."""
        st, _, _ = self.req("GET", "/")
        self.assertEqual(st, 303)                                       # chưa đăng nhập
        st, _, _ = self.req("GET", "/api/stock")
        self.assertEqual(st, 401)
        st, _, _ = self.req("POST", "/login", {"username": "thukho", "password": "sai"})
        self.assertEqual(st, 401)

        ck, _ = self.login("thukho", "thukho123")
        st, _, body = self.req("GET", "/?q=Tai+nghe&wh=K01", cookie=ck)  # tìm / lọc
        self.assertEqual(st, 200)
        self.assertIn("SP-9988", body)
        self.assertNotIn("SP-1203", body)
        csrf = self.csrf_of(ck, "/outbound")
        # TC-22: thiếu / sai token biểu mẫu
        st, _, _ = self.req("POST", "/outbound/reserve", {"order_ref": "DH-A", "sku": "SP-9988",
                            "warehouse": "K01", "qty": 7, "csrf": "sai"}, ck)
        self.assertEqual(st, 403)
        form = {"order_ref": "DH-A", "sku": "SP-9988", "warehouse": "K01", "qty": 7,
                "csrf": csrf}
        st, _, _ = self.req("POST", "/outbound/reserve", form, ck)
        self.assertEqual(st, 200)
        st, _, body = self.req("POST", "/outbound/reserve", dict(form, order_ref="DH-B"), ck)
        self.assertEqual(st, 409)
        self.assertIn("Không đủ tồn khả dụng", body)
        st, _, _ = self.req("POST", "/inbound", {"sku": "SP-9988", "warehouse": "K01",
                            "qty": 0, "doc_ref": "PN-02", "reason": "x", "csrf": csrf}, ck)
        self.assertEqual(st, 400)
        # thủ kho gọi thẳng endpoint điều chỉnh / đối soát -> 403
        st, _, _ = self.req("POST", "/adjust", {"sku": "SP-9988", "warehouse": "K01",
                            "delta": -1, "reason": "Mất mát", "doc_ref": "BB-01",
                            "csrf": csrf}, ck)
        self.assertEqual(st, 403)
        st, _, _ = self.req("GET", "/reconcile", cookie=ck)
        self.assertEqual(st, 403)

        ck2, _ = self.login("kiemtoan", "kiemtoan123")
        csrf2 = self.csrf_of(ck2, "/reconcile")
        st, _, body = self.req("POST", "/reconcile", {"sku": "SP-9988", "warehouse": "K01",
                               "at": 1, "counted": 9, "csrf": csrf2}, ck2)
        self.assertEqual(st, 200)
        self.assertIn(">-1<", body)                                   # lệch −1
        st, _, _ = self.req("GET", "/inbound", cookie=ck2)
        self.assertEqual(st, 403)

    def req_with_headers(self, method, path, data=None, cookie=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Content-Type": "application/x-www-form-urlencoded"}
        if cookie:
            h["Cookie"] = cookie
        c.request(method, path, urlencode(data) if data is not None else None, h)
        r = c.getresponse()
        body = r.read().decode("utf-8")
        headers = dict(r.getheaders())
        c.close()
        return r.status, headers, body

    def test_14_http_register_login_logout(self):
        """Đăng ký tài khoản mới, kiểm tra trùng/sai dữ liệu, đăng nhập, đăng xuất (CSRF) và khóa tạm."""
        st, _, body = self.req("GET", "/register")
        self.assertEqual(st, 200)
        self.assertIn("Đăng ký tài khoản mới", body)

        # mật khẩu xác nhận không khớp -> 400
        st, _, body = self.req("POST", "/register", {
            "full_name": "Trần Minh Tuấn", "username": "tuan01", "role": "thukho",
            "password": "secret123", "confirm_password": "khac",
        })
        self.assertEqual(st, 400)
        self.assertIn("không khớp", body)

        # trùng tài khoản mẫu -> 409
        st, _, body = self.req("POST", "/register", {
            "full_name": "Trùng Tên", "username": "thukho", "role": "thukho",
            "password": "secret123", "confirm_password": "secret123",
        })
        self.assertEqual(st, 409)

        # đăng ký hợp lệ -> 303 về /login?registered=1&username=nhanvien01
        st, hdrs, _ = self.req_with_headers("POST", "/register", {
            "full_name": "Trần Minh Tuấn", "username": "NhanVien01", "role": "thukho",
            "password": "secret123", "confirm_password": "secret123",
        })
        self.assertEqual(st, 303)
        self.assertIn("/login?", hdrs.get("Location", ""))
        self.assertIn("username=nhanvien01", hdrs.get("Location", ""))

        st, _, body = self.req("GET", hdrs["Location"])
        self.assertEqual(st, 200)
        self.assertIn("nhanvien01", body)

        # bỏ trống mật khẩu -> 400
        st, _, _ = self.req("POST", "/login", {"username": "nhanvien01", "password": ""})
        self.assertEqual(st, 400)

        # đăng nhập tài khoản mới (không phân biệt hoa/thường username)
        ck, csrf = self.login("NhanVien01", "secret123")
        self.assertIsNotNone(csrf)
        st, _, body = self.req("GET", "/", cookie=ck)
        self.assertEqual(st, 200)
        self.assertIn("Trần Minh Tuấn", body)

        # đã đăng nhập thì /login và /register chuyển hướng về /
        st, _, _ = self.req("GET", "/login", cookie=ck)
        self.assertEqual(st, 303)
        st, _, _ = self.req("GET", "/register", cookie=ck)
        self.assertEqual(st, 303)

        # đăng xuất thiếu CSRF -> 403; có CSRF -> 303 và hủy phiên
        st, _, _ = self.req("POST", "/logout", {}, ck)
        self.assertEqual(st, 403)
        st, hdrs, _ = self.req_with_headers("POST", "/logout", {"csrf": csrf}, ck)
        self.assertEqual(st, 303)
        self.assertIn("logged_out=1", hdrs.get("Location", ""))
        st, _, _ = self.req("GET", "/", cookie=ck)
        self.assertEqual(st, 303)

        # khóa tạm tài khoản sau 5 lần sai
        for _ in range(app.MAX_FAILS):
            st, _, _ = self.req("POST", "/login", {"username": "nhanvien01", "password": "sai"})
            self.assertEqual(st, 401)
        st, _, body = self.req("POST", "/login", {"username": "nhanvien01", "password": "secret123"})
        self.assertEqual(st, 403)
        self.assertIn("tạm khóa", body)

    def test_15_http_qc_and_oms_roles(self):
        """Đăng nhập sẵn qc01 và oms; kiểm tra phân quyền đúng vai trò qua HTTP."""
        st, _, login_body = self.req("GET", "/login")
        self.assertEqual(st, 200)
        for token in ("quanly", "thukho", "qc01", "qc01123", "kiemtoan", "oms", "oms123"):
            self.assertIn(token, login_body)

        # 1. OMS đăng nhập -> chuyển tới /outbound, giao diện riêng OMS (không có nút Xuất)
        st, hdrs, _ = self.req_with_headers("POST", "/login", {"username": "oms", "password": "oms123"})
        self.assertEqual(st, 303)
        self.assertEqual(hdrs.get("Location"), "/outbound")
        ck_oms = hdrs["Set-Cookie"].split(";")[0]
        csrf_oms = self.csrf_of(ck_oms, "/outbound")
        st, _, body = self.req("GET", "/outbound", cookie=ck_oms)
        self.assertEqual(st, 200)
        self.assertIn("Cổng giữ hàng &amp; Hủy giữ · OMS", body)
        self.assertNotIn("action=\"/outbound/ship\"", body)
        st, _, body = self.req("GET", "/orders", cookie=ck_oms)
        self.assertEqual(st, 200)
        st, _, body = self.req("GET", "/api-docs", cookie=ck_oms)
        self.assertEqual(st, 200)
        self.assertIn("/api/oms/reserve", body)

        # Kiểm thử API JSON OMS (/api/oms/reserve, /api/orders, /api/oms/cancel)
        def req_json(method, path, payload=None, cookie=None, csrf=None):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            h = {"Content-Type": "application/json"}
            if cookie:
                h["Cookie"] = cookie
            if csrf:
                h["X-CSRF-Token"] = csrf
            c.request(method, path, json.dumps(payload) if payload is not None else None, h)
            r = c.getresponse()
            raw = r.read().decode("utf-8")
            c.close()
            return r.status, json.loads(raw)

        st, res = req_json("POST", "/api/oms/reserve", {
            "order_ref": "DH-API1", "sku": "SP-9988", "warehouse": "K01", "qty": 2,
            "request_key": "oms-rk-1",
        }, ck_oms, csrf_oms)
        self.assertEqual(st, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["stock"]["available"], 8)
        st, orders_json = req_json("GET", "/api/orders?status=RESERVED", None, ck_oms)
        self.assertEqual(st, 200)
        self.assertTrue(any(o["ref"] == "DH-API1" for o in orders_json))
        st, res2 = req_json("POST", "/api/oms/cancel", {
            "order_ref": "DH-API1", "qty": 2, "reason": "Hủy qua API",
        }, ck_oms, csrf_oms)
        self.assertEqual(st, 200)
        self.assertTrue(res2["ok"])

        st, _, _ = self.req("POST", "/outbound/reserve", {
            "order_ref": "DH-OMS1", "sku": "SP-9988", "warehouse": "K01",
            "qty": 3, "csrf": csrf_oms,
        }, ck_oms)
        self.assertEqual(st, 200)
        st, _, _ = self.req("POST", "/outbound/ship", {
            "order_ref": "DH-OMS1", "qty": 3, "csrf": csrf_oms,
        }, ck_oms)
        self.assertEqual(st, 403)
        st, _, _ = self.req("POST", "/outbound/cancel", {
            "order_ref": "DH-OMS1", "qty": 3, "reason": "OMS hủy", "csrf": csrf_oms,
        }, ck_oms)
        self.assertEqual(st, 200)
        for blocked in ("/inbound", "/returns", "/catalog", "/reconcile", "/adjust"):
            st, _, _ = self.req("GET", blocked, cookie=ck_oms)
            self.assertEqual(st, 403, blocked)

        # Thủ kho tạo & xuất đơn DH-QC1 để QC kiểm tra hàng hoàn
        ck_tk, csrf_tk = self.login("thukho", "thukho123")
        self.assertEqual(self.req("POST", "/outbound/reserve", {
            "order_ref": "DH-QC1", "sku": "SP-9988", "warehouse": "K01",
            "qty": 4, "csrf": csrf_tk,
        }, ck_tk)[0], 200)
        self.assertEqual(self.req("POST", "/outbound/ship", {
            "order_ref": "DH-QC1", "qty": 4, "csrf": csrf_tk,
        }, ck_tk)[0], 200)

        # 2. QC đăng nhập -> chuyển tới /returns, giao diện chuyên QC, xem /orders và bị chặn /api-docs & /api/oms/*
        st, hdrs, _ = self.req_with_headers("POST", "/login", {"username": "qc01", "password": "qc01123"})
        self.assertEqual(st, 303)
        self.assertEqual(hdrs.get("Location"), "/returns")
        ck_qc = hdrs["Set-Cookie"].split(";")[0]
        csrf_qc = self.csrf_of(ck_qc, "/returns")
        st, _, body = self.req("GET", "/returns", cookie=ck_qc)
        self.assertEqual(st, 200)
        self.assertIn("Kiểm định hàng hoàn (QC)", body)
        self.assertIn("DH-QC1", body)
        st, _, body = self.req("GET", "/orders", cookie=ck_qc)
        self.assertEqual(st, 200)
        self.assertIn("Kiểm định QC", body)
        st, _, body = self.req("POST", "/returns", {
            "order_ref": "DH-QC1", "qty": 1, "qc": "ok", "reason": "Đạt QC", "csrf": csrf_qc,
        }, ck_qc)
        self.assertEqual(st, 200)
        self.assertIn("Đã ghi nhận hoàn", body)
        for blocked in ("/inbound", "/outbound", "/catalog", "/reconcile", "/adjust", "/api-docs"):
            st, _, _ = self.req("GET", blocked, cookie=ck_qc)
            self.assertEqual(st, 403, blocked)
        st, _ = req_json("POST", "/api/oms/reserve", {
            "order_ref": "DH-X", "sku": "SP-9988", "warehouse": "K01", "qty": 1,
        }, ck_qc, csrf_qc)
        self.assertEqual(st, 403)

    def test_20_http_uc_screens_and_v1_api(self):
        """Kiểm thử HTTP cho các màn hình UC-01..UC-08 và API chuẩn /api/v1/... (Phụ lục C)."""
        # Quản lý: thêm kho & ô kệ trên 3 tab Danh mục, chốt snapshot đối soát
        ck_ql, csrf_ql = self.login("quanly", "quanly123")
        self.assertEqual(self.req("GET", "/catalog?tab=warehouse", cookie=ck_ql)[0], 200)
        self.assertEqual(self.req("GET", "/catalog?tab=location", cookie=ck_ql)[0], 200)
        self.assertEqual(self.req("POST", "/catalog/add-warehouse", {
            "wh_id": "K03", "name": "Kho Đà Nẵng", "address": "Đà Nẵng", "csrf": csrf_ql,
        }, ck_ql)[0], 200)
        self.assertEqual(self.req("POST", "/catalog/add-location", {
            "warehouse": "K03", "zone_code": "A", "bin_code": "01-01", "capacity": "20", "csrf": csrf_ql,
        }, ck_ql)[0], 200)
        st, _, body = self.req("POST", "/reconcile/snapshot", {"csrf": csrf_ql}, ck_ql)
        self.assertEqual(st, 200)
        self.assertIn("snapshot", body.lower())

        # OMS: dùng API chuẩn /api/v1/balances, /api/v1/reservations, /api/v1/reservations/{ref}/release
        ck_oms, csrf_oms = self.login("oms", "oms123")
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/api/v1/balances?sku=SP-9988&warehouse=K01", headers={"Cookie": ck_oms})
        r = c.getresponse()
        data = json.loads(r.read().decode("utf-8"))
        self.assertEqual(r.status, 200)
        self.assertEqual(data[0]["available"], 10)

        c.request("POST", "/api/v1/reservations",
                  json.dumps({"orderRef": "DH-V1", "sku": "SP-9988", "warehouse": "K01",
                              "qty": 2, "holdMinutes": 30}),
                  {"Cookie": ck_oms, "Content-Type": "application/json",
                   "X-CSRF-Token": csrf_oms, "Idempotency-Key": "v1-rk-1"})
        r = c.getresponse()
        res_v1 = json.loads(r.read().decode("utf-8"))
        self.assertEqual(r.status, 200)
        self.assertEqual(res_v1["stock"]["available"], 8)

        c.request("POST", "/api/v1/reservations/DH-V1/release",
                  json.dumps({"reason": "Hủy qua API v1"}),
                  {"Cookie": ck_oms, "Content-Type": "application/json", "X-CSRF-Token": csrf_oms})
        r = c.getresponse()
        rel_v1 = json.loads(r.read().decode("utf-8"))
        self.assertEqual(r.status, 200)
        self.assertTrue(rel_v1["ok"])
        c.close()

        # Thủ kho xuất đơn, QC dùng form MH-06 nhập đồng thời good_qty + damaged_qty
        ck_tk, csrf_tk = self.login("thukho", "thukho123")
        self.assertEqual(self.req("POST", "/outbound/reserve", {
            "order_ref": "DH-MH06", "sku": "SP-9988", "warehouse": "K01",
            "qty": 5, "hold_minutes": "30", "csrf": csrf_tk,
        }, ck_tk)[0], 200)
        self.assertEqual(self.req("POST", "/outbound/ship", {
            "order_ref": "DH-MH06", "qty": 5, "expected_sku": "SP-9988", "csrf": csrf_tk,
        }, ck_tk)[0], 200)

        ck_qc, csrf_qc = self.login("qc01", "qc01123")
        st, _, body = self.req("POST", "/returns", {
            "order_ref": "DH-MH06", "good_qty": "2", "damaged_qty": "1",
            "reason": "2 đạt, 1 vỡ hộp", "csrf": csrf_qc,
        }, ck_qc)
        self.assertEqual(st, 200)
        self.assertIn("Đạt QC +2", body)
        self.assertIn("Hỏng 1", body)


# ------------------------------------------------------------------ nhóm Đăng ký & Xác thực
class TestAuth(Base):
    def test_16_migrate_legacy_users_db(self):
        """CSDL cũ chỉ có 3 vai trò tự nâng cấp sang 5 vai trò và nạp sẵn qc01, oms."""
        legacy_path = os.path.join(self.tmp, "legacy.sqlite3")
        c = database.connect(legacy_path)
        c.executescript("""
            CREATE TABLE warehouses (id TEXT PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE products (sku TEXT PRIMARY KEY, name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE users (
                username TEXT PRIMARY KEY, full_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('thukho', 'quanly', 'kiemtoan')),
                salt TEXT NOT NULL, pw_hash TEXT NOT NULL
            );
        """)
        with database.transaction(c):
            c.execute("INSERT INTO warehouses VALUES ('K01', 'Kho Hà Nội')")
            c.execute("INSERT INTO users VALUES ('thukho', 'Thủ kho', 'thukho', 's', ?)",
                      (database.hash_password("thukho123", "s"),))
        c.close()

        c2 = database.init_db(legacy_path, seed=True)
        try:
            self.assertEqual(inv.authenticate(c2, "qc01", "qc01123")["role"], "qc")
            self.assertEqual(inv.authenticate(c2, "oms", "oms123")["role"], "oms")
            self.assertEqual(inv.authenticate(c2, "thukho", "thukho123")["role"], "thukho")
        finally:
            c2.close()
    def test_13_register_and_authenticate(self):
        """Đăng ký người dùng mới, kiểm tra ràng buộc và phân quyền theo vai trò."""
        u = inv.register_user(self.conn, "NguyenVanA", "Nguyễn Văn A", "matkhau123",
                              "matkhau123", "thukho")
        self.assertEqual(u, {"username": "nguyenvana", "full_name": "Nguyễn Văn A",
                             "role": "thukho"})
        row = self.conn.execute("SELECT salt, pw_hash FROM users WHERE username = 'nguyenvana'").fetchone()
        self.assertNotEqual(row["pw_hash"], "matkhau123")
        self.assertEqual(inv.authenticate(self.conn, "NGUYENVANA", "matkhau123")["full_name"],
                         "Nguyễn Văn A")
        self.assertIsNone(inv.authenticate(self.conn, "nguyenvana", "sai"))

        # trùng username (không phân biệt hoa/thường) -> Conflict (409)
        with self.assertRaises(inv.Conflict):
            inv.register_user(self.conn, "NGUYENVANA", "Khác", "matkhau123", "matkhau123", "thukho")

        # dữ liệu đầu vào không hợp lệ -> ValidationError (400)
        for args in [
            ("ab", "Họ Tên", "matkhau123", "matkhau123", "thukho"),          # username quá ngắn
            ("co khoang trang", "Họ Tên", "matkhau123", "matkhau123", "thukho"),
            ("user02", "A", "matkhau123", "matkhau123", "thukho"),           # họ tên quá ngắn
            ("user02", "Họ Tên", "12345", "12345", "thukho"),                # mật khẩu < 6 ký tự
            ("user02", "Họ Tên", "matkhau123", "khac123", "thukho"),         # xác nhận không khớp
            ("user02", "Họ Tên", "matkhau123", "matkhau123", "admin"),       # vai trò sai
        ]:
            with self.assertRaises(inv.ValidationError):
                inv.register_user(self.conn, *args)

        # kiểm tra phân quyền của tài khoản mới đăng ký
        inv.receive(self.conn, u, "SP-9988", "K01", 5, "PN-NEW")
        self.assertEqual(self.stock(), (5, 0, 5))
        with self.assertRaises(inv.Forbidden):
            inv.adjust(self.conn, u, "SP-9988", "K01", -1, "Mất mát", "BB-01")


# ------------------------------------------------------------------ nhóm Nâng cấp theo UC-01..UC-08
class TestUCUpgrades(Base):
    def test_17_uc01_warehouse_location_and_uc02_capacity(self):
        """UC-01 & UC-02: thêm kho, thêm ô kệ, kiểm tra đúng kho và sức chứa ô khi nhập."""
        inv.add_warehouse(self.conn, QUANLY, "K03", "Kho Đà Nẵng", "KCN Hòa Khánh")
        code = inv.add_location(self.conn, QUANLY, "K03", "A", "01-01", 10)
        self.assertEqual(code, "K03-A-01-01")
        inv.add_product(self.conn, QUANLY, "SP-8890", "Chuột không dây M2", "Chiếc")

        # Nhập đúng kho & đủ sức chứa (6 <= 10)
        inv.receive(self.conn, THUKHO, "SP-8890", "K03", 6, "PN-K03", location_code="K03-A-01-01")
        self.assertEqual(self.stock("SP-8890", "K03"), (6, 0, 6))
        loc = [l for l in inv.list_locations(self.conn, "K03") if l["code"] == "K03-A-01-01"][0]
        self.assertEqual((loc["used_qty"], loc["free_qty"]), (6, 4))

        # Nhập vượt sức chứa còn lại (5 > 4) -> 409, tồn giữ nguyên
        with self.assertRaises(inv.Conflict):
            inv.receive(self.conn, THUKHO, "SP-8890", "K03", 5, "PN-K03-2", location_code="K03-A-01-01")
        self.assertEqual(self.stock("SP-8890", "K03"), (6, 0, 6))

        # Ô kệ không thuộc kho đích -> 400
        with self.assertRaises(inv.ValidationError):
            inv.receive(self.conn, THUKHO, "SP-8890", "K03", 2, "PN-K03-3", location_code="K01-A-01-01")

    def test_18_uc04_expiry_worker_and_uc05_sku_check(self):
        """UC-03/04/05: hạn giữ chỗ, tự động giải phóng quá hạn, và đối chiếu SKU/ô kệ khi xuất."""
        oms = {"username": "oms", "role": "oms"}
        inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01", location_code="K01-A-01-01")
        inv.reserve(self.conn, oms, "DH-EXP1", "SP-9988", "K01", 4, hold_minutes=0)
        self.assertEqual(self.stock(), (10, 4, 6))

        # Giải phóng đơn quá hạn -> trạng thái CANCELLED, giải phóng tồn giữ, idempotent
        released = inv.release_expired(self.conn)
        self.assertEqual(released, ["DH-EXP1"])
        self.assertEqual(self.stock(), (10, 0, 10))
        self.assertEqual(inv.get_order(self.conn, "DH-EXP1")["status"], "CANCELLED")
        self.assertEqual(inv.release_expired(self.conn), [])

        # UC-05: đối chiếu sai SKU khi xuất -> 409; đúng SKU + ô kệ -> xuất thành công & giảm used_qty
        inv.reserve(self.conn, oms, "DH-S1", "SP-9988", "K01", 3)
        with self.assertRaises(inv.Conflict):
            inv.ship(self.conn, THUKHO, "DH-S1", 3, expected_sku="SP-1203")
        self.assertEqual(self.stock(), (10, 3, 7))
        inv.ship(self.conn, THUKHO, "DH-S1", 3, expected_sku="SP-9988", location_code="K01-A-01-01")
        self.assertEqual(self.stock(), (7, 0, 7))
        loc = [l for l in inv.list_locations(self.conn, "K01") if l["code"] == "K01-A-01-01"][0]
        self.assertEqual(loc["used_qty"], 7)

    def test_19_uc06_combined_inspection_and_uc07_snapshot_replay(self):
        """UC-06 (MH-06) nhập đồng thời đạt + hỏng; UC-07 (MH-08) chốt snapshot & replay."""
        qc = {"username": "qc01", "role": "qc"}
        inv.receive(self.conn, THUKHO, "SP-9988", "K01", 10, "PN-01")
        inv.reserve(self.conn, THUKHO, "DH-A", "SP-9988", "K01", 7)
        inv.ship(self.conn, THUKHO, "DH-A", 7)

        # Chốt snapshot tại mốc sau khi xuất (physical=3, reserved=0)
        created = inv.create_snapshot(self.conn, KIEMTOAN, "SP-9988", "K01")
        self.assertEqual(created, 1)

        # Kiểm định đồng thời 2 đạt QC + 1 hỏng trong 1 phiếu (Hình 3.31 MH-06)
        res = inv.inspect_return(self.conn, qc, "DH-A", 2, 1, "Vỡ hộp, mất phụ kiện", request_key="qc-rk-1")
        self.assertEqual((res["good_qty"], res["damaged_qty"]), (2, 1))
        self.assertEqual((res["old_physical"], res["new_physical"]), (3, 5))
        self.assertEqual(self.stock(), (5, 0, 5))
        self.assertEqual(inv.get_order(self.conn, "DH-A")["returned"], 3)
        self.assertEqual(len(inv.list_inspections(self.conn)), 1)

        # Hoàn vượt lượng đã xuất (3 + 3 + 2 = 8 > 7) -> 409
        with self.assertRaises(inv.Conflict):
            inv.inspect_return(self.conn, qc, "DH-A", 3, 2, "Vượt giới hạn")

        # Replay toàn bộ có sử dụng snapshot: chỉ cần cộng 2 sự kiện sau snapshot thay vì 5
        last_eid = self.conn.execute("SELECT MAX(id) FROM events").fetchone()[0]
        rec = inv.reconcile(self.conn, KIEMTOAN, "SP-9988", "K01", last_eid, 5)
        self.assertIsNotNone(rec["snapshot_id"])
        self.assertEqual(rec["events_applied"], 2)
        self.assertEqual((rec["physical"], rec["difference"]), (5, 0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
