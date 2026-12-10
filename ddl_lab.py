#!/usr/bin/env python3
"""
Part 7: online DDL on a busy table.

Table lab.big (id INT PK, v INT, k INT, pad CHAR(100)), --rows rows, warmed into a 2 GiB buffer pool,
1 GiB redo (so redo stalls from part 6 don't pollute the numbers).
Background load: --writers threads of autocommit `UPDATE lab.big SET v = v + 1 WHERE id = <random>`
plus --readers threads of `SELECT * FROM lab.big WHERE id = <random>`. Every statement is timed.

Modes
  run      : --op one of OPS; baseline --pre s, then the ALTER, then --post s.
             --log-max sets innodb_online_alter_log_max_size first. --replica adds a replica and a heartbeat.
             --versions N first makes N instant ADD/DROP COLUMN changes (row versions) before the load starts.
  versions : how many instant ADD/DROP COLUMN changes a table takes, and the error at the limit.
Each mode prints one JSON line on stdout.
Usage: sudo python3 ddl_lab.py run --op rebuild --rows 2000000
"""
import argparse, json, random, subprocess, threading, time
import pymysql
import lab

OPS = {
    "instant_add":  "ALTER TABLE lab.big ADD COLUMN c_new INT NULL, ALGORITHM=INSTANT",
    "default_add":  "ALTER TABLE lab.big ADD COLUMN c_new INT NULL",
    "add_index":    "ALTER TABLE lab.big ADD INDEX ix_k (k), ALGORITHM=INPLACE, LOCK=NONE",
    "add_index_v":  "ALTER TABLE lab.big ADD INDEX ix_v (v), ALGORITHM=INPLACE, LOCK=NONE",
    "rebuild":      "ALTER TABLE lab.big ENGINE=InnoDB",
    "inplace_add":  "ALTER TABLE lab.big ADD COLUMN c_new INT NULL, ALGORITHM=INPLACE",
    "copy_type":    "ALTER TABLE lab.big MODIFY v BIGINT NOT NULL",
}

RBASE = "/var/lib/mysql-lab-replica"; RDATA = f"{RBASE}/data"; RSOCK = f"{RBASE}/mysqld.sock"

def rconn():
    return pymysql.connect(unix_socket=RSOCK, user="root", autocommit=True)

def start_replica():
    lab.sh(f"rm -rf {RBASE} && mkdir -p {RBASE} && chown mysql:mysql {RBASE}")
    lab.sh(f"mysqld --no-defaults --user=mysql --datadir={RDATA} --initialize-insecure")
    p = subprocess.Popen(["mysqld", "--no-defaults", "--user=mysql", f"--datadir={RDATA}",
        f"--socket={RSOCK}", "--port=3308", f"--log-error={RBASE}/error.log",
        f"--pid-file={RBASE}/mysqld.pid", "--mysqlx=OFF", "--server-id=2",
        "--log-bin=binlog", "--gtid-mode=ON", "--enforce-gtid-consistency=ON",
        "--read-only=ON", "--innodb-buffer-pool-size=1G", "--innodb-redo-log-capacity=1G"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(240):
        try: rconn().close(); return p
        except Exception: time.sleep(0.5)
    raise RuntimeError("replica did not start")

def setup(a):
    lab.EXTRA[:] = ["--innodb-buffer-pool-size=2G", "--innodb-redo-log-capacity=1G"] + a.extra
    lab.init(); p = lab.start(1, 1); c = lab.conn()
    lab.q(c, "CREATE DATABASE lab")
    lab.q(c, "CREATE TABLE lab.big (id INT PRIMARY KEY, v INT NOT NULL, k INT NOT NULL, pad CHAR(100) NOT NULL)")
    lab.q(c, "CREATE TABLE lab.hb (id INT PRIMARY KEY, ts DATETIME(6) NOT NULL)")
    lab.q(c, "INSERT INTO lab.hb VALUES (1, NOW(6))")
    lab.q(c, "SET SESSION cte_max_recursion_depth = 100000000")
    step = 200_000
    for lo in range(1, a.rows + 1, step):
        hi = min(a.rows, lo + step - 1)
        lab.q(c, f"""INSERT INTO lab.big WITH RECURSIVE s(n) AS (SELECT {lo} UNION ALL SELECT n+1 FROM s WHERE n<{hi})
                     SELECT n, 0, FLOOR(RAND()*1000000), REPEAT('x',100) FROM s""")
    lab.q(c, "SELECT COUNT(*), SUM(v) FROM lab.big")  # warm the buffer pool
    return p, c

def table_info(c):
    r = lab.q(c, """SELECT t.TOTAL_ROW_VERSIONS, ts.FILE_SIZE FROM information_schema.INNODB_TABLES t
                    LEFT JOIN information_schema.INNODB_TABLESPACES ts ON ts.SPACE = t.SPACE
                    WHERE t.NAME = 'lab/big'""")[0]
    return dict(total_row_versions=r[0], ibd_mb=round((r[1] or 0) / 2**20, 1))

def make_versions(c, n):
    """n instant changes: alternate ADD and DROP of a scratch column."""
    for i in range(n):
        if i % 2 == 0: lab.q(c, "ALTER TABLE lab.big ADD COLUMN scratch INT NULL, ALGORITHM=INSTANT")
        else:          lab.q(c, "ALTER TABLE lab.big DROP COLUMN scratch, ALGORITHM=INSTANT")

def workers(a, stop, log, lk):
    def writer(seed):
        c = lab.conn(); cur = c.cursor(); rnd = random.Random(seed)
        while not stop.is_set():
            s = time.perf_counter()
            try:
                cur.execute(f"UPDATE lab.big SET v = v + 1 WHERE id = {rnd.randrange(1, a.rows + 1)}"); err = None
            except pymysql.MySQLError as e:
                err = e.args[0]
            e_ = time.perf_counter()
            with lk: log.append(("w", e_, e_ - s, err))
            if a.writer_sleep: time.sleep(a.writer_sleep)
    def reader(seed):
        c = lab.conn(); cur = c.cursor(); rnd = random.Random(seed)
        while not stop.is_set():
            s = time.perf_counter()
            try:
                cur.execute(f"SELECT * FROM lab.big WHERE id = {rnd.randrange(1, a.rows + 1)}"); cur.fetchall(); err = None
            except pymysql.MySQLError as e:
                err = e.args[0]
            e_ = time.perf_counter()
            with lk: log.append(("r", e_, e_ - s, err))
    ths = [threading.Thread(target=writer, args=(i,), daemon=True) for i in range(a.writers)]
    ths += [threading.Thread(target=reader, args=(100 + i,), daemon=True) for i in range(a.readers)]
    for t in ths: t.start()
    return ths

def stats(log, kind, t0, t1, base=None):
    xs = sorted((e, d, err) for k, e, d, err in log if k == kind and t0 < e <= t1)
    ok = [d for e, d, err in xs if err is None]
    errs = {}
    for _, _, err in xs:
        if err is not None: errs[err] = errs.get(err, 0) + 1
    ends = [t0] + [e for e, d, err in xs if err is None] + [t1]
    gap, gap_at = max(((b - x), x) for x, b in zip(ends, ends[1:])) if len(ends) > 1 else (None, None)
    ok.sort()
    pct = lambda q: round(ok[int(q * (len(ok) - 1))] * 1000, 1) if ok else None
    return dict(per_s=round(len(ok) / (t1 - t0)) if t1 > t0 else None, p50_ms=pct(0.5), p99_ms=pct(0.99),
                max_ms=round(ok[-1] * 1000, 1) if ok else None, longest_gap_s=round(gap, 2) if gap else None,
                longest_gap_starts_at=round(gap_at - base, 2) if (gap and base is not None) else None, errors=errs)

def run(a):
    p, c = setup(a)
    rp = None
    if a.replica:
        lab.q(c, "CREATE USER 'repl'@'127.0.0.1' IDENTIFIED BY 'repl'")
        lab.q(c, "GRANT REPLICATION SLAVE ON *.* TO 'repl'@'127.0.0.1'")
        rp = start_replica(); r = rconn()
        lab.q(r, f"""CHANGE REPLICATION SOURCE TO SOURCE_HOST='127.0.0.1', SOURCE_PORT={lab.PORT},
                     SOURCE_USER='repl', SOURCE_PASSWORD='repl', SOURCE_AUTO_POSITION=1, GET_SOURCE_PUBLIC_KEY=1""")
        lab.q(r, "START REPLICA")
        for _ in range(1200):
            if lab.q(r, f"SELECT GTID_SUBSET('{lab.q(c, 'SELECT @@gtid_executed')[0][0]}', @@gtid_executed)")[0][0]: break
            time.sleep(0.5)
        lab.q(r, "SELECT COUNT(*) FROM lab.big")
        rsettings = lab.q(r, "SELECT @@replica_parallel_workers, @@replica_preserve_commit_order")[0]
    if a.versions: make_versions(c, a.versions)
    if a.log_max: lab.q(c, f"SET GLOBAL innodb_online_alter_log_max_size = {a.log_max}")
    cfg = dict(zip(["version", "online_alter_log_max_size", "sort_buffer_size", "redo_capacity", "bp_size"],
                   lab.q(c, """SELECT @@version, @@innodb_online_alter_log_max_size, @@innodb_sort_buffer_size,
                               @@innodb_redo_log_capacity, @@innodb_buffer_pool_size""")[0]))
    before = table_info(c)
    stop = threading.Event(); log = []; lk = threading.Lock(); events = []; samples = []
    T0 = time.perf_counter(); rel = lambda t: round(t - T0, 2)
    workers(a, stop, log, lk)
    if a.replica:
        def heartbeat():
            h = lab.conn()
            while not stop.is_set():
                lab.q(h, "REPLACE INTO lab.hb VALUES (1, NOW(6))"); time.sleep(0.1)
        def sampler():
            s = rconn()
            while not stop.is_set():
                lag = lab.q(s, "SELECT TIMESTAMPDIFF(MICROSECOND, ts, NOW(6))/1e6 FROM lab.hb WHERE id=1")[0][0]
                st = s.cursor(pymysql.cursors.DictCursor); st.execute("SHOW REPLICA STATUS"); row = st.fetchone() or {}
                samples.append(dict(t=rel(time.perf_counter()), lag_s=float(lag), sbs=row.get("Seconds_Behind_Source")))
                time.sleep(0.5)
        threading.Thread(target=heartbeat, daemon=True).start(); threading.Thread(target=sampler, daemon=True).start()
    time.sleep(a.pre)
    d = lab.conn(); sql = OPS[a.op]
    ts = time.perf_counter(); events.append((rel(ts), "ALTER starts: " + sql))
    try:
        lab.q(d, sql); ddl_err = None; ddl_warn = lab.q(d, "SHOW WARNINGS")
    except pymysql.MySQLError as e:
        ddl_err = f"{e.args[0]}: {e.args[1]}"; ddl_warn = None
    te = time.perf_counter(); events.append((rel(te), "ALTER " + ("finished" if not ddl_err else "failed: " + ddl_err)))
    time.sleep(a.post)
    if a.replica:  # wait for the replica to catch up, keep sampling
        t_wait = time.perf_counter()
        while time.perf_counter() - t_wait < a.catchup:
            if samples and samples[-1]["t"] > rel(te) + 2 and samples[-1]["lag_s"] < 1: break
            time.sleep(0.5)
    tend = time.perf_counter(); stop.set(); time.sleep(1)
    after = table_info(c)
    out = dict(mode="run", op=a.op, sql=sql, cfg=cfg, args=vars(a), events=events,
               ddl_s=round(te - ts, 2), ddl_error=ddl_err, ddl_warnings=ddl_warn, table_before=before, table_after=after,
               writes=dict(baseline=stats(log, "w", T0, ts, T0), during=stats(log, "w", ts, te, T0), after=stats(log, "w", te, tend, T0)),
               reads=dict(baseline=stats(log, "r", T0, ts, T0), during=stats(log, "r", ts, te, T0)) if a.readers else None)
    if a.replica:
        out["replica_settings"] = dict(parallel_workers=rsettings[0], preserve_commit_order=rsettings[1])
        out["replica"] = samples
        lagged = [s for s in samples if s["lag_s"] > 1]
        out["replica_summary"] = dict(max_lag_s=max(s["lag_s"] for s in samples),
                                      lag_over_1s_from=lagged[0]["t"] if lagged else None,
                                      lag_over_1s_until=lagged[-1]["t"] if lagged else None)
        lab.q(r, "STOP REPLICA"); lab.q(r, "SHUTDOWN"); rp.wait(120)
    # 1-second timeline of write throughput for charts
    w = [e for k, e, d_, err in log if k == "w" and err is None]
    out["write_timeline"] = [(sec, sum(1 for e in w if sec <= e - T0 < sec + 1)) for sec in range(int(tend - T0))]
    lab.stop(p)
    return out

def versions(a):
    p, c = setup(a)
    steps = []; err = None
    for i in range(200):
        sql = ("ALTER TABLE lab.big ADD COLUMN scratch INT NULL, ALGORITHM=INSTANT" if i % 2 == 0
               else "ALTER TABLE lab.big DROP COLUMN scratch, ALGORITHM=INSTANT")
        t = time.perf_counter()
        try: lab.q(c, sql)
        except pymysql.MySQLError as e:
            err = dict(attempt=i + 1, sql=sql, code=e.args[0], message=e.args[1]); break
        steps.append(dict(n=i + 1, ms=round((time.perf_counter() - t) * 1000, 1), **table_info(c)))
    # at the limit: what does an ALTER without an ALGORITHM clause do?
    sql = ("ALTER TABLE lab.big DROP COLUMN scratch" if steps and steps[-1]["n"] % 2 == 1 else "ALTER TABLE lab.big ADD COLUMN scratch INT NULL")
    before = table_info(c); t = time.perf_counter(); lab.q(c, sql); plain_s = round(time.perf_counter() - t, 2)
    warn = lab.q(c, "SHOW WARNINGS")
    out = dict(mode="versions", rows=a.rows, first_ms=steps[0]["ms"], last_ok=steps[-1], max_ms=max(s["ms"] for s in steps),
               error=err, plain_alter=dict(sql=sql, seconds=plain_s, warnings=warn, before=before, after=table_info(c)))
    lab.stop(p)
    return out

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["run", "versions"])
    ap.add_argument("--op", choices=list(OPS), default="rebuild")
    ap.add_argument("--rows", type=int, default=2_000_000)
    ap.add_argument("--writers", type=int, default=8)
    ap.add_argument("--readers", type=int, default=2)
    ap.add_argument("--writer-sleep", type=float, default=0, help="pause after each write (throttles the load)")
    ap.add_argument("--pre", type=float, default=10)
    ap.add_argument("--post", type=float, default=10)
    ap.add_argument("--log-max", type=int, default=None)
    ap.add_argument("--versions", type=int, default=0)
    ap.add_argument("--replica", action="store_true")
    ap.add_argument("--catchup", type=float, default=300)
    ap.add_argument("--extra", action="append", default=[])
    a = ap.parse_args()
    print(json.dumps(dict(run=run, versions=versions)[a.mode](a), default=str))
