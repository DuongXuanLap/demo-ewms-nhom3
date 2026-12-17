"""database.py - Tầng dữ liệu của bản demo EWMS.

Trách nhiệm (tương ứng Balance & Ledger + infrastructure ở kiến trúc mục tiêu):
  * tạo lược đồ, chỉ mục, trigger bảo vệ sổ cái;
  * mở kết nối SQLite và giao dịch ghi BEGIN IMMEDIATE;
  * nạp dữ liệu mẫu (2 kho, 2 SKU, 3 tài khoản).

Chỉ dùng thư viện chuẩn của Python 3.
"""
import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(BASE_DIR, "ewms.sqlite3")

SCHEMA = """
CREATE TABLE IF NOT EXISTS warehouses (
    id      TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS products (
    sku     TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    uom     TEXT NOT NULL DEFAULT 'Cái',
    active  INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

-- Vị trí lưu trữ (Vùng / Ô kệ và sức chứa - UC-01, UC-02).
CREATE TABLE IF NOT EXISTS locations (
    code      TEXT PRIMARY KEY,
    warehouse TEXT NOT NULL REFERENCES warehouses(id),
    zone_code TEXT NOT NULL,
    bin_code  TEXT NOT NULL,
    capacity  INTEGER NOT NULL CHECK (capacity > 0),
    used_qty  INTEGER NOT NULL DEFAULT 0 CHECK (used_qty >= 0 AND used_qty <= capacity)
);

-- Số dư hiện tại (read model). Bất biến tồn được đặt ở tầng dữ liệu:
-- 0 <= reserved <= physical  (BR-01: không giữ vượt tồn, không xuất âm).
CREATE TABLE IF NOT EXISTS stock (
    sku            TEXT NOT NULL REFERENCES products(sku),
    warehouse      TEXT NOT NULL REFERENCES warehouses(id),
    physical       INTEGER NOT NULL DEFAULT 0,
    reserved       INTEGER NOT NULL DEFAULT 0,
    last_event_id  INTEGER,
    PRIMARY KEY (sku, warehouse),
    CHECK (reserved >= 0),
    CHECK (physical >= reserved)
);

-- Đơn TMĐT được giữ hàng (Stock Reservation - UC-03, UC-04, UC-05).
CREATE TABLE IF NOT EXISTS orders (
    ref        TEXT PRIMARY KEY,
    sku        TEXT NOT NULL REFERENCES products(sku),
    warehouse  TEXT NOT NULL REFERENCES warehouses(id),
    qty        INTEGER NOT NULL CHECK (qty > 0),
    status     TEXT NOT NULL CHECK (status IN ('RESERVED', 'SHIPPED', 'CANCELLED')),
    returned   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT,
    CHECK (returned >= 0 AND returned <= qty)
);

-- Sổ cái sự kiện bất biến (Event Store). Chỉ ghi bổ sung.
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    request_key   TEXT UNIQUE,
    payload_hash  TEXT,
    type          TEXT NOT NULL,
    sku           TEXT NOT NULL,
    warehouse     TEXT NOT NULL,
    d_physical    INTEGER NOT NULL,
    d_reserved    INTEGER NOT NULL,
    actor         TEXT NOT NULL,
    reason        TEXT NOT NULL,
    ref           TEXT,
    recorded_at   TEXT NOT NULL,
    location_code TEXT
);

CREATE INDEX IF NOT EXISTS ix_events_sku_wh_id ON events (sku, warehouse, id);
CREATE INDEX IF NOT EXISTS ix_events_ref ON events (ref);

CREATE TRIGGER IF NOT EXISTS trg_events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only: UPDATE is not allowed');
END;

CREATE TRIGGER IF NOT EXISTS trg_events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only: DELETE is not allowed');
END;

-- Phiếu kiểm định hàng hoàn (UC-06 / MH-06: nhập đồng thời lượng đạt và hỏng).
CREATE TABLE IF NOT EXISTS return_inspections (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    order_ref        TEXT NOT NULL REFERENCES orders(ref),
    sku              TEXT NOT NULL,
    warehouse        TEXT NOT NULL,
    good_qty         INTEGER NOT NULL DEFAULT 0 CHECK (good_qty >= 0),
    damaged_qty      INTEGER NOT NULL DEFAULT 0 CHECK (damaged_qty >= 0),
    reason           TEXT NOT NULL,
    inspector        TEXT NOT NULL,
    inspected_at     TEXT NOT NULL,
    ok_event_id      INTEGER,
    damaged_event_id INTEGER,
    CHECK (good_qty + damaged_qty > 0)
);

-- Ảnh chụp số dư phục vụ tái dựng nhanh & đối soát (UC-07 / MH-08).
CREATE TABLE IF NOT EXISTS snapshots (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    sku            TEXT NOT NULL,
    warehouse      TEXT NOT NULL,
    as_of_event_id INTEGER NOT NULL,
    physical       INTEGER NOT NULL,
    reserved       INTEGER NOT NULL,
    created_at     TEXT NOT NULL,
    UNIQUE (sku, warehouse, as_of_event_id)
);

CREATE INDEX IF NOT EXISTS ix_snapshots_sku_wh_eid ON snapshots (sku, warehouse, as_of_event_id);

CREATE TABLE IF NOT EXISTS users (
    username   TEXT PRIMARY KEY,
    full_name  TEXT NOT NULL,
    role       TEXT NOT NULL CHECK (role IN ('thukho', 'quanly', 'kiemtoan', 'qc', 'oms')),
    salt       TEXT NOT NULL,
    pw_hash    TEXT NOT NULL
);
"""

WAREHOUSES = [
    ("K01", "Kho Hà Nội", "KCN Quang Minh, Hà Nội"),
    ("K02", "Kho TP. Hồ Chí Minh", "KCN Tân Bình, TP.HCM"),
]
PRODUCTS = [
    ("SP-9988", "Tai nghe Bluetooth X1", "Cái"),
    ("SP-1203", "Ốp lưng điện thoại A5", "Cái"),
]
LOCATIONS = [
    ("K01-A-01-01", "K01", "A", "01-01", 500),
    ("K01-A-03-02", "K01", "A", "03-02", 60),
    ("K02-A-01-01", "K02", "A", "01-01", 500),
    ("K02-B-02-01", "K02", "B", "02-01", 100),
]
# (tên đăng nhập, họ tên hiển thị, vai trò, mật khẩu mẫu)
USERS = [
    ("quanly", "Quản lý kho", "quanly", "quanly123"),
    ("thukho", "Nhân viên kho (Thủ kho)", "thukho", "thukho123"),
    ("qc01", "Nhân viên QC", "qc", "qc01123"),
    ("kiemtoan", "Kiểm toán viên", "kiemtoan", "kiemtoan123"),
    ("oms", "Hệ thống đơn hàng (OMS)", "oms", "oms123"),
]
# Tồn đầu kỳ, ghi qua sự kiện nhập để sổ cái luôn khớp số dư.
OPENING_STOCK = [("SP-9988", "K01", 10), ("SP-9988", "K02", 42),
                 ("SP-1203", "K01", 250), ("SP-1203", "K02", 0)]


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()


def connect(path=None):
    """Mở kết nối ở chế độ autocommit; giao dịch được mở tường minh bằng transaction()."""
    conn = sqlite3.connect(path or DEFAULT_DB, timeout=5, isolation_level=None,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def transaction(conn):
    """BEGIN IMMEDIATE: lấy khóa ghi ngay từ đầu để tuần tự hóa các lệnh ghi
    cạnh tranh (tương đương SELECT ... FOR UPDATE ở PostgreSQL)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _migrate_users(conn):
    """Nâng cấp ràng buộc vai trò bảng users nếu đang dùng tệp SQLite cũ."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'users'"
    ).fetchone()
    if row and ("'qc'" not in row[0] or "'oms'" not in row[0]):
        with transaction(conn):
            conn.execute("""
                CREATE TABLE users_new (
                    username   TEXT PRIMARY KEY,
                    full_name  TEXT NOT NULL,
                    role       TEXT NOT NULL CHECK (role IN ('thukho', 'quanly', 'kiemtoan', 'qc', 'oms')),
                    salt       TEXT NOT NULL,
                    pw_hash    TEXT NOT NULL
                )
            """)
            conn.execute("INSERT INTO users_new SELECT username, full_name, role, salt, pw_hash FROM users")
            conn.execute("DROP TABLE users")
            conn.execute("ALTER TABLE users_new RENAME TO users")


def _ensure_default_users(conn):
    """Bảo đảm các tài khoản mẫu mặc định đều có mặt (không ghi đè tài khoản sẵn có)."""
    with transaction(conn):
        for username, full_name, role, password in USERS:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone() is None:
                salt = secrets.token_hex(8)
                conn.execute("INSERT INTO users VALUES (?, ?, ?, ?, ?)",
                             (username, full_name, role, salt, hash_password(password, salt)))


def _has_column(conn, table, col):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
    return col in cols


def _migrate_schema(conn):
    """Nâng cấp an toàn tệp SQLite cũ mà không mất dữ liệu."""
    _migrate_users(conn)
    alters = [
        ("warehouses", "address", "ALTER TABLE warehouses ADD COLUMN address TEXT NOT NULL DEFAULT ''"),
        ("products", "uom", "ALTER TABLE products ADD COLUMN uom TEXT NOT NULL DEFAULT 'Cái'"),
        ("orders", "expires_at", "ALTER TABLE orders ADD COLUMN expires_at TEXT"),
        ("events", "location_code", "ALTER TABLE events ADD COLUMN location_code TEXT"),
    ]
    for tbl, col, sql in alters:
        if not _has_column(conn, tbl, col):
            conn.execute(sql)
    conn.execute("CREATE INDEX IF NOT EXISTS ix_orders_status_exp ON orders (status, expires_at)")


def _ensure_default_locations(conn):
    """Nạp các ô kệ mẫu cho kho sẵn có nếu bảng locations đang trống."""
    if conn.execute("SELECT COUNT(*) FROM locations").fetchone()[0] == 0:
        with transaction(conn):
            for code, wh, zone, bcode, cap in LOCATIONS:
                if conn.execute("SELECT 1 FROM warehouses WHERE id = ?", (wh,)).fetchone():
                    conn.execute(
                        "INSERT OR IGNORE INTO locations(code, warehouse, zone_code, bin_code, capacity)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (code, wh, zone, bcode, cap),
                    )


def init_db(path=None, seed=True):
    conn = connect(path)
    conn.executescript(SCHEMA)
    _migrate_schema(conn)
    if seed:
        if conn.execute("SELECT COUNT(*) FROM warehouses").fetchone()[0] == 0:
            _seed(conn)
        else:
            _ensure_default_users(conn)
            _ensure_default_locations(conn)
    return conn


def _seed(conn):
    with transaction(conn):
        conn.executemany("INSERT INTO warehouses(id, name, address) VALUES (?, ?, ?)", WAREHOUSES)
        conn.executemany("INSERT INTO products(sku, name, uom) VALUES (?, ?, ?)", PRODUCTS)
        conn.executemany(
            "INSERT INTO locations(code, warehouse, zone_code, bin_code, capacity) VALUES (?, ?, ?, ?, ?)",
            LOCATIONS,
        )
        for username, full_name, role, password in USERS:
            salt = secrets.token_hex(8)
            conn.execute("INSERT INTO users VALUES (?, ?, ?, ?, ?)",
                         (username, full_name, role, salt, hash_password(password, salt)))
        for sku, wh, qty in OPENING_STOCK:
            conn.execute("INSERT INTO stock(sku, warehouse) VALUES (?, ?)", (sku, wh))
            if qty:
                cur = conn.execute(
                    "INSERT INTO events(type, sku, warehouse, d_physical, d_reserved, actor,"
                    " reason, ref, recorded_at) VALUES ('IN', ?, ?, ?, 0, 'system',"
                    " 'Tồn đầu kỳ', 'PN-00', ?)", (sku, wh, qty, utc_now()))
                conn.execute("UPDATE stock SET physical = ?, last_event_id = ?"
                             " WHERE sku = ? AND warehouse = ?", (qty, cur.lastrowid, sku, wh))
