"""inventory.py - Quy tắc nghiệp vụ của bản demo EWMS.

Tương ứng các mô-đun nghiệp vụ của Inventory Service ở kiến trúc mục tiêu:
nhập kho (UC-02), giữ chỗ (UC-03), hủy giữ (UC-04), xuất kho (UC-05),
hàng hoàn (UC-06), đối soát/replay (UC-07), điều chỉnh (UC-08),
danh mục (UC-01), phân quyền và chống xử lý trùng (idempotency).

Mọi thay đổi số dư được thực hiện trong MỘT giao dịch cùng với việc ghi sự kiện,
nên không thể có trạng thái "số dư đã đổi nhưng thiếu sự kiện".
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import secrets
import sqlite3
import time

from database import hash_password, transaction, utc_now


def _utc_after(minutes):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# ---------------------------------------------------------------- lỗi nghiệp vụ
class EWMSError(Exception):
    http_status = 400


class ValidationError(EWMSError):
    http_status = 400


class Unauthorized(EWMSError):
    http_status = 401


class Forbidden(EWMSError):
    http_status = 403


class NotFound(EWMSError):
    http_status = 404


class Conflict(EWMSError):
    http_status = 409


class Busy(EWMSError):
    http_status = 503


# ---------------------------------------------------------------- phân quyền
ROLE_NAMES = {
    "quanly": "Quản lý kho",
    "thukho": "Nhân viên kho (Thủ kho)",
    "qc": "Nhân viên QC",
    "kiemtoan": "Kiểm toán viên",
    "oms": "Hệ thống đơn hàng (OMS)",
}

PERMISSIONS = {
    "view_stock": {"thukho", "quanly", "kiemtoan", "qc", "oms"},
    "view_orders": {"thukho", "quanly", "kiemtoan", "qc", "oms"},
    "receive": {"thukho", "quanly"},
    "view_outbound": {"thukho", "quanly", "oms"},
    "reserve": {"thukho", "quanly", "oms"},
    "ship": {"thukho", "quanly"},
    "cancel": {"thukho", "quanly", "oms"},
    "return": {"thukho", "quanly", "qc"},
    "view_history": {"thukho", "quanly", "kiemtoan", "qc", "oms"},
    "reconcile": {"quanly", "kiemtoan"},
    "adjust": {"quanly"},
    "catalog": {"quanly"},
    "api_docs": {"oms", "quanly"},
}


def can(role, action):
    return role in PERMISSIONS.get(action, set())


def require(user, action):
    if user is None:
        raise Unauthorized("Bạn cần đăng nhập.")
    if not can(user["role"], action):
        raise Forbidden("Vai trò %s không có quyền thực hiện thao tác này."
                        % ROLE_NAMES.get(user["role"], user["role"]))


USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")


def authenticate(conn, username, password):
    u = (username or "").strip().lower()
    pw = password or ""
    if not u or not pw:
        return None
    row = conn.execute("SELECT * FROM users WHERE username = ?", (u,)).fetchone()
    if row is None or not secrets.compare_digest(hash_password(pw, row["salt"]), row["pw_hash"]):
        return None
    return {"username": row["username"], "full_name": row["full_name"], "role": row["role"]}


def register_user(conn, username, full_name, password, confirm_password=None, role="thukho"):
    """Đăng ký tài khoản mới với mật khẩu băm PBKDF2-SHA256 + salt ngẫu nhiên."""
    full_name = _required(full_name, "họ và tên")
    if len(full_name) < 2 or len(full_name) > 80:
        raise ValidationError("Họ và tên phải từ 2 đến 80 ký tự.")
    u = _required(username, "tên đăng nhập").lower()
    if not USERNAME_RE.match(u):
        raise ValidationError("Tên đăng nhập gồm 3–32 ký tự (chữ thường không dấu, số, '.', '_', '-'), bắt đầu bằng chữ hoặc số.")
    r = (role or "thukho").strip().lower()
    if r not in ROLE_NAMES:
        raise ValidationError("Vai trò không hợp lệ.")
    pw = password or ""
    if len(pw) < 6:
        raise ValidationError("Mật khẩu phải có ít nhất 6 ký tự.")
    if len(pw) > 128:
        raise ValidationError("Mật khẩu tối đa 128 ký tự.")
    if confirm_password is not None and pw != confirm_password:
        raise ValidationError("Mật khẩu xác nhận không khớp.")

    def tx():
        if conn.execute("SELECT 1 FROM users WHERE username = ?", (u,)).fetchone():
            raise Conflict("Tên đăng nhập '%s' đã tồn tại." % u)
        salt = secrets.token_hex(8)
        conn.execute(
            "INSERT INTO users(username, full_name, role, salt, pw_hash) VALUES (?, ?, ?, ?, ?)",
            (u, full_name, r, salt, hash_password(pw, salt)),
        )
        return {"username": u, "full_name": full_name, "role": r}
    return _run(conn, tx)


# ---------------------------------------------------------------- kiểm tra đầu vào
def _positive_int(value, field="Số lượng"):
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValidationError("%s phải là số nguyên." % field)
    if n <= 0:
        raise ValidationError("%s phải lớn hơn 0." % field)
    return n


def _signed_int(value, field="Lượng điều chỉnh"):
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValidationError("%s phải là số nguyên có dấu." % field)
    if n == 0:
        raise ValidationError("%s phải khác 0." % field)
    return n


def _required(value, field):
    v = (value or "").strip()
    if not v:
        raise ValidationError("Thiếu %s." % field)
    return v


def _check_sku_wh(conn, sku, warehouse, require_active=True):
    p = conn.execute("SELECT * FROM products WHERE sku = ?", (sku,)).fetchone()
    if p is None:
        raise NotFound("SKU %s không tồn tại." % sku)
    if require_active and not p["active"]:
        raise Conflict("SKU %s đã ngừng sử dụng." % sku)
    if conn.execute("SELECT 1 FROM warehouses WHERE id = ?", (warehouse,)).fetchone() is None:
        raise NotFound("Kho %s không tồn tại." % warehouse)
    conn.execute("INSERT OR IGNORE INTO stock(sku, warehouse) VALUES (?, ?)", (sku, warehouse))


# ---------------------------------------------------------------- ghi sự kiện + idempotency
def _payload_hash(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False)
                          .encode()).hexdigest()


def _idempotent_hit(conn, request_key, payload):
    """Nếu request_key đã dùng: cùng nội dung -> trả ID cũ; khác nội dung -> 409."""
    if not request_key:
        return None
    row = conn.execute("SELECT id, payload_hash FROM events WHERE request_key = ?",
                       (request_key,)).fetchone()
    if row is None:
        return None
    if row["payload_hash"] != _payload_hash(payload):
        raise Conflict("Mã yêu cầu %s đã được dùng với nội dung khác." % request_key)
    return row["id"]


def _non_neg_int(value, field="Số lượng"):
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValidationError("%s phải là số nguyên." % field)
    if n < 0:
        raise ValidationError("%s không được âm." % field)
    return n


def _check_location(conn, location_code, warehouse):
    code = (location_code or "").strip().upper()
    if not code:
        return None
    loc = conn.execute("SELECT * FROM locations WHERE code = ?", (code,)).fetchone()
    if loc is None:
        raise NotFound("Ô kệ %s không tồn tại." % code)
    if loc["warehouse"] != warehouse:
        raise ValidationError("Ô kệ %s thuộc kho %s, không thuộc kho %s."
                              % (code, loc["warehouse"], warehouse))
    return loc


def _append_event(conn, etype, sku, warehouse, d_phys, d_res, actor, reason, ref,
                  request_key=None, payload=None, location_code=None):
    cur = conn.execute(
        "INSERT INTO events(request_key, payload_hash, type, sku, warehouse, d_physical,"
        " d_reserved, actor, reason, ref, recorded_at, location_code)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (request_key or None, _payload_hash(payload) if request_key else None, etype, sku,
         warehouse, d_phys, d_res, actor, reason, ref, utc_now(), location_code or None))
    eid = cur.lastrowid
    conn.execute("UPDATE stock SET physical = physical + ?, reserved = reserved + ?,"
                 " last_event_id = ? WHERE sku = ? AND warehouse = ?",
                 (d_phys, d_res, eid, sku, warehouse))
    return eid


def _run(conn, fn):
    """Chạy fn trong giao dịch BEGIN IMMEDIATE, ánh xạ lỗi SQLite sang lỗi nghiệp vụ."""
    try:
        with transaction(conn):
            return fn()
    except sqlite3.OperationalError as e:
        if "locked" in str(e) or "busy" in str(e):
            raise Busy("Cơ sở dữ liệu đang bận, vui lòng thử lại.")
        raise
    except sqlite3.IntegrityError as e:
        raise Conflict("Vi phạm ràng buộc tồn kho: %s" % e)


# ---------------------------------------------------------------- UC-02 nhập kho và phân vị trí
def receive(conn, user, sku, warehouse, qty, doc_ref, reason="Nhập kho", request_key=None,
            location_code=None):
    require(user, "receive")
    sku, warehouse = _required(sku, "mã SKU").upper(), _required(warehouse, "mã kho").upper()
    qty = _positive_int(qty)
    doc_ref = _required(doc_ref, "số phiếu nhập")
    reason = _required(reason, "lý do")
    loc_code = (location_code or "").strip().upper() or None
    payload = {"op": "IN", "sku": sku, "wh": warehouse, "qty": qty, "ref": doc_ref}
    if loc_code:
        payload["loc"] = loc_code

    def tx():
        hit = _idempotent_hit(conn, request_key, payload)
        if hit:
            return hit
        _check_sku_wh(conn, sku, warehouse)
        if loc_code:
            loc = _check_location(conn, loc_code, warehouse)
            free = loc["capacity"] - loc["used_qty"]
            if qty > free:
                raise Conflict("Ô kệ %s không đủ sức chứa: cần %d, còn trống %d/%d."
                               % (loc_code, qty, free, loc["capacity"]))
            conn.execute("UPDATE locations SET used_qty = used_qty + ? WHERE code = ?",
                         (qty, loc_code))
        return _append_event(conn, "IN", sku, warehouse, qty, 0, user["username"], reason,
                             doc_ref, request_key, payload, location_code=loc_code)
    return _run(conn, tx)


# ---------------------------------------------------------------- UC-03 giữ chỗ
def reserve(conn, user, order_ref, sku, warehouse, qty, request_key=None, hold_minutes=30):
    require(user, "reserve")
    order_ref = _required(order_ref, "mã đơn").upper()
    sku, warehouse = _required(sku, "mã SKU").upper(), _required(warehouse, "mã kho").upper()
    qty = _positive_int(qty)
    hm = _non_neg_int(30 if hold_minutes is None or str(hold_minutes).strip() == "" else hold_minutes,
                      "Hạn giữ (phút)")
    payload = {"op": "RESERVE", "ref": order_ref, "sku": sku, "wh": warehouse, "qty": qty}

    def tx():
        hit = _idempotent_hit(conn, request_key, payload)
        if hit:
            return hit
        _check_sku_wh(conn, sku, warehouse)
        if conn.execute("SELECT 1 FROM orders WHERE ref = ?", (order_ref,)).fetchone():
            raise Conflict("Đơn %s đã có lượt giữ." % order_ref)
        # Khóa ghi BEGIN IMMEDIATE bảo đảm hai yêu cầu đồng thời không cùng đọc một giá trị
        # khả dụng; CHECK (physical >= reserved) của bảng stock là lớp chặn thứ hai.
        avail = conn.execute("SELECT physical - reserved FROM stock WHERE sku = ? AND"
                             " warehouse = ?", (sku, warehouse)).fetchone()[0]
        if avail < qty:
            raise Conflict("Không đủ tồn khả dụng: cần %d, còn %d." % (qty, avail))
        now = utc_now()
        exp = _utc_after(hm)
        conn.execute(
            "INSERT INTO orders(ref, sku, warehouse, qty, status, returned, created_at,"
            " updated_at, expires_at) VALUES (?, ?, ?, ?, 'RESERVED', 0, ?, ?, ?)",
            (order_ref, sku, warehouse, qty, now, now, exp),
        )
        return _append_event(conn, "RESERVE", sku, warehouse, 0, qty, user["username"],
                             "Giữ hàng cho đơn TMĐT", order_ref, request_key, payload)
    return _run(conn, tx)


def _get_order(conn, order_ref):
    o = conn.execute("SELECT * FROM orders WHERE ref = ?", (order_ref,)).fetchone()
    if o is None:
        raise NotFound("Không tìm thấy đơn %s." % order_ref)
    return o


# ---------------------------------------------------------------- UC-05 lấy hàng & xác nhận xuất
def ship(conn, user, order_ref, qty, request_key=None, expected_sku=None, location_code=None):
    require(user, "ship")
    order_ref = _required(order_ref, "mã đơn").upper()
    qty = _positive_int(qty)
    exp_sku = (expected_sku or "").strip().upper() or None
    loc_code = (location_code or "").strip().upper() or None
    payload = {"op": "OUT", "ref": order_ref, "qty": qty}

    def tx():
        hit = _idempotent_hit(conn, request_key, payload)
        if hit:
            return hit
        o = _get_order(conn, order_ref)
        if o["status"] != "RESERVED":
            raise Conflict("Đơn %s đang ở trạng thái %s, không thể xuất."
                           % (order_ref, STATUS_VI[o["status"]]))
        if exp_sku and exp_sku != o["sku"]:
            raise Conflict("Sai mã SKU khi lấy hàng: đơn %s cần %s, nhưng quét %s."
                           % (order_ref, o["sku"], exp_sku))
        if qty != o["qty"]:
            raise Conflict("Phải xuất đúng lượng đang giữ (%d)." % o["qty"])
        if loc_code:
            _check_location(conn, loc_code, o["warehouse"])
            conn.execute("UPDATE locations SET used_qty = MAX(0, used_qty - ?) WHERE code = ?",
                         (qty, loc_code))
        conn.execute("UPDATE orders SET status = 'SHIPPED', updated_at = ? WHERE ref = ?",
                     (utc_now(), order_ref))
        return _append_event(conn, "OUT", o["sku"], o["warehouse"], -qty, -qty,
                             user["username"], "Xuất kho theo đơn", order_ref, request_key,
                             payload, location_code=loc_code)
    return _run(conn, tx)


# ---------------------------------------------------------------- UC-04 hủy hoặc giải phóng lượt giữ
def cancel(conn, user, order_ref, qty, reason="Hủy đơn", request_key=None):
    require(user, "cancel")
    order_ref = _required(order_ref, "mã đơn").upper()
    qty = _positive_int(qty)
    reason = _required(reason, "lý do")
    payload = {"op": "RELEASE", "ref": order_ref, "qty": qty}

    def tx():
        hit = _idempotent_hit(conn, request_key, payload)
        if hit:
            return hit
        o = _get_order(conn, order_ref)
        if o["status"] != "RESERVED":
            raise Conflict("Đơn %s đang ở trạng thái %s, không thể hủy giữ."
                           % (order_ref, STATUS_VI[o["status"]]))
        if qty != o["qty"]:
            raise Conflict("Phải hủy đúng lượng đang giữ (%d)." % o["qty"])
        conn.execute("UPDATE orders SET status = 'CANCELLED', updated_at = ? WHERE ref = ?",
                     (utc_now(), order_ref))
        return _append_event(conn, "RELEASE", o["sku"], o["warehouse"], 0, -qty,
                             user["username"], reason, order_ref, request_key, payload)
    return _run(conn, tx)


def release_expired(conn, now_iso=None):
    """Tiến trình nền UC-04 (ExpiryWorker): giải phóng tự động mọi lượt giữ đã quá hạn."""
    now = now_iso or utc_now()
    due = conn.execute(
        "SELECT ref, qty FROM orders WHERE status = 'RESERVED'"
        " AND expires_at IS NOT NULL AND expires_at <= ?", (now,)
    ).fetchall()
    released = []
    for row in due:
        ref, qty = row["ref"], row["qty"]
        rk = "expiry-%s" % ref
        payload = {"op": "RELEASE", "ref": ref, "qty": qty}

        def tx(r=ref, q=qty, key=rk, pl=payload):
            if _idempotent_hit(conn, key, pl):
                return False
            o = conn.execute("SELECT * FROM orders WHERE ref = ?", (r,)).fetchone()
            if o is None or o["status"] != "RESERVED":
                return False
            conn.execute("UPDATE orders SET status = 'CANCELLED', updated_at = ? WHERE ref = ?",
                         (utc_now(), r))
            _append_event(conn, "RELEASE", o["sku"], o["warehouse"], 0, -q,
                          "scheduler", "Quá hạn giữ chỗ (tự động giải phóng)", r, key, pl)
            return True

        if _run(conn, tx):
            released.append(ref)
    return released


# ---------------------------------------------------------------- UC-06 kiểm định hàng hoàn
def return_goods(conn, user, order_ref, qty, passed_qc, reason, request_key=None):
    require(user, "return")
    order_ref = _required(order_ref, "mã đơn").upper()
    qty = _positive_int(qty)
    reason = _required(reason, "lý do")
    passed_qc = bool(passed_qc)
    etype = "RETURN_OK" if passed_qc else "RETURN_DAMAGED"
    payload = {"op": etype, "ref": order_ref, "qty": qty, "reason": reason}

    def tx():
        hit = _idempotent_hit(conn, request_key, payload)
        if hit:
            return hit
        o = _get_order(conn, order_ref)
        if o["status"] != "SHIPPED":
            raise Conflict("Chỉ nhận hoàn cho đơn đã xuất (đơn %s: %s)."
                           % (order_ref, STATUS_VI[o["status"]]))
        if o["returned"] + qty > o["qty"]:
            raise Conflict("Tổng lượng hoàn (%d) vượt lượng đã xuất (%d)."
                           % (o["returned"] + qty, o["qty"]))
        now = utc_now()
        conn.execute("UPDATE orders SET returned = returned + ?, updated_at = ? WHERE ref = ?",
                     (qty, now, order_ref))
        # Hoàn đạt QC: tăng tồn vật lý. Hoàn hỏng: chỉ ghi lịch sử, biến động tồn = 0.
        eid = _append_event(conn, etype, o["sku"], o["warehouse"], qty if passed_qc else 0,
                            0, user["username"], reason, order_ref, request_key, payload)
        conn.execute(
            "INSERT INTO return_inspections(order_ref, sku, warehouse, good_qty, damaged_qty,"
            " reason, inspector, inspected_at, ok_event_id, damaged_event_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (order_ref, o["sku"], o["warehouse"], qty if passed_qc else 0,
             0 if passed_qc else qty, reason, user["username"], now,
             eid if passed_qc else None, None if passed_qc else eid),
        )
        return eid
    return _run(conn, tx)


def inspect_return(conn, user, order_ref, good_qty, damaged_qty, reason, request_key=None):
    """UC-06 / MH-06: ghi nhận đồng thời lượng đạt QC và lượng hỏng trong một phiếu kiểm định."""
    require(user, "return")
    order_ref = _required(order_ref, "mã đơn").upper()
    gq = _non_neg_int(0 if str(good_qty or "").strip() == "" else good_qty, "Số lượng đạt QC")
    dq = _non_neg_int(0 if str(damaged_qty or "").strip() == "" else damaged_qty, "Số lượng hỏng")
    if gq + dq <= 0:
        raise ValidationError("Phải nhập ít nhất một trong hai: Số lượng đạt QC hoặc Số lượng hỏng (> 0).")
    reason = _required(reason, "lý do / mô tả lỗi")
    payload = {"op": "INSPECT", "ref": order_ref, "good": gq, "damaged": dq, "reason": reason}

    def tx():
        hit = _idempotent_hit(conn, request_key, payload)
        if hit:
            insp = conn.execute(
                "SELECT * FROM return_inspections WHERE ok_event_id = ? OR damaged_event_id = ?",
                (hit, hit),
            ).fetchone()
            s = get_stock(conn, insp["sku"], insp["warehouse"]) if insp else None
            return {
                "inspection_id": insp["id"] if insp else None,
                "ok_event_id": insp["ok_event_id"] if insp else hit,
                "damaged_event_id": insp["damaged_event_id"] if insp else None,
                "good_qty": gq, "damaged_qty": dq,
                "sku": insp["sku"] if insp else "", "warehouse": insp["warehouse"] if insp else "",
                "old_physical": (s["physical"] - gq) if s else 0,
                "new_physical": s["physical"] if s else 0,
            }
        o = _get_order(conn, order_ref)
        if o["status"] != "SHIPPED":
            raise Conflict("Chỉ kiểm định hoàn cho đơn đã xuất (đơn %s: %s)."
                           % (order_ref, STATUS_VI[o["status"]]))
        total = gq + dq
        if o["returned"] + total > o["qty"]:
            raise Conflict("Tổng lượng hoàn (%d + %d + %d = %d) vượt lượng đã xuất (%d)."
                           % (o["returned"], gq, dq, o["returned"] + total, o["qty"]))
        old_phys = conn.execute("SELECT physical FROM stock WHERE sku = ? AND warehouse = ?",
                                (o["sku"], o["warehouse"])).fetchone()[0]
        now = utc_now()
        conn.execute("UPDATE orders SET returned = returned + ?, updated_at = ? WHERE ref = ?",
                     (total, now, order_ref))
        ok_eid = dmg_eid = None
        if gq > 0:
            ok_eid = _append_event(conn, "RETURN_OK", o["sku"], o["warehouse"], gq, 0,
                                   user["username"], reason, order_ref, request_key, payload)
        if dq > 0:
            dmg_rk = (request_key + ":dmg") if (request_key and gq > 0) else request_key
            dmg_eid = _append_event(conn, "RETURN_DAMAGED", o["sku"], o["warehouse"], 0, 0,
                                    user["username"], reason, order_ref, dmg_rk, payload)
        cur = conn.execute(
            "INSERT INTO return_inspections(order_ref, sku, warehouse, good_qty, damaged_qty,"
            " reason, inspector, inspected_at, ok_event_id, damaged_event_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (order_ref, o["sku"], o["warehouse"], gq, dq, reason, user["username"], now,
             ok_eid, dmg_eid),
        )
        return {
            "inspection_id": cur.lastrowid,
            "ok_event_id": ok_eid,
            "damaged_event_id": dmg_eid,
            "good_qty": gq, "damaged_qty": dq,
            "sku": o["sku"], "warehouse": o["warehouse"],
            "old_physical": old_phys,
            "new_physical": old_phys + gq,
        }
    return _run(conn, tx)


def list_inspections(conn, limit=20):
    return conn.execute(
        "SELECT * FROM return_inspections ORDER BY id DESC LIMIT ?", (int(limit),)
    ).fetchall()


# ---------------------------------------------------------------- UC-08 điều chỉnh
def adjust(conn, user, sku, warehouse, delta, reason, doc_ref, request_key=None):
    require(user, "adjust")
    sku, warehouse = _required(sku, "mã SKU").upper(), _required(warehouse, "mã kho").upper()
    delta = _signed_int(delta)
    reason = _required(reason, "lý do điều chỉnh")
    doc_ref = _required(doc_ref, "số biên bản")
    payload = {"op": "ADJUST", "sku": sku, "wh": warehouse, "delta": delta, "ref": doc_ref}

    def tx():
        hit = _idempotent_hit(conn, request_key, payload)
        if hit:
            return hit
        _check_sku_wh(conn, sku, warehouse, require_active=False)
        s = conn.execute("SELECT physical, reserved FROM stock WHERE sku = ? AND warehouse = ?",
                         (sku, warehouse)).fetchone()
        if s["physical"] + delta < s["reserved"]:
            raise Conflict("Sau điều chỉnh tồn vật lý (%d) sẽ nhỏ hơn lượng đang giữ (%d)."
                           % (s["physical"] + delta, s["reserved"]))
        return _append_event(conn, "ADJUST", sku, warehouse, delta, 0, user["username"],
                             reason, doc_ref, request_key, payload)
    return _run(conn, tx)


# ---------------------------------------------------------------- UC-01 danh mục SKU, kho, vị trí
def add_product(conn, user, sku, name, uom="Cái"):
    require(user, "catalog")
    sku = _required(sku, "mã SKU").upper()
    name = _required(name, "tên sản phẩm")
    uom = (uom or "Cái").strip() or "Cái"

    def tx():
        if conn.execute("SELECT 1 FROM products WHERE sku = ?", (sku,)).fetchone():
            raise Conflict("SKU %s đã tồn tại." % sku)
        conn.execute("INSERT INTO products(sku, name, uom) VALUES (?, ?, ?)", (sku, name, uom))
        conn.execute("INSERT INTO stock(sku, warehouse) SELECT ?, id FROM warehouses", (sku,))
        return sku
    return _run(conn, tx)


def add_warehouse(conn, user, wh_id, name, address=""):
    require(user, "catalog")
    wh_id = _required(wh_id, "mã kho").upper()
    name = _required(name, "tên kho")
    address = (address or "").strip()

    def tx():
        if conn.execute("SELECT 1 FROM warehouses WHERE id = ?", (wh_id,)).fetchone():
            raise Conflict("Kho %s đã tồn tại." % wh_id)
        conn.execute("INSERT INTO warehouses(id, name, address) VALUES (?, ?, ?)",
                     (wh_id, name, address))
        conn.execute("INSERT OR IGNORE INTO stock(sku, warehouse) SELECT sku, ? FROM products",
                     (wh_id,))
        return wh_id
    return _run(conn, tx)


def add_location(conn, user, warehouse, zone_code, bin_code, capacity):
    require(user, "catalog")
    warehouse = _required(warehouse, "mã kho").upper()
    zone_code = _required(zone_code, "mã vùng").upper()
    bin_code = _required(bin_code, "mã ô kệ").upper()
    capacity = _positive_int(capacity, "Sức chứa ô kệ")
    code = "%s-%s-%s" % (warehouse, zone_code, bin_code)

    def tx():
        if conn.execute("SELECT 1 FROM warehouses WHERE id = ?", (warehouse,)).fetchone() is None:
            raise NotFound("Kho %s không tồn tại." % warehouse)
        if conn.execute("SELECT 1 FROM locations WHERE code = ?", (code,)).fetchone():
            raise Conflict("Ô kệ %s đã tồn tại." % code)
        conn.execute(
            "INSERT INTO locations(code, warehouse, zone_code, bin_code, capacity, used_qty)"
            " VALUES (?, ?, ?, ?, ?, 0)",
            (code, warehouse, zone_code, bin_code, capacity),
        )
        return code
    return _run(conn, tx)


def list_locations(conn, warehouse=""):
    sql = "SELECT *, capacity - used_qty AS free_qty FROM locations"
    args = []
    if warehouse:
        sql += " WHERE warehouse = ?"
        args.append(warehouse.strip().upper())
    return conn.execute(sql + " ORDER BY warehouse, code", args).fetchall()


def rename_product(conn, user, sku, name):
    require(user, "catalog")
    sku = _required(sku, "mã SKU").upper()
    name = _required(name, "tên sản phẩm")

    def tx():
        if conn.execute("UPDATE products SET name = ? WHERE sku = ?", (name, sku)).rowcount != 1:
            raise NotFound("SKU %s không tồn tại." % sku)
        return sku
    return _run(conn, tx)


def set_product_active(conn, user, sku, active):
    """Ngừng sử dụng = xóa mềm. Chặn khi SKU còn tồn vật lý ở bất kỳ kho nào (BR-11)."""
    require(user, "catalog")
    sku = _required(sku, "mã SKU").upper()

    def tx():
        if conn.execute("SELECT 1 FROM products WHERE sku = ?", (sku,)).fetchone() is None:
            raise NotFound("SKU %s không tồn tại." % sku)
        if not active:
            left = conn.execute("SELECT COALESCE(SUM(physical), 0) FROM stock WHERE sku = ?",
                                (sku,)).fetchone()[0]
            if left > 0:
                raise Conflict("SKU %s còn %d đơn vị tồn vật lý, không thể ngừng sử dụng."
                               % (sku, left))
        conn.execute("UPDATE products SET active = ? WHERE sku = ?", (1 if active else 0, sku))
        return sku
    return _run(conn, tx)


# ---------------------------------------------------------------- truy vấn (phía đọc - CQRS)
STATUS_VI = {"RESERVED": "đang giữ", "SHIPPED": "đã xuất", "CANCELLED": "đã hủy"}
EVENT_VI = {"IN": "Nhập kho", "RESERVE": "Giữ hàng", "RELEASE": "Hủy giữ", "OUT": "Xuất kho",
            "RETURN_OK": "Hoàn đạt QC", "RETURN_DAMAGED": "Hoàn hỏng", "ADJUST": "Điều chỉnh"}


def list_warehouses(conn):
    return conn.execute("SELECT * FROM warehouses ORDER BY id").fetchall()


def list_products(conn, include_inactive=True):
    sql = "SELECT * FROM products" + ("" if include_inactive else " WHERE active = 1")
    return conn.execute(sql + " ORDER BY sku").fetchall()


def list_stock(conn, user, q="", warehouse="", include_inactive=False):
    require(user, "view_stock")
    sql = ("SELECT s.sku, p.name, p.active, s.warehouse, s.physical, s.reserved,"
           " s.physical - s.reserved AS available, s.last_event_id FROM stock s"
           " JOIN products p ON p.sku = s.sku WHERE 1=1")
    args = []
    if q:
        sql += " AND (s.sku LIKE ? OR p.name LIKE ?)"
        args += ["%" + q.strip() + "%"] * 2
    if warehouse:
        sql += " AND s.warehouse = ?"
        args.append(warehouse.upper())
    if not include_inactive:
        sql += " AND p.active = 1"
    return conn.execute(sql + " ORDER BY s.sku, s.warehouse", args).fetchall()


def get_stock(conn, sku, warehouse):
    return conn.execute("SELECT physical, reserved, physical - reserved AS available,"
                        " last_event_id FROM stock WHERE sku = ? AND warehouse = ?",
                        (sku.upper(), warehouse.upper())).fetchone()


def list_orders(conn, status=None, q="", warehouse=""):
    sql = "SELECT * FROM orders WHERE 1=1"
    args = []
    if status:
        sql += " AND status = ?"
        args.append(status.strip().upper())
    if warehouse:
        sql += " AND warehouse = ?"
        args.append(warehouse.strip().upper())
    if q:
        sql += " AND (ref LIKE ? OR sku LIKE ?)"
        args += ["%" + q.strip().upper() + "%"] * 2
    return conn.execute(sql + " ORDER BY updated_at DESC", args).fetchall()


def get_order(conn, order_ref):
    return conn.execute("SELECT * FROM orders WHERE ref = ?",
                        ((order_ref or "").upper(),)).fetchone()


def list_events(conn, user, sku="", warehouse="", actor="", ref="", etype="",
                date_from="", date_to="", limit=500):
    require(user, "view_history")
    sql = "SELECT * FROM events WHERE 1=1"
    args = []
    for col, val in (("sku", sku), ("warehouse", warehouse), ("ref", ref), ("type", etype)):
        if val:
            sql += " AND %s = ?" % col
            args.append(val.strip().upper())
    if actor:
        sql += " AND actor = ?"
        args.append(actor.strip())
    if date_from:
        sql += " AND recorded_at >= ?"
        df = date_from.strip()
        args.append(df if "T" in df else df + "T00:00:00")
    if date_to:
        sql += " AND recorded_at <= ?"
        dt = date_to.strip()
        args.append(dt if "T" in dt else dt + "T23:59:59.999999Z")
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    return conn.execute(sql, args).fetchall()


def dashboard_stats(conn):
    one = lambda sql, args=(): conn.execute(sql, args).fetchone()[0]
    soon = _utc_after(15)
    return {
        "active_skus": one("SELECT COUNT(*) FROM products WHERE active = 1"),
        "active_reservations": one("SELECT COUNT(*) FROM orders WHERE status = 'RESERVED'"),
        "expiring_soon": one(
            "SELECT COUNT(*) FROM orders WHERE status = 'RESERVED'"
            " AND expires_at IS NOT NULL AND expires_at <= ?", (soon,)
        ),
        "pending_qc_orders": one(
            "SELECT COUNT(*) FROM orders WHERE status = 'SHIPPED' AND returned < qty"
        ),
        "events": one("SELECT COUNT(*) FROM events"),
        "returns": one("SELECT COUNT(*) FROM events WHERE type LIKE 'RETURN_%'"),
    }


def qc_stats(conn):
    one = lambda sql: conn.execute(sql).fetchone()[0]
    total_returned = one("SELECT COALESCE(SUM(returned), 0) FROM orders")
    ok_units = one("SELECT COALESCE(SUM(d_physical), 0) FROM events WHERE type = 'RETURN_OK'")
    damaged_units = max(0, total_returned - ok_units)
    return {
        "eligible_orders": one("SELECT COUNT(*) FROM orders WHERE status = 'SHIPPED' AND returned < qty"),
        "ok_events": one("SELECT COUNT(*) FROM events WHERE type = 'RETURN_OK'"),
        "damaged_events": one("SELECT COUNT(*) FROM events WHERE type = 'RETURN_DAMAGED'"),
        "ok_units": ok_units,
        "damaged_units": damaged_units,
        "total_returned": total_returned,
        "pass_rate": round(ok_units * 100.0 / total_returned, 1) if total_returned else None,
    }


def oms_stats(conn):
    one = lambda sql, args=(): conn.execute(sql, args).fetchone()[0]
    now = utc_now()
    return {
        "total_ats": one("SELECT COALESCE(SUM(s.physical - s.reserved), 0) FROM stock s"
                         " JOIN products p ON p.sku = s.sku WHERE p.active = 1"),
        "reserved_orders": one("SELECT COUNT(*) FROM orders WHERE status = 'RESERVED'"),
        "reserved_units": one("SELECT COALESCE(SUM(qty), 0) FROM orders WHERE status = 'RESERVED'"),
        "expired_orders": one(
            "SELECT COUNT(*) FROM orders WHERE status = 'RESERVED'"
            " AND expires_at IS NOT NULL AND expires_at <= ?", (now,)
        ),
        "shipped_orders": one("SELECT COUNT(*) FROM orders WHERE status = 'SHIPPED'"),
        "cancelled_orders": one("SELECT COUNT(*) FROM orders WHERE status = 'CANCELLED'"),
    }


# ---------------------------------------------------------------- UC-07 snapshot, replay và đối soát
def create_snapshot(conn, user, sku=None, warehouse=None):
    """Chốt ảnh chụp số dư (balance_snapshot) tại last_event_id hiện tại."""
    require(user, "reconcile")
    sku_f = (sku or "").strip().upper()
    wh_f = (warehouse or "").strip().upper()

    def tx():
        sql = "SELECT sku, warehouse, physical, reserved, last_event_id FROM stock WHERE last_event_id IS NOT NULL"
        args = []
        if sku_f:
            sql += " AND sku = ?"
            args.append(sku_f)
        if wh_f:
            sql += " AND warehouse = ?"
            args.append(wh_f)
        rows = conn.execute(sql, args).fetchall()
        now = utc_now()
        created = 0
        for r in rows:
            cur = conn.execute(
                "INSERT OR IGNORE INTO snapshots(sku, warehouse, as_of_event_id, physical,"
                " reserved, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (r["sku"], r["warehouse"], r["last_event_id"], r["physical"], r["reserved"], now),
            )
            created += cur.rowcount
        return created
    return _run(conn, tx)


def list_snapshots(conn, sku="", warehouse="", limit=20):
    sql = "SELECT * FROM snapshots WHERE 1=1"
    args = []
    if sku:
        sql += " AND sku = ?"
        args.append(sku.strip().upper())
    if warehouse:
        sql += " AND warehouse = ?"
        args.append(warehouse.strip().upper())
    sql += " ORDER BY as_of_event_id DESC LIMIT ?"
    args.append(int(limit))
    return conn.execute(sql, args).fetchall()


def replay(conn, sku, warehouse, at_event_id=None):
    """Tái tạo số dư (physical, reserved) tại mốc Event ID: ưu tiên lấy snapshot gần nhất
    trước hoặc tại mốc rồi cộng các biến động sau snapshot (UC-07 / QAS-6)."""
    sku_u, wh_u = sku.upper(), warehouse.upper()
    if at_event_id is not None:
        snap = conn.execute(
            "SELECT id, as_of_event_id, physical, reserved FROM snapshots"
            " WHERE sku = ? AND warehouse = ? AND as_of_event_id <= ?"
            " ORDER BY as_of_event_id DESC LIMIT 1",
            (sku_u, wh_u, int(at_event_id)),
        ).fetchone()
    else:
        snap = conn.execute(
            "SELECT id, as_of_event_id, physical, reserved FROM snapshots"
            " WHERE sku = ? AND warehouse = ?"
            " ORDER BY as_of_event_id DESC LIMIT 1",
            (sku_u, wh_u),
        ).fetchone()
    base_phys = snap["physical"] if snap else 0
    base_res = snap["reserved"] if snap else 0
    after_id = snap["as_of_event_id"] if snap else 0

    sql = ("SELECT COALESCE(SUM(d_physical), 0), COALESCE(SUM(d_reserved), 0), COUNT(*)"
           " FROM events WHERE sku = ? AND warehouse = ?")
    args = [sku_u, wh_u]
    if after_id:
        sql += " AND id > ?"
        args.append(after_id)
    if at_event_id is not None:
        sql += " AND id <= ?"
        args.append(int(at_event_id))
    d_phys, d_res, n = conn.execute(sql, args).fetchone()
    return {
        "physical": base_phys + d_phys,
        "reserved": base_res + d_res,
        "events_applied": n,
        "snapshot_id": snap["id"] if snap else None,
        "snapshot_event_id": after_id if snap else None,
    }


def reconcile(conn, user, sku, warehouse, at_event_id, counted):
    """Đối soát chỉ đọc: chênh lệch = số kiểm kê - số dư tái tạo tại mốc."""
    require(user, "reconcile")
    sku, warehouse = _required(sku, "mã SKU").upper(), _required(warehouse, "mã kho").upper()
    if conn.execute("SELECT 1 FROM stock WHERE sku = ? AND warehouse = ?",
                    (sku, warehouse)).fetchone() is None:
        raise NotFound("Không có dữ liệu tồn cho %s tại %s." % (sku, warehouse))
    at = _positive_int(at_event_id, "Event ID mốc")
    if at > (conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]):
        raise NotFound("Event ID %d chưa tồn tại." % at)
    try:
        counted = int(str(counted).strip())
    except (TypeError, ValueError):
        raise ValidationError("Số kiểm kê phải là số nguyên.")
    if counted < 0:
        raise ValidationError("Số kiểm kê không được âm.")
    t0 = time.perf_counter()
    r = replay(conn, sku, warehouse, at)
    r["elapsed_ms"] = (time.perf_counter() - t0) * 1000
    r.update({"sku": sku, "warehouse": warehouse, "at_event_id": at, "counted": counted,
              "difference": counted - r["physical"]})
    return r
