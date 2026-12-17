"""bench_replay.py - Đo thời gian replay (QAS-6) trên ~10.001 sự kiện.

Chạy:  py -3 bench_replay.py [số_sự_kiện] [số_lần_đo]
Dùng tệp SQLite tạm, không ảnh hưởng dữ liệu demo.
"""
import os
import statistics
import sys
import tempfile
import time

import database
import inventory as inv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

N = int(sys.argv[1]) if len(sys.argv) > 1 else 10000
RUNS = int(sys.argv[2]) if len(sys.argv) > 2 else 20
THUKHO = {"username": "thukho", "role": "thukho"}

tmp = tempfile.mkdtemp(prefix="ewms_bench_")
path = os.path.join(tmp, "bench.sqlite3")
database.OPENING_STOCK = [("SP-9988", "K01", 1)] + [(s, w, 0) for s, w, _ in
                                                     database.OPENING_STOCK[1:]]
conn = database.init_db(path)
print("Sinh %d sự kiện nhập/điều chỉnh ..." % N)
t0 = time.perf_counter()
with database.transaction(conn):        # ghi nhanh một lô, vẫn qua bảng events
    for i in range(N):
        wh = "K01" if i % 2 == 0 else "K02"
        conn.execute("INSERT INTO events(type, sku, warehouse, d_physical, d_reserved, actor,"
                     " reason, ref, recorded_at) VALUES ('IN', 'SP-9988', ?, 1, 0, 'bench',"
                     " 'bench', ?, ?)", (wh, "PN-%d" % i, database.utc_now()))
total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
mid = total // 2
print("Đã có %d sự kiện (%.1f s). Đo replay SP-9988/K01 tại mốc #%d, %d lần:"
      % (total, time.perf_counter() - t0, mid, RUNS))
times = []
for _ in range(RUNS):
    t = time.perf_counter()
    r = inv.replay(conn, "SP-9988", "K01", mid)
    times.append((time.perf_counter() - t) * 1000)
print("  tồn tái tạo = %d, số sự kiện đã cộng = %d" % (r["physical"], r["events_applied"]))
print("  trung vị %.2f ms | nhỏ nhất %.2f ms | lớn nhất %.2f ms"
      % (statistics.median(times), min(times), max(times)))
print("  Ngưỡng QAS-6: <= 5000 ms ->", "ĐẠT" if max(times) <= 5000 else "KHÔNG ĐẠT")
conn.close()
