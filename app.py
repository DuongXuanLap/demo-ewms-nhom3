"""app.py - Máy chủ HTTP và giao diện của bản demo EWMS.

Tương ứng Client + API Gateway ở kiến trúc mục tiêu: đăng nhập, phiên, token biểu mẫu
(chống CSRF), định tuyến, hiển thị và ánh xạ lỗi nghiệp vụ sang mã HTTP
(400, 401, 403, 404, 409, 503).

Chạy:   py -3 app.py            (Windows)   hoặc   python3 app.py
        py -3 app.py --reset    xóa dữ liệu và tạo lại dữ liệu mẫu
Mở:     http://127.0.0.1:8000
"""
import argparse
import csv
import html
import io
import json
import os
import secrets
import sys
import threading
import time
import uuid
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import database
import inventory as inv

HOST, PORT = "127.0.0.1", 8000
DB_PATH = database.DEFAULT_DB
SESSIONS = {}           # sid -> {"user": {...}, "csrf": str}
LOGIN_FAILS = {}        # username -> [số lần sai, thời điểm khóa đến]
MAX_FAILS, LOCK_SECONDS = 5, 15 * 60

E = lambda v: html.escape("" if v is None else str(v))

NAV = [
    ("/", "Tổng quan tồn kho", "view_stock"),
    ("/catalog", "Danh mục SKU / Kho", "catalog"),
    ("/inbound", "Nhập kho", "receive"),
    ("/outbound", "Giữ hàng & Xuất kho", "view_outbound"),
    ("/orders", "Đơn hàng", "view_orders"),
    ("/returns", "Hàng hoàn & QC", "return"),
    ("/history", "Lịch sử sự kiện", "view_history"),
    ("/reconcile", "Đối soát kiểm kê", "reconcile"),
    ("/adjust", "Điều chỉnh tồn", "adjust"),
    ("/api-docs", "API cho hệ thống OMS", "api_docs"),
]

ROLE_NAV = {
    "qc": [
        ("/returns", "Kiểm định hàng hoàn (QC)", "return"),
        ("/orders", "Đơn hàng đã xuất", "view_orders"),
        ("/", "Tổng quan tồn kho", "view_stock"),
        ("/history", "Lịch sử kiểm định", "view_history"),
    ],
    "oms": [
        ("/outbound", "Giữ hàng & Hủy giữ (OMS)", "view_outbound"),
        ("/orders", "Theo dõi đơn hàng", "view_orders"),
        ("/", "Tồn khả dụng (ATS)", "view_stock"),
        ("/api-docs", "API cho hệ thống OMS", "api_docs"),
        ("/history", "Lịch sử sự kiện", "view_history"),
    ],
}

ROLE_BRAND = {
    "qc": "EWMS · Phân hệ Kiểm định chất lượng (QC)",
    "oms": "EWMS · Cổng Hệ thống Đơn hàng (OMS)",
}

ROLE_HOME = {
    "qc": "/returns",
    "oms": "/outbound",
}

CSS = """
*{box-sizing:border-box}body{margin:0;font-family:"Segoe UI",Roboto,Arial,sans-serif;
background:#f4f6f9;color:#1f2937;font-size:15px}
header{background:#3b5a80;color:#fff;padding:12px 22px;display:flex;justify-content:space-between;
align-items:center}header b{font-size:18px}header form{display:inline}
header button{background:none;border:1px solid #fff8;color:#fff;border-radius:4px;padding:4px 10px;
cursor:pointer}
body.role-qc header{background:#0f766e}body.role-qc nav a.on,body.role-qc button.p{background:#0f766e}
body.role-qc button.p:hover:not(:disabled){background:#115e59}
body.role-oms header{background:#4338ca}body.role-oms nav a.on,body.role-oms button.p{background:#4338ca}
body.role-oms button.p:hover:not(:disabled){background:#3730a3}
.role-badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;
letter-spacing:.3px;background:#fff2;border:1px solid #fff5;margin-right:8px;vertical-align:middle}
.banner{background:#fff;border:1px solid #cfd6e0;border-left:4px solid #3b5a80;border-radius:6px;
padding:11px 14px;margin-bottom:16px;font-size:14px;color:#374151}
body.role-qc .banner{border-left-color:#0f766e;background:#f0fdfa}
body.role-oms .banner{border-left-color:#4338ca;background:#eef2ff}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.chip{background:#eef2f7;border:1px solid #cbd5e1;color:#1f2937;border-radius:999px;
padding:4px 10px;font-size:12px;cursor:pointer}
.chip:hover{background:#dce4f0}
.chip.ok-chip{background:#ecfdf5;border-color:#6ee7b7;color:#065f46}
.chip.bad-chip{background:#fef2f2;border-color:#fca5a5;color:#991b1b}
.tag.RETURN_OK{background:#dcfce7;color:#14532d}.tag.RETURN_DAMAGED{background:#fee2e2;color:#991b1b}
.tag.RESERVE{background:#fef3c7;color:#92400e}.tag.RELEASE{background:#f3f4f6;color:#4b5563}
.m-badge{display:inline-block;padding:2px 7px;border-radius:4px;font-size:12px;font-weight:700;
font-family:Consolas,monospace}
.m-get{background:#dbeafe;color:#1d4ed8}.m-post{background:#dcfce7;color:#15803d}
pre.json-out{background:#0f172a;color:#e2e8f0;padding:12px 14px;border-radius:6px;overflow:auto;
font-size:13px;max-height:320px;margin:10px 0 0}
a.btn-link{display:inline-block;padding:5px 10px;border-radius:5px;text-decoration:none;
font-size:13px;font-weight:600;background:#eef2f7;color:#1f2937;border:1px solid #cbd5e1}
a.btn-link:hover{background:#dce4f0}
a.btn-qc{background:#0f766e;color:#fff;border-color:#0f766e}a.btn-qc:hover{background:#115e59}
a.btn-oms{background:#4338ca;color:#fff;border-color:#4338ca}a.btn-oms:hover{background:#3730a3}
header a.hlink{color:#fff;text-decoration:none;margin-left:14px;font-size:14px;padding:4px 10px;
border:1px solid #fff6;border-radius:4px}header a.hlink.on{background:#fff;color:#3b5a80;font-weight:600}
.wrap{display:flex;min-height:calc(100vh - 52px)}
nav{width:230px;background:#e7ebf1;padding:14px 10px;border-right:1px solid #cfd6e0}
nav a{display:block;padding:10px 12px;margin-bottom:4px;color:#1f2937;text-decoration:none;
border-radius:5px}nav a.on{background:#3b5a80;color:#fff}nav a:hover:not(.on){background:#d6dde8}
main{flex:1;padding:20px 28px;max-width:1200px}h1{font-size:22px;margin:4px 0 16px}
h2{font-size:17px;margin:22px 0 10px}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:18px}
.card{background:#fff;border:1px solid #cfd6e0;border-radius:8px;padding:14px;text-align:center}
.card div{color:#4b5563}.card b{font-size:26px}
table{border-collapse:collapse;width:100%;background:#fff;margin-bottom:8px}
th,td{border:1px solid #cfd6e0;padding:7px 9px;text-align:left;font-size:14px}
th{background:#dce4f0}td.n{text-align:right;font-variant-numeric:tabular-nums}
.pos{color:#15803d}.neg{color:#b91c1c}
form.box{background:#fff;border:1px solid #cfd6e0;border-radius:8px;padding:16px;margin-bottom:16px}
.row{display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end}
label{display:flex;flex-direction:column;font-size:13px;color:#374151;gap:4px}
input,select{padding:7px 9px;border:1px solid #b6c0ce;border-radius:5px;font-size:14px;
min-width:140px}
button:disabled{opacity:.45;cursor:not-allowed}
button.p{background:#3b5a80;color:#fff;border:0;border-radius:5px;padding:9px 16px;
font-size:14px;cursor:pointer}button.p:hover:not(:disabled){background:#2f4a6b}
button.d{background:#b91c1c}button.g{background:#15803d}
.msg{padding:10px 14px;border-radius:6px;margin-bottom:14px;font-size:14px}
.ok{background:#dcfce7;border:1px solid #86efac;color:#14532d}
.err{background:#fee2e2;border:1px solid #fca5a5;color:#7f1d1d}
.hint{color:#6b7280;font-size:13px}.tag{padding:2px 8px;border-radius:10px;font-size:12px;
background:#e5e7eb}.tag.RESERVED{background:#fef3c7}.tag.SHIPPED{background:#dbeafe}
.tag.CANCELLED{background:#f3f4f6;color:#6b7280}
.auth-wrap{display:flex;justify-content:center;align-items:flex-start;min-height:calc(100vh - 52px);
padding:42px 16px}
.login{width:100%;max-width:500px;background:#fff;border:1px solid #cfd6e0;border-radius:10px;
padding:24px 26px;box-shadow:0 6px 20px rgba(15,23,42,.07)}
.login input,.login select{width:100%}.login label{margin-bottom:13px;font-weight:500}
.auth-tabs{display:grid;grid-template-columns:1fr 1fr;gap:6px;background:#e7ebf1;padding:4px;
border-radius:8px;margin-bottom:18px}
.auth-tabs a{text-align:center;padding:8px 10px;border-radius:6px;text-decoration:none;
color:#374151;font-weight:600;font-size:14px}
.auth-tabs a.on{background:#fff;color:#3b5a80;box-shadow:0 1px 3px rgba(0,0,0,.1)}
.auth-title{font-size:20px;margin:0 0 14px;color:#1f2937}
.pw-wrap{position:relative;display:flex;align-items:center}
.pw-wrap input{padding-right:54px}
.pw-toggle{position:absolute;right:6px;background:none;border:0;color:#3b5a80;font-size:12px;
font-weight:600;cursor:pointer;padding:4px 6px}
.demo-box{margin-top:16px;padding-top:12px;border-top:1px solid #e5e7eb}
.demo-tbl{width:100%;border-collapse:collapse;margin-top:8px;font-size:13px}
.demo-tbl th,.demo-tbl td{border:1px solid #dbe2ec;padding:6px 8px;text-align:left}
.demo-tbl th{background:#eef2f7;color:#374151;font-weight:600}
.demo-tbl code{background:#f3f4f6;padding:1px 5px;border-radius:4px;font-size:12px}
.demo-pill{background:#eef2f7;border:1px solid #cbd5e1;color:#1f2937;border-radius:5px;
padding:3px 9px;font-size:12px;cursor:pointer;white-space:nowrap}
.demo-pill:hover{background:#3b5a80;color:#fff;border-color:#3b5a80}
.auth-foot{text-align:center;margin:14px 0 0;font-size:13px;color:#4b5563}
.auth-foot a{color:#3b5a80;font-weight:600;text-decoration:none}
.auth-foot a:hover{text-decoration:underline}
.tab-bar{display:flex;gap:6px;margin-bottom:16px;border-bottom:2px solid #cfd6e0;padding-bottom:8px}
.tab-bar a{padding:7px 14px;border-radius:6px;text-decoration:none;color:#374151;font-weight:600;
font-size:14px;background:#e7ebf1}
.tab-bar a.on{background:#3b5a80;color:#fff}
.info-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:14px}
.info-item{background:#f8fafc;border:1px solid #dbe2ec;border-radius:6px;padding:8px 10px}
.info-item span{display:block;font-size:12px;color:#6b7280}.info-item b{font-size:15px;color:#111827}
@media (max-width:760px){.cards,.info-grid{grid-template-columns:repeat(2,1fr)}}
@media print{header,nav,.no-print{display:none!important}main{max-width:100%;padding:0}}
.big{font-size:28px;font-weight:700}
"""


# =============================================================== tiện ích hiển thị
def _user_label(user):
    role_name = inv.ROLE_NAMES[user["role"]]
    full_name = (user.get("full_name") or "").strip()
    if full_name and full_name != role_name and full_name not in role_name:
        return "%s · %s (%s)" % (full_name, role_name, user["username"])
    return "%s (%s)" % (role_name, user["username"])


def page(title, body, user=None, active="/", msg=None, err=None, csrf=None):
    role = user["role"] if user else ""
    brand = ROLE_BRAND.get(role, "EWMS · Quản lý kho TMĐT")
    badge = ('<span class="role-badge">%s</span>' % role.upper()) if role in ("qc", "oms") else ""
    head = '<header><b>%s</b>' % E(brand)
    if user:
        csrf_inp = ('<input type="hidden" name="csrf" value="%s">' % E(csrf)) if csrf else ""
        head += ('<span>%s%s &nbsp; <form method="post" action="/logout">%s'
                 '<button>Đăng xuất</button></form></span>'
                 % (badge, E(_user_label(user)), csrf_inp))
    head += "</header>"
    nav = ""
    if user:
        items = ROLE_NAV.get(role, NAV)
        nav = "<nav>" + "".join(
            '<a href="%s" class="%s">%s</a>' % (href, "on" if href == active else "", label)
            for href, label, perm in items if inv.can(role, perm)) + "</nav>"
    flash = ""
    if msg:
        flash += '<div class="msg ok">%s</div>' % msg
    if err:
        flash += '<div class="msg err">%s</div>' % E(err)
    bcls = (' class="role-%s"' % E(role)) if role else ""
    return ('<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>%s · EWMS</title><style>%s</style></head><body%s>%s<div class="wrap">%s'
            '<main><h1>%s</h1>%s%s</main></div></body></html>'
            % (E(title), CSS, bcls, head, nav, E(title), flash, body))


AUTH_SCRIPT = """<script>
document.querySelectorAll('.pw-toggle').forEach(function(btn){
  btn.addEventListener('click',function(){
    var inp=document.getElementById(btn.getAttribute('data-target'));
    if(!inp)return;
    var show=inp.type==='password';
    inp.type=show?'text':'password';
    btn.textContent=show?'Ẩn':'Hiện';
  });
});
document.querySelectorAll('.demo-pill').forEach(function(btn){
  btn.addEventListener('click',function(){
    var u=document.getElementById('login_username');
    var p=document.getElementById('login_password');
    if(u)u.value=btn.getAttribute('data-u');
    if(p)p.value=btn.getAttribute('data-p');
  });
});
</script>"""


def auth_page(title, active_tab, inner_html):
    head = ('<header><b>EWMS · Quản lý kho TMĐT</b><span>'
            '<a href="/login" class="hlink %s">Đăng nhập</a>'
            '<a href="/register" class="hlink %s">Đăng ký</a></span></header>'
            % ("on" if active_tab == "login" else "", "on" if active_tab == "register" else ""))
    tabs = ('<div class="auth-tabs">'
            '<a href="/login" class="%s">Đăng nhập</a>'
            '<a href="/register" class="%s">Đăng ký</a></div>'
            % ("on" if active_tab == "login" else "", "on" if active_tab == "register" else ""))
    return ('<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>%s · EWMS</title><style>%s</style></head><body>%s'
            '<div class="auth-wrap"><div class="login">%s%s</div></div>%s</body></html>'
            % (E(title), CSS, head, tabs, inner_html, AUTH_SCRIPT))


def options(rows, selected="", blank=None):
    out = '<option value="">%s</option>' % E(blank) if blank is not None else ""
    for value, label in rows:
        out += '<option value="%s"%s>%s</option>' % (
            E(value), " selected" if str(value) == str(selected) else "", E(label))
    return out


def hidden(sess):
    return ('<input type="hidden" name="csrf" value="%s">'
            '<input type="hidden" name="request_key" value="%s">'
            % (E(sess["csrf"]), uuid.uuid4().hex))


def num(v):
    return "{:,}".format(v).replace(",", ".")


def delta(v):
    if v > 0:
        return '<span class="pos">+%s</span>' % num(v)
    if v < 0:
        return '<span class="neg">−%s</span>' % num(-v)
    return "0"


# =============================================================== các màn hình
DEMO_ACCOUNTS = [
    ("Quản lý kho", "quanly", "quanly123"),
    ("Nhân viên kho (Thủ kho)", "thukho", "thukho123"),
    ("Nhân viên QC", "qc01", "qc01123"),
    ("Kiểm toán viên", "kiemtoan", "kiemtoan123"),
    ("Hệ thống đơn hàng (OMS)", "oms", "oms123"),
]


def view_login(error=None, info=None, username=""):
    banner = (('<div class="msg err">%s</div>' % E(error)) if error else
              ('<div class="msg ok">%s</div>' % E(info)) if info else "")
    u_focus = "" if username else " autofocus"
    p_focus = " autofocus" if username else ""
    demo_rows = "".join(
        '<tr><td>%s</td><td><code>%s</code></td><td><code>%s</code></td>'
        '<td style="text-align:center"><button type="button" class="demo-pill" data-u="%s"'
        ' data-p="%s">Điền</button></td></tr>'
        % (E(role_vi), E(u), E(p), E(u), E(p))
        for role_vi, u, p in DEMO_ACCOUNTS
    )
    body = """<h1 class="auth-title">Đăng nhập hệ thống</h1>%s
<form method="post" action="/login">
<label>Tên đăng nhập<input id="login_username" name="username" value="%s" placeholder="Nhập tên đăng nhập" autocomplete="username" required%s></label>
<label>Mật khẩu<div class="pw-wrap"><input id="login_password" name="password" type="password" placeholder="Nhập mật khẩu" autocomplete="current-password" required%s>
<button type="button" class="pw-toggle" data-target="login_password">Hiện</button></div></label>
<button class="p" style="width:100%%">Đăng nhập</button></form>
<p class="auth-foot">Chưa có tài khoản? <a href="/register">Đăng ký ngay</a></p>
<div class="demo-box"><p class="hint" style="margin:0"><b>Tài khoản mẫu có sẵn</b> (bấm <i>Điền</i> để chọn nhanh):</p>
<table class="demo-tbl"><tr><th>Vai trò</th><th>Tài khoản</th><th>Mật khẩu</th><th></th></tr>%s</table>
</div>""" % (banner, E(username), u_focus, p_focus, demo_rows)
    return auth_page("Đăng nhập", "login", body)


def view_register(error=None, form=None):
    f = form or {}
    banner = ('<div class="msg err">%s</div>' % E(error)) if error else ""
    role_opts = [
        ("thukho", "Nhân viên kho (Thủ kho)"),
        ("qc", "Nhân viên QC (kiểm tra hàng hoàn)"),
        ("oms", "Hệ thống đơn hàng (OMS – giữ & hủy giữ)"),
        ("kiemtoan", "Kiểm toán viên (chỉ đọc & đối soát)"),
        ("quanly", "Quản lý kho (toàn quyền hệ thống)"),
    ]
    body = """<h1 class="auth-title">Đăng ký tài khoản mới</h1>%s
<form method="post" action="/register">
<label>Họ và tên<input name="full_name" value="%s" placeholder="Ví dụ: Nguyễn Văn A" minlength="2" maxlength="80" autocomplete="name" required autofocus></label>
<label>Tên đăng nhập<input name="username" value="%s" placeholder="3–32 ký tự (chữ thường, số, ., _, -)" minlength="3" maxlength="32" autocomplete="username" required></label>
<label>Vai trò<select name="role">%s</select></label>
<label>Mật khẩu<div class="pw-wrap"><input id="reg_password" name="password" type="password" placeholder="Ít nhất 6 ký tự" minlength="6" maxlength="128" autocomplete="new-password" required>
<button type="button" class="pw-toggle" data-target="reg_password">Hiện</button></div></label>
<label>Xác nhận mật khẩu<div class="pw-wrap"><input id="reg_confirm" name="confirm_password" type="password" placeholder="Nhập lại mật khẩu" minlength="6" maxlength="128" autocomplete="new-password" required>
<button type="button" class="pw-toggle" data-target="reg_confirm">Hiện</button></div></label>
<button class="p" style="width:100%%">Tạo tài khoản</button></form>
<p class="hint" style="margin:10px 0 0">Mật khẩu được mã hóa PBKDF2-SHA256 kèm salt ngẫu nhiên. Bản demo cho phép chọn vai trò để kiểm thử phân quyền.</p>
<p class="auth-foot">Đã có tài khoản? <a href="/login">Quay lại đăng nhập</a></p>""" % (
        banner, E(f.get("full_name", "")), E(f.get("username", "")),
        options(role_opts, f.get("role", "thukho")),
    )
    return auth_page("Đăng ký tài khoản", "register", body)


def view_dashboard(conn, user, sess, q, wh, msg=None, err=None):
    st = inv.dashboard_stats(conn)
    rows = inv.list_stock(conn, user, q, wh)
    whs = [(w["id"], "%s – %s" % (w["id"], w["name"])) for w in inv.list_warehouses(conn)]
    role = user["role"]
    banner = ""
    title = "Tổng quan tồn kho"
    if role == "qc":
        title = "Tồn kho & Trạng thái hàng hoàn (QC)"
        qst = inv.qc_stats(conn)
        banner = ('<div class="banner"><b>Phân hệ Nhân viên QC:</b> theo dõi tồn kho vật lý trước và sau'
                  ' kiểm định hàng hoàn. Hiện có <b>%d</b> đơn đã xuất có thể tiếp nhận QC. '
                  '<a href="/returns" class="btn-link btn-qc" style="margin-left:8px">'
                  '→ Mở phiếu kiểm định QC</a></div>' % qst["eligible_orders"])
    elif role == "oms":
        title = "Tồn khả dụng bán hàng (ATS) · OMS"
        ost = inv.oms_stats(conn)
        banner = ('<div class="banner"><b>Hệ thống đơn hàng (OMS):</b> chỉ số <b>Khả dụng (ATS)</b>'
                  ' quyết định số lượng có thể bán & giữ chỗ (tổng ATS toàn hệ thống: <b>%s</b>). '
                  '<a href="/outbound" class="btn-link btn-oms" style="margin-left:8px">'
                  '→ Giữ hàng / Hủy giữ</a> '
                  '<a href="/api-docs" class="btn-link" style="margin-left:4px">'
                  'API OMS</a></div>' % num(ost["total_ats"]))
    body = """%s<div class="cards">
<div class="card"><div>SKU đang hoạt động</div><b>%s</b></div>
<div class="card"><div>Lượt giữ đang hiệu lực</div><b>%s</b></div>
<div class="card"><div>Lượt giữ sắp hết hạn (15')</div><b>%s</b></div>
<div class="card"><div>Đơn đã xuất chờ / có thể QC</div><b>%s</b></div></div>
<form method="get" class="row" style="margin-bottom:14px">
<label>Tìm theo mã SKU hoặc tên<input name="q" value="%s"></label>
<label>Kho<select name="wh">%s</select></label><button class="p">Lọc</button></form>
<table><tr><th>Mã SKU</th><th>Tên sản phẩm</th><th>Kho</th><th>Tồn vật lý</th><th>Đã giữ</th>
<th>Khả dụng (ATS)</th><th>Cập nhật (Event ID)</th></tr>""" % (
        banner, num(st["active_skus"]), num(st["active_reservations"]), num(st["expiring_soon"]),
        num(st["pending_qc_orders"]), E(q), options(whs, wh, "Tất cả"))
    for r in rows:
        link = "/history?" + urlencode({"sku": r["sku"], "warehouse": r["warehouse"]})
        body += ('<tr><td><a href="%s">%s</a></td><td>%s</td><td>%s</td><td class="n">%s</td>'
                 '<td class="n">%s</td><td class="n"><b>%s</b></td><td>%s</td></tr>'
                 % (link, E(r["sku"]), E(r["name"]), E(r["warehouse"]), num(r["physical"]),
                    num(r["reserved"]), num(r["available"]),
                    "#%d" % r["last_event_id"] if r["last_event_id"] else "–"))
    if not rows:
        body += '<tr><td colspan="7" class="hint">Không có dòng nào khớp bộ lọc.</td></tr>'
    body += ('</table><p class="hint">Khả dụng = Tồn vật lý − Đã giữ. Bấm mã SKU để xem lịch'
             ' sử sự kiện của SKU tại kho.</p>')
    return page(title, body, user, "/", msg, err, csrf=sess["csrf"])


def view_catalog(conn, user, sess, tab="sku", msg=None, err=None):
    tab = tab if tab in ("sku", "warehouse", "location") else "sku"
    tabs_html = ('<div class="tab-bar">'
                 '<a href="/catalog?tab=sku" class="%s">SKU</a>'
                 '<a href="/catalog?tab=warehouse" class="%s">Kho</a>'
                 '<a href="/catalog?tab=location" class="%s">Vùng / Ô kệ</a></div>'
                 % ("on" if tab == "sku" else "", "on" if tab == "warehouse" else "",
                    "on" if tab == "location" else ""))
    if tab == "warehouse":
        whs = inv.list_warehouses(conn)
        body = tabs_html + """<form method="post" action="/catalog/add-warehouse" class="box">
<h2 style="margin-top:0">Thêm kho mới (UC-01)</h2><div class="row">%s
<label>Mã kho<input name="wh_id" placeholder="K03"></label>
<label>Tên kho<input name="name" placeholder="Kho Đà Nẵng" style="min-width:220px"></label>
<label>Địa chỉ<input name="address" placeholder="KCN Hòa Khánh, Đà Nẵng" style="min-width:240px"></label>
<button class="p">Thêm kho</button></div></form>
<h2>Danh sách kho</h2><table><tr><th>Mã kho</th><th>Tên kho</th><th>Địa chỉ</th><th>Số ô kệ</th></tr>""" % hidden(sess)
        loc_cnt = {}
        for r in conn.execute("SELECT warehouse, COUNT(*) c FROM locations GROUP BY warehouse"):
            loc_cnt[r["warehouse"]] = r["c"]
        for w in whs:
            body += ('<tr><td><b>%s</b></td><td>%s</td><td>%s</td><td class="n">%d</td></tr>'
                     % (E(w["id"]), E(w["name"]), E(w["address"] or "–"), loc_cnt.get(w["id"], 0)))
        body += "</table>"
        return page("Danh mục SKU, kho và vị trí", body, user, "/catalog", msg, err, csrf=sess["csrf"])

    if tab == "location":
        whs = [(w["id"], "%s – %s" % (w["id"], w["name"])) for w in inv.list_warehouses(conn)]
        body = tabs_html + """<form method="post" action="/catalog/add-location" class="box">
<h2 style="margin-top:0">Thêm vị trí / Ô kệ lưu trữ (UC-01)</h2><div class="row">%s
<label>Kho<select name="warehouse">%s</select></label>
<label>Mã vùng (Zone)<input name="zone_code" placeholder="A" style="width:90px;min-width:90px"></label>
<label>Mã ô kệ (Bin)<input name="bin_code" placeholder="03-02" style="width:120px;min-width:120px"></label>
<label>Sức chứa tối đa<input name="capacity" type="number" min="1" value="100" style="width:120px;min-width:120px"></label>
<button class="p">Thêm ô kệ</button></div>
<p class="hint" style="margin-bottom:0">Mã vị trí tự tạo theo chuẩn <code>KHO-VÙNG-Ô</code> (ví dụ <code>K01-A-03-02</code>). Sức chứa được kiểm tra khi nhập kho (UC-02).</p></form>
<h2>Danh sách vị trí / Ô kệ</h2>
<table><tr><th>Mã vị trí</th><th>Kho</th><th>Vùng</th><th>Ô kệ</th><th>Đang chứa</th>
<th>Còn trống</th><th>Sức chứa tối đa</th></tr>""" % (hidden(sess), options(whs))
        locs = inv.list_locations(conn)
        for loc in locs:
            cls = "neg" if loc["free_qty"] == 0 else "pos"
            body += ('<tr><td><code>%s</code></td><td>%s</td><td>%s</td><td>%s</td>'
                     '<td class="n">%s</td><td class="n"><b class="%s">%s</b></td><td class="n">%s</td></tr>'
                     % (E(loc["code"]), E(loc["warehouse"]), E(loc["zone_code"]), E(loc["bin_code"]),
                        num(loc["used_qty"]), cls, num(loc["free_qty"]), num(loc["capacity"])))
        if not locs:
            body += '<tr><td colspan="7" class="hint">Chưa có ô kệ nào.</td></tr>'
        body += "</table>"
        return page("Danh mục SKU, kho và vị trí", body, user, "/catalog", msg, err, csrf=sess["csrf"])

    stock = {}
    for r in conn.execute("SELECT sku, SUM(physical) p FROM stock GROUP BY sku"):
        stock[r["sku"]] = r["p"]
    uoms = [(x, x) for x in ("Cái", "Hộp", "Bộ", "Chiếc", "Thùng")]
    body = tabs_html + """<form method="post" action="/catalog/add" class="box"><h2 style="margin-top:0">
Thêm SKU mới (UC-01)</h2><div class="row">%s<label>Mã SKU<input name="sku" placeholder="SP-5001"></label>
<label>Tên sản phẩm<input name="name" style="min-width:240px"></label>
<label>Đơn vị tính<select name="uom">%s</select></label>
<button class="p">Thêm SKU</button></div></form>
<h2>Danh sách SKU</h2><table><tr><th>Mã SKU</th><th>Tên sản phẩm</th><th>ĐVT</th><th>Tổng tồn vật lý</th>
<th>Trạng thái</th><th>Đổi tên</th><th>Thao tác</th></tr>""" % (hidden(sess), options(uoms, "Cái"))
    for p in inv.list_products(conn):
        left = stock.get(p["sku"], 0) or 0
        if p["active"]:
            dis = ' disabled title="Còn tồn vật lý, không thể ngừng (BR-11)"' if left else ""
            act = ('<form method="post" action="/catalog/deactivate">%s<input type="hidden"'
                   ' name="sku" value="%s"><button class="p d"%s>Ngừng dùng</button></form>'
                   % (hidden(sess), E(p["sku"]), dis))
        else:
            act = ('<form method="post" action="/catalog/activate">%s<input type="hidden"'
                   ' name="sku" value="%s"><button class="p g">Dùng lại</button></form>'
                   % (hidden(sess), E(p["sku"])))
        body += ('<tr><td><b>%s</b></td><td>%s</td><td>%s</td><td class="n">%s</td><td>%s</td><td>'
                 '<form method="post" action="/catalog/rename" class="row">%s<input type="hidden"'
                 ' name="sku" value="%s"><input name="name" value="%s"><button class="p">Lưu'
                 '</button></form></td><td>%s</td></tr>'
                 % (E(p["sku"]), E(p["name"]), E(p["uom"] if "uom" in p.keys() else "Cái"), num(left),
                    "Hoạt động" if p["active"] else "Ngừng sử dụng", hidden(sess),
                    E(p["sku"]), E(p["name"]), act))
    body += ('</table><p class="hint">Quy tắc BR-11: chỉ ngừng sử dụng (xóa mềm) SKU khi tổng tồn'
             ' vật lý ở mọi kho bằng 0.</p>')
    return page("Danh mục SKU, kho và vị trí", body, user, "/catalog", msg, err, csrf=sess["csrf"])


def _sku_wh_fields(conn, sku="", wh="", active_only=True):
    skus = [(p["sku"], "%s – %s" % (p["sku"], p["name"]))
            for p in inv.list_products(conn, include_inactive=not active_only)]
    whs = [(w["id"], "%s – %s" % (w["id"], w["name"])) for w in inv.list_warehouses(conn)]
    return ('<label>SKU<select name="sku">%s</select></label><label>Kho<select name="warehouse">'
            '%s</select></label>' % (options(skus, sku), options(whs, wh)))


def _recent(conn, user, types, title):
    q = ("SELECT * FROM events WHERE type IN (%s) ORDER BY id DESC LIMIT 8"
         % ",".join("?" * len(types)))
    rows = conn.execute(q, types).fetchall()
    return "<h2>%s</h2>%s" % (title, events_table(rows, user))


def events_table(rows, user=None):
    show_rec = user is None or inv.can(user["role"], "reconcile")
    out = ('<table><tr><th>Event ID</th><th>Thời điểm (UTC)</th><th>Loại</th><th>SKU</th>'
           '<th>Kho / Ô kệ</th><th>Δ vật lý</th><th>Δ giữ</th><th>Người làm</th><th>Lý do</th>'
           '<th>Tham chiếu</th><th></th></tr>')
    for e in rows:
        rec = "/reconcile?" + urlencode({"sku": e["sku"], "warehouse": e["warehouse"],
                                         "at": e["id"]})
        ev_label = E(inv.EVENT_VI.get(e["type"], e["type"]))
        ev_cell = ('<span class="tag %s">%s</span>' % (E(e["type"]), ev_label)
                   if e["type"] in ("RETURN_OK", "RETURN_DAMAGED", "RESERVE", "RELEASE")
                   else ev_label)
        loc_val = e["location_code"] if "location_code" in e.keys() else None
        wh_cell = ("%s <span class=\"hint\">(%s)</span>" % (E(e["warehouse"]), E(loc_val))
                   if loc_val else E(e["warehouse"]))
        out += ('<tr><td>#%d</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class="n">%s'
                '</td><td class="n">%s</td><td>%s</td><td>%s</td><td>%s</td>'
                '<td>%s</td></tr>'
                % (e["id"], E(e["recorded_at"][:19].replace("T", " ")),
                   ev_cell, E(e["sku"]), wh_cell,
                   delta(e["d_physical"]), delta(e["d_reserved"]), E(e["actor"]),
                   E(e["reason"]), E(e["ref"]),
                   '<a href="%s">Đối soát tại mốc</a>' % E(rec) if show_rec else ""))
    if not rows:
        out += '<tr><td colspan="11" class="hint">Chưa có sự kiện.</td></tr>'
    return out + "</table>"


def view_inbound(conn, user, sess, msg=None, err=None, form=None):
    f = form or {}
    locs = inv.list_locations(conn)
    loc_opts = [(loc["code"], "%s (còn trống %d/%d)" % (loc["code"], loc["free_qty"], loc["capacity"]))
                for loc in locs]
    loc_meta = [{"code": l["code"], "wh": l["warehouse"], "free": l["free_qty"], "cap": l["capacity"]}
                for l in locs]
    body = """<form method="post" action="/inbound" class="box">
<h2 style="margin-top:0">Nhập kho và phân vị trí ô kệ (UC-02 · MH-04)</h2><div class="row">%s%s
<label>Ô kệ đích (tùy chọn)<select id="in_loc" name="location_code">%s</select></label>
<label>Số lượng<input name="qty" type="number" min="1" value="%s"></label>
<label>Số phiếu nhập<input name="doc_ref" placeholder="PN-01" value="%s"></label>
<label>Lý do<input name="reason" value="%s"></label>
<button class="p">Xác nhận nhập</button></div>
<p class="hint" id="loc_hint" style="margin-bottom:0">Khi chọn ô kệ đích, hệ thống kiểm tra ô thuộc đúng kho và còn đủ sức chứa trước khi cộng tồn vật lý.</p></form>%s
<script>
(function(){
  var locs=%s;
  var wh=document.querySelector('select[name="warehouse"]'), sel=document.getElementById('in_loc'), hint=document.getElementById('loc_hint');
  if(!wh||!sel)return;
  function filterLoc(){
    var w=wh.value, cur=sel.value;
    Array.from(sel.options).forEach(function(o){
      if(!o.value){o.hidden=false;return;}
      var m=locs.find(function(x){return x.code===o.value;});
      o.hidden=m?(m.wh!==w):false;
    });
    var chosen=locs.find(function(x){return x.code===sel.value;});
    if(chosen&&chosen.wh!==w){sel.value='';}
    updateHint();
  }
  function updateHint(){
    var m=locs.find(function(x){return x.code===sel.value;});
    if(m&&hint){hint.textContent='Ô '+m.code+' ('+m.wh+') còn sức chứa '+m.free+'/'+m.cap+'.';}
  }
  wh.addEventListener('change',filterLoc);
  sel.addEventListener('change',updateHint);
  filterLoc();
})();
</script>""" % (
        hidden(sess), _sku_wh_fields(conn, f.get("sku", ""), f.get("warehouse", "")),
        options(loc_opts, f.get("location_code", ""), "— Không gán ô kệ —"),
        E(f.get("qty", "")), E(f.get("doc_ref", "")), E(f.get("reason", "Nhập hàng NCC")),
        _recent(conn, user, ["IN"], "Lần nhập gần đây"), json.dumps(loc_meta))
    return page("Nhập kho & Phân vị trí", body, user, "/inbound", msg, err, csrf=sess["csrf"])


def view_outbound(conn, user, sess, msg=None, err=None, form=None):
    f = form or {}
    is_oms = user["role"] == "oms"
    can_ship = inv.can(user["role"], "ship")
    head_extra = ""
    if is_oms:
        ost = inv.oms_stats(conn)
        head_extra = """<div class="banner"><b>Cổng tích hợp Hệ thống đơn hàng (OMS):</b> tiếp nhận
lệnh <b>Giữ hàng (UC-03)</b> và <b>Hủy giữ (UC-04)</b> từ sàn TMĐT với khóa ghi <code>BEGIN IMMEDIATE</code>
(chống giữ vượt tồn ATS) và chống gửi trùng (<code>request_key</code>). Xuất kho vật lý (UC-05) do
Thủ kho thực hiện. <a href="/api-docs" class="btn-link btn-oms" style="margin-left:8px">→ Mở API OMS</a></div>
<div class="cards">
<div class="card"><div>Tổng tồn khả dụng (ATS)</div><b class="pos">%s</b></div>
<div class="card"><div>Đơn đang giữ (RESERVED)</div><b>%s</b><div class="hint">%s SP</div></div>
<div class="card"><div>Đơn đã xuất (SHIPPED)</div><b>%s</b></div>
<div class="card"><div>Đơn đã hủy (CANCELLED)</div><b>%s</b></div></div>""" % (
            num(ost["total_ats"]), num(ost["reserved_orders"]), num(ost["reserved_units"]),
            num(ost["shipped_orders"]), num(ost["cancelled_orders"]))

    res_title = ("1. Gửi lệnh giữ hàng từ đơn hàng TMĐT (UC-03 · Reserve)" if is_oms else
                 "1. Giữ hàng cho đơn TMĐT (UC-03)")
    body = """%s<form method="post" action="/outbound/reserve" class="box">
<h2 style="margin-top:0">%s</h2><div class="row">%s
<label>Mã đơn<input name="order_ref" placeholder="DH-A" value="%s"></label>%s
<label>Số lượng<input name="qty" type="number" min="1" value="%s" style="width:100px;min-width:100px"></label>
<label>Hạn giữ (phút)<input name="hold_minutes" type="number" min="0" value="%s" style="width:110px;min-width:110px" title="Mặc định 30 phút (AS-06); đặt 0 để mô phỏng quá hạn"></label>
<button class="p">%s</button></div>
<p class="hint" style="margin-bottom:0">Hạn giữ mặc định 30 phút (AS-06). Quá hạn sẽ được tiến trình nền Expiry Worker giải phóng tự động (UC-04).</p></form>""" % (
        head_extra, res_title, hidden(sess), E(f.get("order_ref", "")),
        _sku_wh_fields(conn, f.get("sku", ""), f.get("warehouse", "")), E(f.get("qty", "")),
        E(f.get("hold_minutes", "30")), "Gửi lệnh giữ hàng" if is_oms else "Giữ hàng")

    rows = inv.list_orders(conn, "RESERVED")
    now_iso = database.utc_now()
    exp_cnt = sum(1 for o in rows if o["expires_at"] and o["expires_at"] <= now_iso)
    exp_btn = ""
    if inv.can(user["role"], "cancel"):
        exp_btn = (' <form method="post" action="/outbound/release-expired" style="display:inline;margin-left:10px">'
                   '%s<button class="p" style="padding:5px 12px;font-size:13px">'
                   'Giải phóng đơn quá hạn (%d)</button></form>' % (hidden(sess), exp_cnt))

    def _exp_cell(o):
        ex = o["expires_at"] if "expires_at" in o.keys() else None
        if not ex:
            return "–"
        txt = E(ex[:19].replace("T", " "))
        if ex <= now_iso:
            return '<span class="neg"><b>%s</b> (quá hạn)</span>' % txt
        return txt

    if is_oms:
        body += """<h2>2. Đơn đang giữ chỗ (RESERVED): theo dõi & hủy giữ (UC-04 · Release)%s</h2>
<table><tr><th>Mã đơn</th><th>SKU</th><th>Kho</th><th>Lượng giữ</th><th>Hạn giữ (UTC)</th>
<th>Hủy giữ chỗ (UC-04)</th></tr>""" % exp_btn
        for o in rows:
            body += ('<tr><td><b>%s</b></td><td>%s</td><td>%s</td><td class="n">%d</td><td>%s</td>'
                     '<td><form method="post" action="/outbound/cancel" class="row">%s'
                     '<input type="hidden" name="order_ref" value="%s"><input type="hidden" '
                     'name="qty" value="%d"><input name="reason" value="Khách hủy đơn trên sàn">'
                     '<button class="p d">Hủy giữ</button></form></td></tr>'
                     % (E(o["ref"]), E(o["sku"]), E(o["warehouse"]), o["qty"], _exp_cell(o),
                        hidden(sess), E(o["ref"]), o["qty"]))
        if not rows:
            body += '<tr><td colspan="6" class="hint">Không có đơn nào đang giữ chỗ.</td></tr>'
        body += ('</table><p class="hint">Các đơn đang giữ sẽ được Thủ kho đóng gói và xác nhận '
                 'xuất kho (UC-05). OMS chỉ có quyền giữ hàng và hủy giữ.</p>')
    else:
        locs_by_wh = {}
        for l in inv.list_locations(conn):
            locs_by_wh.setdefault(l["warehouse"], []).append((l["code"], l["code"]))
        body += """<h2>2. Đơn đang giữ: lấy hàng & xác nhận xuất (UC-05 · MH-05) hoặc hủy giữ (UC-04)%s</h2>
<table><tr><th>Mã đơn</th><th>SKU</th><th>Kho</th><th>Lượng giữ</th><th>Hạn giữ (UTC)</th>
<th>Lấy hàng &amp; Xác nhận xuất (UC-05)</th><th>Hủy giữ</th></tr>""" % exp_btn
        for o in rows:
            wh_locs = locs_by_wh.get(o["warehouse"], [])
            loc_sel = ('<select name="location_code" style="min-width:110px">%s</select>'
                       % options(wh_locs, "", "Ô kệ (tùy chọn)")) if wh_locs else ""
            ship_cell = (
                '<form method="post" action="/outbound/ship" class="row">%s'
                '<input type="hidden" name="order_ref" value="%s">'
                '<input name="expected_sku" placeholder="Quét SKU (%s)" style="min-width:120px;width:130px">'
                '%s<input name="qty" type="number" style="min-width:66px;width:76px" placeholder="%d">'
                '<button class="p g">Xuất</button></form>'
                % (hidden(sess), E(o["ref"]), E(o["sku"]), loc_sel, o["qty"])
                if can_ship else '<span class="hint">Chỉ Thủ kho / Quản lý</span>'
            )
            body += ('<tr><td><b>%s</b></td><td>%s</td><td>%s</td><td class="n">%d</td><td>%s</td>'
                     '<td>%s</td>'
                     '<td><form method="post" action="/outbound/cancel" class="row">%s'
                     '<input type="hidden" name="order_ref" value="%s"><input type="hidden" '
                     'name="qty" value="%d"><input name="reason" value="Khách hủy đơn">'
                     '<button class="p d">Hủy giữ</button></form></td></tr>'
                     % (E(o["ref"]), E(o["sku"]), E(o["warehouse"]), o["qty"], _exp_cell(o), ship_cell,
                        hidden(sess), E(o["ref"]), o["qty"]))
        if not rows:
            body += '<tr><td colspan="7" class="hint">Không có đơn nào đang giữ.</td></tr>'
        body += ('</table><p class="hint">Xuất phải nhập đúng lượng đang giữ (BR-06). Nếu quét/nhập'
                 ' ô SKU đối chiếu không khớp với đơn, hệ thống sẽ từ chối 409 (Hình 3.18).</p>')

    body += '<h2>Đơn đã xử lý <a href="/orders" class="btn-link" style="margin-left:8px;font-weight:500">Xem tất cả →</a></h2>'
    body += ("<table><tr><th>Mã đơn</th><th>SKU</th><th>Kho</th>"
             "<th>Số lượng</th><th>Đã hoàn</th><th>Trạng thái</th></tr>")
    for o in [o for o in inv.list_orders(conn) if o["status"] != "RESERVED"][:15]:
        body += ('<tr><td>%s</td><td>%s</td><td>%s</td><td class="n">%d</td><td class="n">%d'
                 '</td><td><span class="tag %s">%s</span></td></tr>'
                 % (E(o["ref"]), E(o["sku"]), E(o["warehouse"]), o["qty"], o["returned"],
                    o["status"], inv.STATUS_VI[o["status"]]))
    body += "</table>"
    title = "Cổng giữ hàng & Hủy giữ · OMS" if is_oms else "Giữ hàng & Xuất kho"
    return page(title, body, user, "/outbound", msg, err, csrf=sess["csrf"])


def view_orders(conn, user, sess, qs):
    g = lambda k: qs.get(k, "")
    role = user["role"]
    all_orders = inv.list_orders(conn)
    cnt = {"RESERVED": 0, "SHIPPED": 0, "CANCELLED": 0}
    for o in all_orders:
        cnt[o["status"]] = cnt.get(o["status"], 0) + 1
    default_status = "SHIPPED" if role == "qc" and "status" not in qs else g("status")
    rows = inv.list_orders(conn, default_status or None, g("q"), g("warehouse"))
    whs = [(w["id"], "%s – %s" % (w["id"], w["name"])) for w in inv.list_warehouses(conn)]
    statuses = [("RESERVED", "Đang giữ (RESERVED)"), ("SHIPPED", "Đã xuất (SHIPPED)"),
                ("CANCELLED", "Đã hủy (CANCELLED)")]
    title = ("Đơn hàng đã xuất (Tiếp nhận QC)" if role == "qc" else
             "Theo dõi đơn hàng (OMS)" if role == "oms" else "Quản lý đơn hàng")
    body = """<div class="cards">
<div class="card"><div>Tổng số đơn</div><b>%s</b></div>
<div class="card"><div>Đang giữ (RESERVED)</div><b>%s</b></div>
<div class="card"><div>Đã xuất (SHIPPED)</div><b>%s</b></div>
<div class="card"><div>Đã hủy (CANCELLED)</div><b>%s</b></div></div>
<form method="get" class="row" style="margin-bottom:14px">
<label>Tìm mã đơn / SKU<input name="q" value="%s" placeholder="DH-A, SP-9988..."></label>
<label>Trạng thái<select name="status">%s</select></label>
<label>Kho<select name="warehouse">%s</select></label>
<button class="p">Lọc</button></form>
<table><tr><th>Mã đơn</th><th>SKU</th><th>Kho</th><th>Số lượng</th><th>Đã hoàn</th>
<th>Còn có thể hoàn</th><th>Trạng thái</th><th>Cập nhật (UTC)</th><th>Thao tác</th></tr>""" % (
        num(len(all_orders)), num(cnt["RESERVED"]), num(cnt["SHIPPED"]), num(cnt["CANCELLED"]),
        E(g("q")), options(statuses, default_status, "Tất cả"), options(whs, g("warehouse"), "Tất cả"))
    can_ret = inv.can(role, "return")
    can_out = inv.can(role, "view_outbound")
    for o in rows:
        rem = (o["qty"] - o["returned"]) if o["status"] == "SHIPPED" else 0
        acts = []
        if o["status"] == "SHIPPED" and rem > 0 and can_ret:
            acts.append('<a href="/returns?%s" class="btn-link btn-qc">Kiểm định QC →</a>'
                        % E(urlencode({"order_ref": o["ref"]})))
        if o["status"] == "RESERVED" and can_out:
            label = "Hủy giữ →" if role == "oms" else "Xuất / Hủy →"
            cls = "btn-link btn-oms" if role == "oms" else "btn-link"
            acts.append('<a href="/outbound" class="%s">%s</a>' % (cls, label))
        acts.append('<a href="/history?%s" class="btn-link">Lịch sử</a>'
                    % E(urlencode({"ref": o["ref"]})))
        body += ('<tr><td><b>%s</b></td><td>%s</td><td>%s</td><td class="n">%d</td>'
                 '<td class="n">%d</td><td class="n">%s</td><td><span class="tag %s">%s</span></td>'
                 '<td>%s</td><td>%s</td></tr>'
                 % (E(o["ref"]), E(o["sku"]), E(o["warehouse"]), o["qty"], o["returned"],
                    str(rem) if o["status"] == "SHIPPED" else "–",
                    o["status"], inv.STATUS_VI[o["status"]],
                    E(o["updated_at"][:19].replace("T", " ")), " ".join(acts)))
    if not rows:
        body += '<tr><td colspan="9" class="hint">Không có đơn hàng nào khớp bộ lọc.</td></tr>'
    body += "</table>"
    return page(title, body, user, "/orders", csrf=sess["csrf"])


def view_returns(conn, user, sess, msg=None, err=None, form=None):
    f = form or {}
    role = user["role"]
    qst = inv.qc_stats(conn)
    shipped = inv.list_orders(conn, "SHIPPED")
    eligible = [o for o in shipped if o["returned"] < o["qty"]]
    opts = [(o["ref"], "%s – %s/%s – đã xuất %d, đã hoàn %d (còn %d)"
             % (o["ref"], o["sku"], o["warehouse"], o["qty"], o["returned"],
                o["qty"] - o["returned"])) for o in shipped]
    order_meta = {o["ref"]: {"sku": o["sku"], "wh": o["warehouse"], "qty": o["qty"],
                             "ret": o["returned"], "rem": o["qty"] - o["returned"]}
                  for o in shipped}
    pass_txt = ("%.1f%%" % qst["pass_rate"]) if qst["pass_rate"] is not None else "–"
    title = "Kiểm định hàng hoàn (QC)" if role == "qc" else "Hàng hoàn & QC"
    banner = (
        '<div class="banner"><b>Quy trình QC (UC-06 · MH-06):</b> chọn đơn <b>Đã xuất (SHIPPED)</b>'
        ' và nhập đồng thời <b>Số lượng đạt QC</b> (cộng tồn bán) và <b>Số lượng hỏng</b> (chuyển'
        ' khu cách ly, Δ tồn = 0) trong cùng một phiếu kiểm định.</div>'
        if role == "qc" else ""
    )
    cards = """<div class="cards">
<div class="card"><div>Đơn chờ / có thể QC</div><b>%s</b></div>
<div class="card"><div>Đạt QC (nhập lại kho)</div><b class="pos">%s SP</b>
<div class="hint">%s lượt</div></div>
<div class="card"><div>Hỏng / cách ly (Δ = 0)</div><b class="neg">%s SP</b>
<div class="hint">%s lượt</div></div>
<div class="card"><div>Tỷ lệ đạt chuẩn QC</div><b>%s</b></div></div>""" % (
        num(qst["eligible_orders"]), num(qst["ok_units"]), num(qst["ok_events"]),
        num(qst["damaged_units"]), num(qst["damaged_events"]), pass_txt)

    good_v = f.get("good_qty", f.get("qty", "0") if f.get("qc") == "ok" else "0")
    dmg_v = f.get("damaged_qty", f.get("qty", "0") if f.get("qc") == "damaged" else "0")
    body = """%s%s<form method="post" action="/returns" class="box">
<h2 style="margin-top:0">Phiếu kiểm định chất lượng hàng hoàn (UC-06 · MH-06)</h2>
<div class="info-grid">
<div class="info-item"><span>SKU / Kho</span><b id="qi_sku">–</b></div>
<div class="info-item"><span>Số lượng đã xuất</span><b id="qi_qty">–</b></div>
<div class="info-item"><span>Đã hoàn trước đó</span><b id="qi_ret">–</b></div>
<div class="info-item"><span>Còn có thể hoàn</span><b id="qi_rem" class="pos">–</b></div></div>
<div class="row">%s
<label>Mã đơn đã xuất *<select id="qc_order" name="order_ref">%s</select></label>
<label>Số lượng đạt QC<input id="qc_good" name="good_qty" type="number" min="0" value="%s" style="width:120px;min-width:110px"></label>
<label>Số lượng hỏng (cách ly)<input id="qc_dmg" name="damaged_qty" type="number" min="0" value="%s" style="width:130px;min-width:110px"></label>
<label>Lý do / mô tả lỗi *<input id="qc_reason" name="reason" style="min-width:240px" value="%s"></label>
<button class="p">Ghi kết quả kiểm định</button></div>
<div class="chips"><span class="hint" style="align-self:center">Mẫu kết luận nhanh:</span>
<button type="button" class="chip ok-chip" data-mode="ok" data-reason="Nguyên vẹn, đạt tiêu chuẩn QC">✓ Đạt: Nguyên vẹn</button>
<button type="button" class="chip ok-chip" data-mode="ok" data-reason="Bao bì móp nhẹ, sản phẩm đạt QC">✓ Đạt: Bao bì móp nhẹ</button>
<button type="button" class="chip bad-chip" data-mode="damaged" data-reason="Vỡ/hư hỏng ngoại quan – chuyển cách ly">✕ Hỏng: Vỡ ngoại quan</button>
<button type="button" class="chip bad-chip" data-mode="damaged" data-reason="Lỗi kỹ thuật không lên nguồn – cách ly">✕ Hỏng: Lỗi kỹ thuật</button>
<button type="button" class="chip bad-chip" data-mode="damaged" data-reason="Vỡ hộp, mất phụ kiện – chuyển cách ly">✕ Hỏng: Thiếu phụ kiện</button>
</div>
<p class="hint" style="margin-bottom:0">Ràng buộc BR-08: tổng lượng hoàn (đạt + hỏng + đã hoàn trước đó)
≤ lượng đã xuất của đơn. Đạt QC tăng tồn vật lý; Hỏng chuyển khu cách ly (Δ tồn = 0).</p></form>""" % (
        banner, cards, hidden(sess), options(opts, f.get("order_ref", ""), "— chọn đơn đã xuất —"),
        E(good_v), E(dmg_v), E(f.get("reason", "Khách trả hàng")))

    body += """<h2>Đơn đã xuất sẵn sàng kiểm định QC</h2>
<table><tr><th>Mã đơn</th><th>SKU</th><th>Kho</th><th>Đã xuất</th><th>Đã hoàn</th>
<th>Còn có thể hoàn</th><th>Cập nhật (UTC)</th><th>Chọn kiểm định</th></tr>"""
    for o in eligible:
        rem = o["qty"] - o["returned"]
        body += ('<tr><td><b>%s</b></td><td>%s</td><td>%s</td><td class="n">%d</td>'
                 '<td class="n">%d</td><td class="n"><b>%d</b></td><td>%s</td>'
                 '<td><button type="button" class="demo-pill qc-pick" data-ref="%s"'
                 ' data-max="%d">Chọn kiểm định</button></td></tr>'
                 % (E(o["ref"]), E(o["sku"]), E(o["warehouse"]), o["qty"], o["returned"], rem,
                    E(o["updated_at"][:19].replace("T", " ")), E(o["ref"]), rem))
    if not eligible:
        body += ('<tr><td colspan="8" class="hint">Chưa có đơn Đã xuất (SHIPPED) nào còn hàng có'
                 ' thể tiếp nhận QC.</td></tr>')
    body += "</table>"

    insps = inv.list_inspections(conn, 10)
    if insps:
        body += """<h2>Phiếu kiểm định QC gần đây</h2>
<table><tr><th>Phiếu</th><th>Thời điểm (UTC)</th><th>Mã đơn</th><th>SKU / Kho</th>
<th>Đạt QC</th><th>Hỏng (cách ly)</th><th>Lý do</th><th>Người kiểm</th></tr>"""
        for r in insps:
            body += ('<tr><td>#QC-%d</td><td>%s</td><td><b>%s</b></td><td>%s / %s</td>'
                     '<td class="n pos"><b>+%d</b></td><td class="n neg">%d</td><td>%s</td><td>%s</td></tr>'
                     % (r["id"], E(r["inspected_at"][:19].replace("T", " ")), E(r["order_ref"]),
                        E(r["sku"]), E(r["warehouse"]), r["good_qty"], r["damaged_qty"],
                        E(r["reason"]), E(r["inspector"])))
        body += "</table>"

    body += _recent(conn, user, ["RETURN_OK", "RETURN_DAMAGED"], "Nhật ký sự kiện hàng hoàn gần đây")
    body += """<script>
(function(){
  var meta=%s;
  var sel=document.getElementById('qc_order'), g=document.getElementById('qc_good'), d=document.getElementById('qc_dmg');
  function syncOrder(){
    var m=meta[sel?sel.value:''];
    document.getElementById('qi_sku').textContent=m?(m.sku+' / '+m.wh):'–';
    document.getElementById('qi_qty').textContent=m?String(m.qty):'–';
    document.getElementById('qi_ret').textContent=m?String(m.ret):'–';
    document.getElementById('qi_rem').textContent=m?String(m.rem):'–';
  }
  if(sel){sel.addEventListener('change',syncOrder); syncOrder();}
  document.querySelectorAll('.chip[data-mode]').forEach(function(b){
    b.addEventListener('click',function(){
      var mode=b.getAttribute('data-mode'), r=document.getElementById('qc_reason');
      if(r)r.value=b.getAttribute('data-reason');
      if(mode==='ok'&&g&&d&&(+g.value===0)){g.value='1'; if(+d.value>0)d.value='0';}
      if(mode==='damaged'&&g&&d&&(+d.value===0)){d.value='1'; if(+g.value>0)g.value='0';}
    });
  });
  document.querySelectorAll('.qc-pick').forEach(function(b){
    b.addEventListener('click',function(){
      if(sel){sel.value=b.getAttribute('data-ref'); syncOrder();}
      if(g&&d&&(+g.value===0&&+d.value===0)){g.value='1';}
      if(g)g.focus();
      window.scrollTo({top:0,behavior:'smooth'});
    });
  });
})();
</script>""" % json.dumps(order_meta)
    return page(title, body, user, "/returns", msg, err, csrf=sess["csrf"])


def view_api_docs(conn, user, sess):
    skus = [(p["sku"], "%s – %s" % (p["sku"], p["name"]))
            for p in inv.list_products(conn, include_inactive=False)]
    whs = [(w["id"], "%s – %s" % (w["id"], w["name"])) for w in inv.list_warehouses(conn)]
    body = """<div class="banner"><b>Giao diện tích hợp API dành cho Hệ thống đơn hàng (OMS):</b>
các endpoint JSON dùng chung phiên xác thực hiện tại (và header <code>X-CSRF-Token</code> với lệnh ghi).
Tất cả lệnh ghi hỗ trợ <code>request_key</code> (idempotency) và khóa ghi <code>BEGIN IMMEDIATE</code>.</div>
<h2>1. Danh sách Endpoint OMS (Phụ lục C · Bảng PL.3)</h2>
<table><tr><th>Phương thức</th><th>Đường dẫn</th><th>Chức năng</th><th>Mã trả về</th></tr>
<tr><td><span class="m-badge m-get">GET</span></td><td><code>/api/v1/balances</code> · <code>/api/stock</code></td>
<td>Tra cứu tồn vật lý, đã giữ và khả dụng (ATS) theo <code>sku</code>/<code>q</code> &amp; <code>warehouse</code></td><td>200, 401</td></tr>
<tr><td><span class="m-badge m-get">GET</span></td><td><code>/api/orders?status=&amp;q=&amp;warehouse=</code></td>
<td>Tra cứu danh sách đơn hàng (<code>RESERVED</code> / <code>SHIPPED</code> / <code>CANCELLED</code>)</td><td>200, 401</td></tr>
<tr><td><span class="m-badge m-get">GET</span></td><td><code>/api/v1/events</code> · <code>/api/events</code></td>
<td>Tra cứu sổ cái sự kiện bất biến (lọc theo <code>sku</code>, <code>warehouse</code>, <code>from</code>, <code>to</code>, <code>actor</code>)</td><td>200, 401</td></tr>
<tr><td><span class="m-badge m-post">POST</span></td><td><code>/api/v1/reservations</code> · <code>/api/oms/reserve</code></td>
<td>Giữ hàng (UC-03). JSON: <code>{"order_ref","sku","warehouse","qty","hold_minutes","request_key"}</code></td>
<td>200, 400, 403, 404, 409</td></tr>
<tr><td><span class="m-badge m-post">POST</span></td><td><code>/api/v1/reservations/{ref}/release</code> · <code>/api/oms/cancel</code></td>
<td>Hủy giữ (UC-04). JSON: <code>{"order_ref","qty","reason","request_key"}</code></td>
<td>200, 400, 403, 404, 409</td></tr></table>

<h2>2. Gọi thử API trực tiếp (OMS Playground)</h2>
<div class="box" style="background:#fff;border:1px solid #cfd6e0;border-radius:8px;padding:16px;margin-bottom:16px">
<div class="row" style="margin-bottom:12px">
<button type="button" class="p api-get" data-url="/api/stock">GET /api/stock (ATS)</button>
<button type="button" class="p api-get" data-url="/api/orders">GET /api/orders</button>
<button type="button" class="p api-get" data-url="/api/events">GET /api/events</button></div>
<hr style="border:0;border-top:1px solid #e5e7eb;margin:12px 0">
<div class="row">
<label>Mã đơn<input id="api_ref" value="DH-API-01"></label>
<label>SKU<select id="api_sku">%s</select></label>
<label>Kho<select id="api_wh">%s</select></label>
<label>Số lượng<input id="api_qty" type="number" min="1" value="1" style="width:90px;min-width:90px"></label>
<label>Idempotency Key<input id="api_rk" placeholder="tự sinh hoặc nhập trùng"></label>
<button type="button" class="p g" id="btn_api_res">POST /api/oms/reserve</button>
<button type="button" class="p d" id="btn_api_can">POST /api/oms/cancel</button></div>
<p class="hint" id="api_status" style="margin:10px 0 0">Nhấn một nút ở trên để gọi thử API và xem phản hồi JSON thực tế.</p>
<pre class="json-out" id="api_out">{}</pre></div>
<script>
(function(){
  var csrf=%s;
  var out=document.getElementById('api_out'), st=document.getElementById('api_status');
  function show(method,url,res,txt){
    st.textContent=method+' '+url+' → HTTP '+res.status;
    try{out.textContent=JSON.stringify(JSON.parse(txt),null,2);}catch(e){out.textContent=txt;}
  }
  document.querySelectorAll('.api-get').forEach(function(b){
    b.addEventListener('click',function(){
      var u=b.getAttribute('data-url');
      fetch(u).then(function(r){return r.text().then(function(t){show('GET',u,r,t);});});
    });
  });
  function postJson(url,payload){
    fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},
      body:JSON.stringify(payload)}).then(function(r){
      return r.text().then(function(t){show('POST',url,r,t);});
    });
  }
  document.getElementById('btn_api_res').addEventListener('click',function(){
    var rk=document.getElementById('api_rk').value.trim();
    postJson('/api/oms/reserve',{
      order_ref:document.getElementById('api_ref').value,
      sku:document.getElementById('api_sku').value,
      warehouse:document.getElementById('api_wh').value,
      qty:document.getElementById('api_qty').value,
      request_key:rk||undefined
    });
  });
  document.getElementById('btn_api_can').addEventListener('click',function(){
    var rk=document.getElementById('api_rk').value.trim();
    postJson('/api/oms/cancel',{
      order_ref:document.getElementById('api_ref').value,
      qty:document.getElementById('api_qty').value,
      reason:'OMS hủy qua API',
      request_key:rk||undefined
    });
  });
})();
</script>""" % (options(skus), options(whs), json.dumps(sess["csrf"]))
    return page("API cho hệ thống OMS", body, user, "/api-docs", csrf=sess["csrf"])


def view_history(conn, user, sess, qs, msg=None, err=None):
    g = lambda k: qs.get(k, "")
    rows = inv.list_events(conn, user, g("sku"), g("warehouse"), g("actor"), g("ref"), g("type"),
                           g("from"), g("to"))
    skus = [(p["sku"], p["sku"]) for p in inv.list_products(conn)]
    whs = [(w["id"], w["id"]) for w in inv.list_warehouses(conn)]
    etypes = [(k, v) for k, v in inv.EVENT_VI.items()]
    csv_link = "/history.csv?" + urlencode({k: v for k, v in qs.items() if v})
    role = user["role"]
    quick = ""
    if role == "qc":
        quick = ('<div class="chips" style="margin:0 0 12px"><span class="hint" style="align-self:center">'
                 'Lọc nhanh QC:</span>'
                 '<a href="/history" class="btn-link">Tất cả</a>'
                 '<a href="/history?type=RETURN_OK" class="btn-link">Đạt QC</a>'
                 '<a href="/history?type=RETURN_DAMAGED" class="btn-link">Hoàn hỏng / Cách ly</a></div>')
    elif role == "oms":
        quick = ('<div class="chips" style="margin:0 0 12px"><span class="hint" style="align-self:center">'
                 'Lọc nhanh OMS:</span>'
                 '<a href="/history" class="btn-link">Tất cả</a>'
                 '<a href="/history?type=RESERVE" class="btn-link">Giữ hàng</a>'
                 '<a href="/history?type=RELEASE" class="btn-link">Hủy giữ</a>'
                 '<a href="/history?type=OUT" class="btn-link">Đã xuất kho</a></div>')
    title = "Lịch sử kiểm định (QC)" if role == "qc" else "Lịch sử sự kiện biến động"
    body = """%s<form method="get" class="row" style="margin-bottom:14px">
<label>Loại sự kiện<select name="type">%s</select></label>
<label>SKU<select name="sku">%s</select></label><label>Kho<select name="warehouse">%s</select></label>
<label>Từ ngày<input name="from" type="date" value="%s"></label>
<label>Đến ngày<input name="to" type="date" value="%s"></label>
<label>Người làm<input name="actor" value="%s" style="min-width:110px;width:120px"></label>
<label>Tham chiếu<input name="ref" value="%s" style="min-width:110px;width:120px"></label>
<button class="p">Tra cứu</button>
<a href="%s" class="btn-link" style="margin-left:4px">Xuất CSV</a></form>%s
<p class="hint">Sổ cái chỉ ghi bổ sung (MH-07): không có thao tác sửa hay xóa (trigger CSDL chặn
UPDATE/DELETE). Bấm “Đối soát tại mốc” để tái tạo số dư tại Event ID đó.</p>""" % (
        quick, options(etypes, g("type"), "Tất cả"),
        options(skus, g("sku"), "Tất cả"), options(whs, g("warehouse"), "Tất cả"),
        E(g("from")), E(g("to")), E(g("actor")), E(g("ref")), E(csv_link), events_table(rows, user))
    return page(title, body, user, "/history", msg, err, csrf=sess["csrf"])


def view_reconcile(conn, user, sess, form, result=None, msg=None, err=None):
    f = form or {}
    body = """<form method="post" action="/reconcile" class="box no-print"><div class="row">%s%s
<label>Mốc Event ID<input name="at" type="number" min="1" value="%s"></label>
<label>Số kiểm đếm thực tế<input name="counted" type="number" min="0" value="%s"></label>
<button class="p">Tái tạo &amp; đối chiếu</button></div>
<p class="hint" style="margin-bottom:0">Đối soát chỉ đọc (UC-07 · MH-08): hệ thống ưu tiên đọc
Snapshot gần nhất trước mốc rồi phát lại (replay) các sự kiện đến mốc và so với số kiểm đếm.</p></form>""" % (
        hidden(sess), _sku_wh_fields(conn, f.get("sku", ""), f.get("warehouse", ""), False),
        E(f.get("at", "")), E(f.get("counted", "")))
    if result:
        r = result
        cls = "pos" if r["difference"] == 0 else "neg"
        snap_txt = (
            "Snapshot #%d (tại Event #%d) + %d sự kiện sau snapshot"
            % (r["snapshot_id"], r["snapshot_event_id"], r["events_applied"])
            if r.get("snapshot_id") else "Chưa có snapshot (cộng trực tiếp %d sự kiện từ đầu)" % r["events_applied"]
        )
        hist_link = "/history?" + urlencode({"sku": r["sku"], "warehouse": r["warehouse"]})
        if r["difference"] != 0 and inv.can(user["role"], "adjust"):
            adj_link = "/adjust?" + urlencode({"sku": r["sku"], "warehouse": r["warehouse"],
                                               "delta": r["difference"], "reason": "Sai lệch kiểm kê"})
            adj_btn = '<a href="%s" class="btn-link" style="background:#3b5a80;color:#fff;border-color:#3b5a80">→ Tạo lệnh điều chỉnh tồn có biên bản</a>' % E(adj_link)
        elif r["difference"] != 0:
            adj_btn = '<button type="button" class="p" disabled title="Chỉ Quản lý kho được phép điều chỉnh (BR-10)">Tạo lệnh điều chỉnh (chỉ Quản lý)</button>'
        else:
            adj_btn = '<span class="pos" style="font-weight:600">✓ Số liệu khớp hoàn toàn</span>'
        body += """<div class="cards">
<div class="card"><div>Tồn vật lý tái tạo tại #%d</div><b>%s</b></div>
<div class="card"><div>Đã giữ tại mốc</div><b>%s</b></div>
<div class="card"><div>Số kiểm đếm</div><b>%s</b></div>
<div class="card"><div>Chênh lệch (kiểm đếm − tái tạo)</div><b class="%s">%s</b></div></div>
<div class="banner"><b>Nguồn tái dựng:</b> %s · thời gian xử lý <b>%.3f ms</b> · lịch sử đã đồng bộ đến mốc #%d.</div>
<table><tr><th>SKU</th><th>Kho</th><th>Sự kiện phát lại</th><th>Snapshot gốc</th>
<th>Thời gian replay</th></tr><tr><td>%s</td><td>%s</td><td class="n">%d</td>
<td>%s</td><td class="n">%.3f ms</td></tr></table>
<div class="row no-print" style="margin:12px 0 18px">
<a href="%s" class="btn-link">Xem chuỗi sự kiện</a>
<button type="button" class="p" onclick="window.print()" style="background:#4b5563">In biên bản đối soát</button>
%s</div>""" % (
            r["at_event_id"], num(r["physical"]), num(r["reserved"]), num(r["counted"]), cls,
            ("+" if r["difference"] > 0 else "") + str(r["difference"]), E(snap_txt),
            r["elapsed_ms"], r["at_event_id"], E(r["sku"]), E(r["warehouse"]), r["events_applied"],
            ("Snapshot #%d (mốc #%d)" % (r["snapshot_id"], r["snapshot_event_id"])
             if r.get("snapshot_id") else "Không (replay toàn bộ)"),
            r["elapsed_ms"], E(hist_link), adj_btn)

    snaps = inv.list_snapshots(conn, limit=10)
    body += """<div class="box no-print" style="background:#fff;border:1px solid #cfd6e0;border-radius:8px;padding:14px;margin-top:16px">
<div class="row" style="justify-content:space-between;align-items:center">
<div><b>Ảnh chụp số dư (Balance Snapshots)</b><div class="hint">Chốt số dư hiện tại để rút ngắn số sự kiện cần replay (QAS-6).</div></div>
<form method="post" action="/reconcile/snapshot">%s<button class="p">Chốt Snapshot hiện tại</button></form></div>""" % hidden(sess)
    if snaps:
        body += '<table style="margin-top:10px"><tr><th>Snapshot ID</th><th>SKU</th><th>Kho</th><th>Mốc Event ID</th><th>Tồn vật lý</th><th>Đã giữ</th><th>Tạo lúc (UTC)</th></tr>'
        for sp in snaps:
            body += ('<tr><td>#%d</td><td>%s</td><td>%s</td><td>#%d</td><td class="n">%s</td>'
                     '<td class="n">%s</td><td>%s</td></tr>'
                     % (sp["id"], E(sp["sku"]), E(sp["warehouse"]), sp["as_of_event_id"],
                        num(sp["physical"]), num(sp["reserved"]), E(sp["created_at"][:19].replace("T", " "))))
        body += "</table>"
    else:
        body += '<p class="hint" style="margin:8px 0 0">Chưa có snapshot nào. Bấm "Chốt Snapshot hiện tại" để tạo mốc tái dựng nhanh.</p>'
    body += "</div>"
    return page("Đối soát số dư tại mốc kiểm kê", body, user, "/reconcile", msg, err, csrf=sess["csrf"])


def view_adjust(conn, user, sess, msg=None, err=None, form=None):
    f = form or {}
    stocks = inv.list_stock(conn, user, include_inactive=True)
    stock_map = {"%s|%s" % (r["sku"], r["warehouse"]): {"p": r["physical"], "r": r["reserved"]}
                 for r in stocks}
    body = """<div class="info-grid">
<div class="info-item"><span>SKU / Kho đang chọn</span><b id="adj_pair">–</b></div>
<div class="info-item"><span>Tồn vật lý hiện tại</span><b id="adj_phys">–</b></div>
<div class="info-item"><span>Lượng đang giữ</span><b id="adj_res">–</b></div>
<div class="info-item"><span>Mức giảm tối đa cho phép</span><b id="adj_maxneg" class="neg">–</b></div></div>
<form method="post" action="/adjust" class="box"><div class="row">%s%s
<label>Lượng điều chỉnh (có dấu) *<input name="delta" type="number" value="%s" placeholder="-1 hoặc +5"></label>
<label>Mã lý do *<select name="reason">%s</select></label>
<label>Số biên bản kiểm kê *<input name="doc_ref" placeholder="BB-KK-2026-01" value="%s"></label>
<label>Ghi chú<input name="note" placeholder="Mô tả chi tiết sai lệch (tùy chọn)" value="%s" style="min-width:220px"></label>
<button class="p">Ghi điều chỉnh</button></div>
<p class="hint" style="margin-bottom:0">Bắt buộc có lý do và biên bản (BR-10 · MH-09). Không cho phép tồn vật lý sau điều chỉnh nhỏ hơn
lượng đang giữ. Điều chỉnh được ghi thành sự kiện ADJUST mới, không sửa sự kiện cũ.</p>
</form>%s
<script>
(function(){
  var sm=%s;
  var s=document.querySelector('select[name="sku"]'), w=document.querySelector('select[name="warehouse"]');
  function upd(){
    var k=(s?s.value:'')+'|'+(w?w.value:''), m=sm[k];
    document.getElementById('adj_pair').textContent=(s&&w)?(s.value+' / '+w.value):'–';
    document.getElementById('adj_phys').textContent=m?String(m.p):'0';
    document.getElementById('adj_res').textContent=m?String(m.r):'0';
    document.getElementById('adj_maxneg').textContent=m?('-'+String(m.p-m.r)):'0';
  }
  if(s)s.addEventListener('change',upd);
  if(w)w.addEventListener('change',upd);
  upd();
})();
</script>""" % (
        hidden(sess), _sku_wh_fields(conn, f.get("sku", ""), f.get("warehouse", ""), False),
        E(f.get("delta", "")),
        options([(x, x) for x in ("Mất mát", "Hư hỏng trong kho", "Sai lệch kiểm kê",
                                  "Tìm thấy thêm")], f.get("reason", "Sai lệch kiểm kê")),
        E(f.get("doc_ref", "")), E(f.get("note", "")),
        _recent(conn, user, ["ADJUST"], "Điều chỉnh gần đây"), json.dumps(stock_map))
    return page("Điều chỉnh tồn theo biên bản", body, user, "/adjust", msg, err, csrf=sess["csrf"])


# =============================================================== bộ xử lý HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "EWMSDemo/1.0"

    def log_message(self, fmt, *args):
        if not getattr(self.server, "quiet", False):
            sys.stderr.write("%s  %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    # ---------- tiện ích
    def _session(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        sid = c["ewms_sid"].value if "ewms_sid" in c else None
        return sid, SESSIONS.get(sid)

    def _send(self, status, body, ctype="text/html; charset=utf-8", headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, to, headers=None):
        h = {"Location": to}
        h.update(headers or {})
        self._send(303, "", headers=h)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj, ensure_ascii=False, indent=1),
                   "application/json; charset=utf-8")

    def _form(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8") if n else ""
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype:
            if not raw.strip():
                return {}
            try:
                obj = json.loads(raw)
                return obj if isinstance(obj, dict) else {}
            except ValueError:
                return {}
        return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}

    # ---------- GET
    def do_GET(self):
        url = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(url.query).items()}
        path = url.path
        if path == "/favicon.ico":
            return self._send(204, "")
        sid, sess = self._session()
        if path == "/login":
            if sess:
                return self._redirect(ROLE_HOME.get(sess["user"]["role"], "/"))
            info = None
            if qs.get("registered") == "1":
                u_reg = qs.get("username", "")
                info = ("Đăng ký tài khoản '%s' thành công! Vui lòng đăng nhập." % u_reg
                        if u_reg else "Đăng ký tài khoản thành công! Vui lòng đăng nhập.")
            elif qs.get("logged_out") == "1":
                info = "Bạn đã đăng xuất khỏi hệ thống."
            return self._send(200, view_login(info=info, username=qs.get("username", "")))
        if path == "/register":
            if sess:
                return self._redirect(ROLE_HOME.get(sess["user"]["role"], "/"))
            return self._send(200, view_register())
        if not sess:
            if path.startswith("/api/"):
                return self._json(401, {"error": "Bạn cần đăng nhập."})
            return self._redirect("/login")
        user = sess["user"]
        conn = database.connect(DB_PATH)
        try:
            routes = {
                "/": ("view_stock", lambda: view_dashboard(conn, user, sess, qs.get("q", ""),
                                                           qs.get("wh", ""))),
                "/catalog": ("catalog", lambda: view_catalog(conn, user, sess, qs.get("tab", "sku"))),
                "/inbound": ("receive", lambda: view_inbound(conn, user, sess)),
                "/outbound": ("view_outbound", lambda: view_outbound(conn, user, sess)),
                "/orders": ("view_orders", lambda: view_orders(conn, user, sess, qs)),
                "/returns": ("return", lambda: view_returns(conn, user, sess, form=qs)),
                "/history": ("view_history", lambda: view_history(conn, user, sess, qs)),
                "/reconcile": ("reconcile", lambda: view_reconcile(conn, user, sess, qs)),
                "/adjust": ("adjust", lambda: view_adjust(conn, user, sess, form=qs)),
                "/api-docs": ("api_docs", lambda: view_api_docs(conn, user, sess)),
            }
            if path in routes:
                perm, render = routes[path]
                inv.require(user, perm)
                return self._send(200, render())
            if path == "/history.csv":
                rows = inv.list_events(conn, user, qs.get("sku", ""), qs.get("warehouse", ""),
                                       qs.get("actor", ""), qs.get("ref", ""), qs.get("type", ""),
                                       qs.get("from", ""), qs.get("to", ""), limit=100000)
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["event_id", "recorded_at_utc", "type", "sku", "warehouse",
                            "location_code", "d_physical", "d_reserved", "actor", "reason", "ref"])
                for e in rows:
                    loc_v = e["location_code"] if "location_code" in e.keys() else ""
                    w.writerow([e["id"], e["recorded_at"], e["type"], e["sku"], e["warehouse"],
                                loc_v or "", e["d_physical"], e["d_reserved"], e["actor"],
                                e["reason"], e["ref"]])
                return self._send(200, "﻿" + buf.getvalue(), "text/csv; charset=utf-8",
                                  {"Content-Disposition": 'attachment; filename="events.csv"'})
            if path in ("/api/stock", "/api/v1/balances"):
                q_val = qs.get("q") or qs.get("sku", "")
                rows = inv.list_stock(conn, user, q_val, qs.get("warehouse", ""))
                return self._json(200, [dict(r) for r in rows])
            if path == "/api/orders":
                inv.require(user, "view_orders")
                rows = inv.list_orders(conn, qs.get("status") or None, qs.get("q", ""),
                                       qs.get("warehouse", ""))
                return self._json(200, [dict(r) for r in rows])
            if path in ("/api/events", "/api/v1/events"):
                rows = inv.list_events(conn, user, qs.get("sku", ""), qs.get("warehouse", ""),
                                       qs.get("actor", ""), qs.get("ref", ""), qs.get("type", ""),
                                       qs.get("from", ""), qs.get("to", ""))
                return self._json(200, [dict(r) for r in rows])
            return self._send(404, page("Không tìm thấy", "<p>Trang không tồn tại.</p>", user,
                                        csrf=sess["csrf"]))
        except inv.EWMSError as e:
            if path.startswith("/api/"):
                return self._json(e.http_status, {"error": str(e)})
            return self._send(e.http_status, page("Không thể thực hiện", "", user, path,
                                                  err=str(e), csrf=sess["csrf"]))
        finally:
            conn.close()

    # ---------- POST
    def do_POST(self):
        path = urlparse(self.path).path
        form = self._form()
        if path == "/login":
            return self._login(form)
        if path == "/register":
            return self._register(form)
        sid, sess = self._session()
        if not sess:
            if path.startswith("/api/"):
                return self._json(401, {"error": "Bạn cần đăng nhập."})
            return self._send(401, view_login("Phiên đăng nhập đã hết, vui lòng đăng nhập lại."))
        csrf_val = str(form.get("csrf") or self.headers.get("X-CSRF-Token") or "")
        if not secrets.compare_digest(csrf_val, sess["csrf"]):
            if path.startswith("/api/"):
                return self._json(403, {"error": "Token CSRF không hợp lệ (403)."})
            return self._send(403, page("Từ chối", "", sess["user"],
                                        err="Token biểu mẫu không hợp lệ (403).",
                                        csrf=sess["csrf"]))
        if path == "/logout":
            SESSIONS.pop(sid, None)
            return self._redirect("/login?logged_out=1",
                                  {"Set-Cookie": "ewms_sid=; Max-Age=0; Path=/"})
        user = sess["user"]
        if path.startswith("/api/oms/") or path.startswith("/api/v1/"):
            return self._api_oms(user, path, form)
        rk = form.get("request_key") or None
        conn = database.connect(DB_PATH)
        status, html_out = 200, None
        try:
            try:
                html_out = self._dispatch(conn, user, sess, path, form, rk)
                if html_out is None:
                    status, html_out = 404, page("Không tìm thấy", "", user,
                                                 err="Sai đường dẫn.", csrf=sess["csrf"])
            except inv.EWMSError as e:
                status = e.http_status
                html_out = self._rerender(conn, user, sess, path, form, str(e))
            self._send(status, html_out)
        finally:
            conn.close()

    def _api_oms(self, user, path, data):
        conn = database.connect(DB_PATH)
        try:
            rk = data.get("request_key") or self.headers.get("Idempotency-Key") or None
            if path in ("/api/oms/reserve", "/api/v1/reservations"):
                ref = data.get("order_ref") or data.get("orderRef")
                hm = data.get("hold_minutes") if data.get("hold_minutes") is not None else data.get("holdMinutes", 30)
                eid = inv.reserve(conn, user, ref, data.get("sku"),
                                  data.get("warehouse"), data.get("qty"), rk, hold_minutes=hm)
                s = inv.get_stock(conn, str(data.get("sku") or ""), str(data.get("warehouse") or ""))
                o = inv.get_order(conn, str(ref or ""))
                return self._json(200, {
                    "ok": True,
                    "event_id": eid,
                    "order_ref": str(ref or "").strip().upper(),
                    "expires_at": o["expires_at"] if o else None,
                    "stock": dict(s) if s else None,
                })
            if path == "/api/oms/cancel" or (
                path.startswith("/api/v1/reservations/") and path.endswith("/release")
            ):
                ref = data.get("order_ref") or data.get("orderRef")
                if not ref and path.startswith("/api/v1/reservations/"):
                    ref = path.split("/")[4]
                qty = data.get("qty")
                if qty is None and ref:
                    o0 = inv.get_order(conn, ref)
                    if o0:
                        qty = o0["qty"]
                eid = inv.cancel(conn, user, ref, qty,
                                 data.get("reason") or "OMS hủy đơn", rk)
                return self._json(200, {
                    "ok": True,
                    "event_id": eid,
                    "order_ref": str(ref or "").strip().upper(),
                })
            return self._json(404, {"error": "Endpoint OMS không tồn tại."})
        except inv.EWMSError as e:
            return self._json(e.http_status, {"error": str(e)})
        finally:
            conn.close()

    def _register(self, form):
        conn = database.connect(DB_PATH)
        try:
            user = inv.register_user(
                conn,
                form.get("username"),
                form.get("full_name"),
                form.get("password"),
                form.get("confirm_password"),
                form.get("role", "thukho"),
            )
        except inv.EWMSError as e:
            return self._send(e.http_status, view_register(str(e), form))
        finally:
            conn.close()
        return self._redirect("/login?" + urlencode({"registered": "1",
                                                     "username": user["username"]}))

    def _login(self, form):
        username = (form.get("username") or "").strip().lower()
        password = form.get("password") or ""
        if not username or not password:
            return self._send(400, view_login("Vui lòng nhập đầy đủ tên đăng nhập và mật khẩu.",
                                              username=username))
        rec = LOGIN_FAILS.get(username, [0, 0])
        if rec[1] > time.time():
            return self._send(403, view_login("Tài khoản tạm khóa %d phút do nhập sai nhiều lần."
                                              % (LOCK_SECONDS // 60), username=username))
        conn = database.connect(DB_PATH)
        try:
            user = inv.authenticate(conn, username, password)
        finally:
            conn.close()
        if not user:
            rec[0] += 1
            if rec[0] >= MAX_FAILS:
                rec = [0, time.time() + LOCK_SECONDS]
                LOGIN_FAILS[username] = rec
                return self._send(401, view_login("Sai thông tin đăng nhập. Tài khoản tạm khóa"
                                                  " %d phút." % (LOCK_SECONDS // 60),
                                                  username=username))
            LOGIN_FAILS[username] = rec
            return self._send(401, view_login("Tên đăng nhập hoặc mật khẩu không đúng. Còn %d lần"
                                              " thử." % (MAX_FAILS - rec[0]), username=username))
        LOGIN_FAILS.pop(username, None)
        sid = secrets.token_urlsafe(24)
        SESSIONS[sid] = {"user": user, "csrf": secrets.token_urlsafe(24)}
        dest = ROLE_HOME.get(user["role"], "/")
        return self._redirect(dest, {"Set-Cookie": "ewms_sid=%s; HttpOnly; SameSite=Strict; Path=/"
                                     % sid})

    def _dispatch(self, conn, user, sess, path, f, rk):
        g = f.get
        if path == "/inbound":
            loc_code = (g("location_code") or "").strip().upper() or None
            eid = inv.receive(conn, user, g("sku"), g("warehouse"), g("qty"), g("doc_ref"),
                              g("reason"), rk, location_code=loc_code)
            s = inv.get_stock(conn, g("sku"), g("warehouse"))
            loc_txt = (" · Ô kệ %s" % E(loc_code)) if loc_code else ""
            return view_inbound(conn, user, sess,
                                msg="Đã nhập kho. Sự kiện #%d · Tồn vật lý hiện tại: %d%s."
                                % (eid, s["physical"], loc_txt))
        if path == "/outbound/reserve":
            eid = inv.reserve(conn, user, g("order_ref"), g("sku"), g("warehouse"), g("qty"), rk,
                              hold_minutes=g("hold_minutes", "30"))
            s = inv.get_stock(conn, g("sku"), g("warehouse"))
            return view_outbound(conn, user, sess, msg="Đã giữ hàng cho đơn %s. Sự kiện #%d. Khả"
                                 " dụng còn %d." % (E(g("order_ref").upper()), eid,
                                                    s["available"]))
        if path == "/outbound/ship":
            eid = inv.ship(conn, user, g("order_ref"), g("qty"), rk,
                           expected_sku=g("expected_sku"), location_code=g("location_code"))
            return view_outbound(conn, user, sess, msg="Đã xuất kho đơn %s. Sự kiện #%d."
                                 % (E(g("order_ref").upper()), eid))
        if path == "/outbound/cancel":
            eid = inv.cancel(conn, user, g("order_ref"), g("qty"), g("reason"), rk)
            return view_outbound(conn, user, sess, msg="Đã hủy giữ đơn %s. Sự kiện #%d."
                                 % (E(g("order_ref").upper()), eid))
        if path == "/outbound/release-expired":
            inv.require(user, "cancel")
            released = inv.release_expired(conn)
            msg = ("Đã giải phóng %d lượt giữ quá hạn: %s." % (len(released), ", ".join(released))
                   if released else "Không có lượt giữ nào quá hạn cần giải phóng.")
            return view_outbound(conn, user, sess, msg=msg)
        if path == "/returns":
            if "good_qty" in f or "damaged_qty" in f:
                res = inv.inspect_return(conn, user, g("order_ref"), g("good_qty", "0"),
                                         g("damaged_qty", "0"), g("reason"), rk)
                parts = []
                if res["good_qty"] > 0:
                    parts.append("Đạt QC +%d (#%d, tồn vật lý %d → %d)"
                                 % (res["good_qty"], res["ok_event_id"],
                                    res["old_physical"], res["new_physical"]))
                if res["damaged_qty"] > 0:
                    parts.append("Hỏng %d (#%d, chuyển khu cách ly, Δ tồn = 0)"
                                 % (res["damaged_qty"], res["damaged_event_id"]))
                return view_returns(conn, user, sess,
                                    msg="Đã ghi nhận hoàn (phiếu #QC-%d): %s."
                                    % (res["inspection_id"], " · ".join(parts)))
            eid = inv.return_goods(conn, user, g("order_ref"), g("qty"), g("qc") == "ok",
                                   g("reason"), rk)
            return view_returns(conn, user, sess, msg="Đã ghi nhận hoàn. Sự kiện #%d." % eid)
        if path == "/adjust":
            reason = (g("reason") or "").strip()
            note = (g("note") or "").strip()
            full_reason = ("%s — %s" % (reason, note)) if (reason and note) else reason
            eid = inv.adjust(conn, user, g("sku"), g("warehouse"), g("delta"), full_reason,
                             g("doc_ref"), rk)
            return view_adjust(conn, user, sess, form={"sku": g("sku"), "warehouse":
                               g("warehouse")}, msg="Đã ghi điều chỉnh. Sự kiện #%d." % eid)
        if path == "/reconcile":
            r = inv.reconcile(conn, user, g("sku"), g("warehouse"), g("at"), g("counted"))
            return view_reconcile(conn, user, sess, f, r)
        if path == "/reconcile/snapshot":
            cnt = inv.create_snapshot(conn, user)
            return view_reconcile(conn, user, sess, f,
                                  msg=("Đã chốt %d snapshot số dư mới tại các mốc hiện tại." % cnt
                                       if cnt else "Tất cả số dư hiện tại đã có snapshot ở mốc mới nhất."))
        if path.startswith("/catalog/"):
            action = path.split("/")[2]
            tab = "sku"
            if action == "add":
                inv.add_product(conn, user, g("sku"), g("name"), g("uom", "Cái"))
                text = "Đã thêm SKU %s." % E(g("sku").upper())
            elif action == "rename":
                inv.rename_product(conn, user, g("sku"), g("name"))
                text = "Đã đổi tên SKU %s." % E(g("sku").upper())
            elif action in ("deactivate", "activate"):
                inv.set_product_active(conn, user, g("sku"), action == "activate")
                text = "Đã cập nhật trạng thái SKU %s." % E(g("sku").upper())
            elif action == "add-warehouse":
                tab = "warehouse"
                wh_id = inv.add_warehouse(conn, user, g("wh_id"), g("name"), g("address", ""))
                text = "Đã thêm kho %s." % E(wh_id)
            elif action == "add-location":
                tab = "location"
                code = inv.add_location(conn, user, g("warehouse"), g("zone_code"),
                                        g("bin_code"), g("capacity"))
                text = "Đã thêm vị trí ô kệ %s." % E(code)
            else:
                return None
            return view_catalog(conn, user, sess, tab=tab, msg=text)
        return None

    def _rerender(self, conn, user, sess, path, form, err):
        """Hiển thị lại màn hình kèm thông báo lỗi; nếu vai trò không được xem màn hình
        thì chỉ hiển thị thông báo."""
        need = {"/inbound": "receive", "/returns": "return", "/adjust": "adjust",
                "/reconcile": "reconcile", "/reconcile/snapshot": "reconcile",
                "/outbound/reserve": "reserve", "/outbound/ship": "ship",
                "/outbound/cancel": "cancel", "/outbound/release-expired": "cancel",
                "/outbound": "view_outbound"}
        perm = need.get(path, "catalog" if path.startswith("/catalog") else None)
        if perm is None or not inv.can(user["role"], perm):
            return page("Không thể thực hiện", "", user, path, err=err, csrf=sess["csrf"])
        if path == "/inbound":
            return view_inbound(conn, user, sess, err=err, form=form)
        if path.startswith("/outbound"):
            return view_outbound(conn, user, sess, err=err, form=form)
        if path == "/returns":
            return view_returns(conn, user, sess, err=err, form=form)
        if path == "/adjust":
            return view_adjust(conn, user, sess, err=err, form=form)
        if path.startswith("/reconcile"):
            return view_reconcile(conn, user, sess, form, err=err)
        tab = ("warehouse" if path == "/catalog/add-warehouse" else
               "location" if path == "/catalog/add-location" else "sku")
        return view_catalog(conn, user, sess, tab=tab, err=err)


def _start_expiry_worker(db_path, stop_event, interval=30):
    def loop():
        while not stop_event.wait(interval):
            conn = None
            try:
                conn = database.connect(db_path)
                inv.release_expired(conn)
            except Exception:
                pass
            finally:
                if conn:
                    conn.close()
    t = threading.Thread(target=loop, daemon=True, name="ewms-expiry-worker")
    t.start()
    return t


def make_server(host=HOST, port=PORT, db_path=None, quiet=False):
    global DB_PATH
    if db_path:
        DB_PATH = db_path
    database.init_db(DB_PATH).close()
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.quiet = quiet
    return srv


def main():
    ap = argparse.ArgumentParser(description="Bản demo EWMS - Nhóm 3")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--db", default=DB_PATH, help="đường dẫn tệp SQLite")
    ap.add_argument("--reset", action="store_true", help="xóa dữ liệu, tạo lại dữ liệu mẫu")
    a = ap.parse_args()
    if a.reset:
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(a.db + suffix):
                os.remove(a.db + suffix)
        print("Đã xóa dữ liệu cũ, tạo lại dữ liệu mẫu.")
    srv = make_server(HOST, a.port, a.db)
    stop_ev = threading.Event()
    _start_expiry_worker(a.db, stop_ev, interval=30)
    print("EWMS demo đang chạy tại http://%s:%d  (Ctrl+C để dừng)" % (HOST, a.port))
    print("Tài khoản: quanly/quanly123 · thukho/thukho123 · qc01/qc01123 · kiemtoan/kiemtoan123 · oms/oms123")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        stop_ev.set()
        print("\nĐã dừng.")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
