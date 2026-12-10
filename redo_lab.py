#!/usr/bin/env python3
"""
Redo log capacity lab -- companion to "MySQL Under Pressure, part 6".

  sudo python3 redo_lab.py defaults
        prints redo defaults and limits as the server reports them
  sudo python3 redo_lab.py run --capacity 8M --secs 90
        write-heavy workload; samples throughput, checkpoint age, dirty pages, redo write rate every 0.5 s
  sudo python3 redo_lab.py crash --capacity 1G --secs 60
        same workload, then SIGKILL mysqld and time crash recovery on restart

Workload: --threads threads (default 8), each running
     BEGIN; UPDATE lab.big SET v = v + 1, pad = <200 random-ish bytes> WHERE id IN (<20 random ids>); COMMIT
  against lab.big (--rows rows, default 2,000,000; ~0.5 GB), buffer pool --bp (default 2G) so the data stays cached
  and redo / checkpointing, not reads, is the limit.
"""
import argparse, json, os, random, re, signal, subprocess, threading, time
import pymysql
import lab

def size(s):
    m = re.fullmatch(r"(\d+)([KMG]?)", s.upper()); n = int(m.group(1))
    return n * {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}[m.group(2)]

def status(c, *names):
    rows = lab.q(c, "SHOW GLOBAL STATUS WHERE Variable_name IN (" + ",".join(f"'{n}'" for n in names) + ")")
    return {k: int(v) if str(v).isdigit() else v for k, v in rows}

def start(a, capacity):
    lab.EXTRA[:] = [f"--innodb-buffer-pool-size={a.bp}", f"--innodb-redo-log-capacity={capacity}",
                    f"--innodb-flush-log-at-trx-commit={a.trx}"] + a.extra
    return lab.start(a.trx, 1)

def load(c, rows):
    lab.q(c, "CREATE DATABASE IF NOT EXISTS lab")
    lab.q(c, "DROP TABLE IF EXISTS lab.big")
    lab.q(c, "CREATE TABLE lab.big (id INT PRIMARY KEY, v BIGINT NOT NULL, pad CHAR(200) NOT NULL) ENGINE=InnoDB")
    lab.q(c, "SET SESSION cte_max_recursion_depth = 100000000")
    step = 500_000
    for lo in range(1, rows + 1, step):
        hi = min(rows, lo + step - 1)
        lab.q(c, f"""INSERT INTO lab.big WITH RECURSIVE s(n) AS (SELECT {lo} UNION ALL SELECT n+1 FROM s WHERE n<{hi})
                     SELECT n, 0, REPEAT('x',200) FROM s""")
    # warm the buffer pool so reads don't dominate
    lab.q(c, "SELECT COUNT(*), SUM(v) FROM lab.big")

def workload(a, stop, lat, counters, lk):
    def worker(seed):
        c = lab.conn(); cur = c.cursor(); rnd = random.Random(seed)
        while not stop.is_set():
            ids = ",".join(str(rnd.randrange(1, a.rows + 1)) for _ in range(20))
            ch = chr(65 + rnd.randrange(26))
            s = time.perf_counter()
            cur.execute("BEGIN")
            cur.execute(f"UPDATE lab.big SET v = v + 1, pad = REPEAT('{ch}', 200) WHERE id IN ({ids})")
            cur.execute("COMMIT")
            e = time.perf_counter()
            with lk:
                counters["commits"] += 1; lat.append((e, e - s))
    ths = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(a.threads)]
    for t in ths: t.start()
    return ths

def run(a):
    cap = size(a.capacity)
    lab.init(); p = start(a, cap); c = lab.conn()
    load(c, a.rows)
    lab.q(c, "SET GLOBAL innodb_monitor_enable = 'log_lsn_checkpoint_age'")
    cfg = dict(zip(["redo_capacity", "bp", "io_capacity", "io_capacity_max", "adaptive_flushing_lwm", "max_dirty_pages_pct",
                    "page_cleaners", "flush_log_at_trx_commit", "flush_method"],
                   lab.q(c, """SELECT @@innodb_redo_log_capacity, @@innodb_buffer_pool_size, @@innodb_io_capacity,
                               @@innodb_io_capacity_max, @@innodb_adaptive_flushing_lwm, @@innodb_max_dirty_pages_pct,
                               @@innodb_page_cleaners, @@innodb_flush_log_at_trx_commit, @@innodb_flush_method""")[0]))
    time.sleep(2)
    stop = threading.Event(); lat = []; counters = dict(commits=0); lk = threading.Lock()
    T0 = time.perf_counter(); samples = []; events = []
    ths = workload(a, stop, lat, counters, lk)
    prev = status(c, "Innodb_os_log_written", "Innodb_buffer_pool_pages_flushed", "Innodb_buffer_pool_wait_free")
    prev_commits = 0; prev_t = time.perf_counter()
    resized = False
    while time.perf_counter() - T0 < a.secs:
        time.sleep(0.5)
        if a.resize_to and not resized and time.perf_counter() - T0 >= a.resize_at:
            lab.q(c, f"SET GLOBAL innodb_redo_log_capacity = {size(a.resize_to)}"); resized = True
            cap = size(a.resize_to); events.append((round(time.perf_counter() - T0, 2), f"SET GLOBAL innodb_redo_log_capacity = {a.resize_to}"))
        now = time.perf_counter()
        st = status(c, "Innodb_redo_log_current_lsn", "Innodb_redo_log_checkpoint_lsn", "Innodb_buffer_pool_pages_dirty",
                    "Innodb_os_log_written", "Innodb_buffer_pool_pages_flushed", "Innodb_buffer_pool_wait_free",
                    "Innodb_redo_log_physical_size", "Innodb_redo_log_logical_size", "Innodb_redo_log_capacity_resized",
                    "Innodb_redo_log_resize_status")
        with lk:
            commits = counters["commits"]
            win = [d for e, d in lat if e > prev_t]
        dt = now - prev_t
        samples.append(dict(t=round(now - T0, 2),
            commits_per_s=round((commits - prev_commits) / dt),
            max_commit_ms=round(max(win) * 1000, 1) if win else None,
            checkpoint_age_mb=round((st["Innodb_redo_log_current_lsn"] - st["Innodb_redo_log_checkpoint_lsn"]) / 2**20, 2),
            age_pct_of_capacity=round(100 * (st["Innodb_redo_log_current_lsn"] - st["Innodb_redo_log_checkpoint_lsn"]) / cap, 1),
            dirty_pages=st["Innodb_buffer_pool_pages_dirty"],
            redo_mb_per_s=round((st["Innodb_os_log_written"] - prev["Innodb_os_log_written"]) / dt / 2**20, 2),
            pages_flushed_per_s=round((st["Innodb_buffer_pool_pages_flushed"] - prev["Innodb_buffer_pool_pages_flushed"]) / dt),
            wait_free=st["Innodb_buffer_pool_wait_free"] - prev["Innodb_buffer_pool_wait_free"],
            redo_physical_mb=round(st["Innodb_redo_log_physical_size"] / 2**20, 1),
            capacity_resized_mb=round(int(st["Innodb_redo_log_capacity_resized"]) / 2**20), resize_status=st["Innodb_redo_log_resize_status"]))
        prev = st; prev_commits = commits; prev_t = now
    stop.set()
    for t in ths: t.join(10)
    allat = sorted(d for _, d in lat)
    pct = lambda q: round(allat[int(q * (len(allat) - 1))] * 1000, 1)
    steady = [s["commits_per_s"] for s in samples if s["t"] > 10]
    med = sorted(steady)[len(steady) // 2]
    summary = dict(commits=len(allat), commits_per_s=round(len(allat) / a.secs), p50_ms=pct(0.5), p99_ms=pct(0.99),
                   p999_ms=pct(0.999), max_ms=round(allat[-1] * 1000, 1),
                   median_window_commits_per_s=med,
                   stall_windows=sum(1 for x in steady if x < 0.25 * med), windows=len(steady),
                   max_checkpoint_age_pct=max(s["age_pct_of_capacity"] for s in samples),
                   mean_redo_mb_per_s=round(sum(s["redo_mb_per_s"] for s in samples) / len(samples), 2))
    lab.stop(p)
    return dict(mode="run", capacity=a.capacity, cfg=cfg, args=vars(a), summary=summary, samples=samples, events=events)

def crash(a):
    cap = size(a.capacity)
    lab.init(); p = start(a, cap); c = lab.conn()
    load(c, a.rows); time.sleep(2)
    stop = threading.Event(); lat = []; counters = dict(commits=0); lk = threading.Lock()
    ths = workload(a, stop, lat, counters, lk)
    time.sleep(a.secs)
    st = status(c, "Innodb_redo_log_current_lsn", "Innodb_redo_log_checkpoint_lsn", "Innodb_buffer_pool_pages_dirty")
    age = st["Innodb_redo_log_current_lsn"] - st["Innodb_redo_log_checkpoint_lsn"]
    os.kill(p.pid, signal.SIGKILL); p.wait(); stop.set()
    errlog_before = len(open(lab.ERRLOG).read())
    t0 = time.perf_counter(); p = start(a, cap); recovery_s = round(time.perf_counter() - t0, 2)
    log = open(lab.ERRLOG).read()[errlog_before:]
    lines = [l.strip() for l in log.splitlines() if re.search(r"recover|Apply|apply batch|LSN|redo log", l, re.I)][:20]
    lab.stop(p)                                   # clean shutdown
    t1 = time.perf_counter(); p = start(a, cap); clean_start_s = round(time.perf_counter() - t1, 2)
    lab.stop(p)
    return dict(mode="crash", capacity=a.capacity, args=vars(a), checkpoint_age_mb_at_kill=round(age / 2**20, 1),
                dirty_pages_at_kill=st["Innodb_buffer_pool_pages_dirty"], restart_to_ready_s=recovery_s,
                clean_restart_s=clean_start_s, recovery_log=lines)

def defaults(a):
    lab.init(); lab.EXTRA[:] = []; p = lab.start(1, 1); c = lab.conn()
    out = dict(zip(["innodb_redo_log_capacity", "innodb_buffer_pool_size", "innodb_io_capacity", "innodb_io_capacity_max",
                    "innodb_adaptive_flushing", "innodb_adaptive_flushing_lwm", "innodb_dedicated_server", "innodb_log_buffer_size"],
               lab.q(c, """SELECT @@innodb_redo_log_capacity, @@innodb_buffer_pool_size, @@innodb_io_capacity, @@innodb_io_capacity_max,
                           @@innodb_adaptive_flushing, @@innodb_adaptive_flushing_lwm, @@innodb_dedicated_server, @@innodb_log_buffer_size""")[0]))
    out["redo_files"] = lab.q(c, "SELECT COUNT(*), SUM(SIZE_IN_BYTES) FROM performance_schema.innodb_redo_log_files")[0]
    out["redo_dir_files_on_disk"] = len(os.listdir(f"{lab.DATADIR}/#innodb_redo"))
    for v in ("1048576", "8388608"):
        try:
            lab.q(c, f"SET GLOBAL innodb_redo_log_capacity = {v}")
            out[f"set_{v}"] = lab.q(c, "SELECT @@innodb_redo_log_capacity")[0][0]
        except pymysql.err.MySQLError as e:
            out[f"set_{v}"] = f"error {e.args[0]}: {e.args[1]}"
        w = lab.q(c, "SHOW WARNINGS"); out[f"set_{v}_warnings"] = w
    lab.stop(p)
    return dict(mode="defaults", **out)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["run", "crash", "defaults"])
    ap.add_argument("--capacity", default="100M")
    ap.add_argument("--secs", type=float, default=90)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--rows", type=int, default=2_000_000)
    ap.add_argument("--bp", default="2G")
    ap.add_argument("--trx", type=int, default=1)
    ap.add_argument("--extra", action="append", default=[])
    ap.add_argument("--resize-to", default=None, help="run mode: SET GLOBAL innodb_redo_log_capacity to this mid-run")
    ap.add_argument("--resize-at", type=float, default=60)
    a = ap.parse_args()
    print(json.dumps(dict(run=run, crash=crash, defaults=defaults)[a.mode](a), default=str))
