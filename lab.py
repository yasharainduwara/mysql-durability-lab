#!/usr/bin/env python3
"""
MySQL durability lab -- companion to "The Durability Contract" (MySQL Under Pressure, part 1).

Runs a dedicated mysqld (not the system service) so it can be SIGKILLed safely.

Experiments
  crash  : single-threaded autocommit INSERT workload, SIGKILL mysqld mid-stream,
           restart, compare (rows the client saw acknowledged) vs (rows InnoDB has)
           vs (rows present in the binary log).
  fsync  : for each setting, run N commits and count redo-log and binlog fsyncs
           from performance_schema, plus mean commit latency.

Usage
  sudo python3 lab.py init
  sudo python3 lab.py crash --trx 0 --binlog 1 --kill-after 5 [--trials 3]
  sudo python3 lab.py fsync --commits 2000
Requires: mysql-server 8.0/8.4 binaries on PATH, pymysql.
"""
import argparse, os, re, signal, subprocess, sys, threading, time
import pymysql

BASE    = "/var/lib/mysql-lab"
DATADIR = f"{BASE}/data"
SOCK    = f"{BASE}/mysqld.sock"
ERRLOG  = f"{BASE}/error.log"
PORT    = 3307

def sh(cmd, **kw):
    return subprocess.run(cmd, shell=True, check=True, text=True, capture_output=True, **kw).stdout

def init():
    sh(f"rm -rf {BASE} && mkdir -p {BASE} && chown mysql:mysql {BASE}")
    sh(f"mysqld --no-defaults --user=mysql --datadir={DATADIR} --initialize-insecure")
    print("initialised", DATADIR)

EXTRA = []

def start(trx, binlog):
    args = [
        "mysqld", "--no-defaults", "--user=mysql", f"--datadir={DATADIR}",
        f"--socket={SOCK}", f"--port={PORT}", f"--log-error={ERRLOG}",
        f"--pid-file={BASE}/mysqld.pid", "--mysqlx=OFF",
        "--server-id=1", "--log-bin=binlog", "--binlog-format=ROW",
        "--gtid-mode=ON", "--enforce-gtid-consistency=ON",
        f"--innodb-flush-log-at-trx-commit={trx}", f"--sync-binlog={binlog}",
        "--innodb-buffer-pool-size=256M",
    ] + EXTRA
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):
        try:
            c = conn(); c.close(); return p
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("mysqld did not start; see " + ERRLOG)

def conn(db=None):
    return pymysql.connect(unix_socket=SOCK, user="root", database=db, autocommit=True)

def stop(p):
    if p.poll() is None:
        c = conn(); c.cursor().execute("SHUTDOWN"); c.close(); p.wait(60)

def q(c, sql):
    cur = c.cursor(); cur.execute(sql); return cur.fetchall()

def binlog_insert_ids(files):
    """Decode ROW events with mysqlbinlog -v; return {id: gtid} for rows inserted into lab.t."""
    ids = {}
    for f in files:
        out = sh(f"mysqlbinlog --no-defaults -v --base64-output=DECODE-ROWS {DATADIR}/{f}")
        gtid = None
        for line_m in re.finditer(r"GTID_NEXT= '([^']+)'|### INSERT INTO `lab`.`t`\n### SET\n###   @1=(\d+)", out):
            if line_m.group(1): gtid = line_m.group(1)
            else: ids[int(line_m.group(2))] = gtid
    return ids

def crash_once(trx, binlog, kill_after):
    p = start(trx, binlog)
    c = conn()
    q(c, "CREATE DATABASE IF NOT EXISTS lab")
    q(c, "DROP TABLE IF EXISTS lab.t")
    q(c, "CREATE TABLE lab.t (id BIGINT PRIMARY KEY, pad CHAR(100) NOT NULL) ENGINE=InnoDB")
    q(c, "FLUSH BINARY LOGS")                      # workload starts in a fresh binlog file
    try:
        first_file = q(c, "SHOW BINARY LOG STATUS")[0][0]   # 8.2+ / 8.4
    except pymysql.err.ProgrammingError:
        first_file = q(c, "SHOW MASTER STATUS")[0][0]       # 8.0

    acked = 0                                      # highest id whose COMMIT returned OK to the client
    t_kill = time.time() + kill_after
    killer = threading.Timer(kill_after, lambda: os.kill(p.pid, signal.SIGKILL))
    killer.start()
    cur = c.cursor()
    try:
        i = 0
        while True:
            i += 1
            cur.execute("INSERT INTO lab.t VALUES (%s, REPEAT('x',100))", (i,))  # autocommit: returns after COMMIT
            acked = i
    except Exception:
        pass
    p.wait()

    p = start(trx, binlog)                         # crash recovery happens here
    c = conn()
    count, maxid = q(c, "SELECT COUNT(*), COALESCE(MAX(id),0) FROM lab.t")[0]
    files = [r[0] for r in q(c, "SHOW BINARY LOGS")]
    files = files[files.index(first_file):]
    bl_map = binlog_insert_ids(files)
    bl_ids = set(bl_map)
    missing = sorted(bl_ids - set(range(1, maxid + 1)))
    # does the server's own GTID state claim the missing transactions were applied?
    gtid_claims = {i: (bl_map[i], bool(q(c, f"SELECT GTID_SUBSET('{bl_map[i]}', @@GLOBAL.gtid_executed)")[0][0]))
                   for i in missing}
    recovery = [l.strip() for l in open(ERRLOG) if "recover" in l.lower() or "Crash" in l][-4:]
    stop(p)
    return dict(trx=trx, binlog=binlog, acked=acked, innodb_rows=count, innodb_max=maxid,
                binlog_rows=len(bl_ids), binlog_max=max(bl_ids) if bl_ids else 0,
                lost_acked=acked - count,
                in_binlog_not_innodb=len(bl_ids - set(range(1, maxid + 1))),
                in_innodb_not_binlog=len(set(range(1, maxid + 1)) - bl_ids),
                missing_but_gtid_executed=gtid_claims, recovery_log=recovery)

def fsync_probe(n):
    p = start(1, 1)
    c = conn()
    q(c, "CREATE DATABASE IF NOT EXISTS lab")
    q(c, "DROP TABLE IF EXISTS lab.f")
    q(c, "CREATE TABLE lab.f (id BIGINT PRIMARY KEY AUTO_INCREMENT, pad CHAR(100)) ENGINE=InnoDB")
    rows = []
    for trx in (1, 2, 0):
        for binlog in (1, 0):
            q(c, f"SET GLOBAL innodb_flush_log_at_trx_commit={trx}")
            q(c, f"SET GLOBAL sync_binlog={binlog}")
            time.sleep(2)  # let the 1 s background flusher settle
            def snap():
                r = dict(q(c, """SELECT EVENT_NAME, COUNT_MISC FROM performance_schema.file_summary_by_event_name
                                 WHERE EVENT_NAME IN ('wait/io/file/innodb/innodb_log_file','wait/io/file/sql/binlog')"""))
                r["os_log_fsyncs"] = int(q(c, "SHOW GLOBAL STATUS LIKE 'Innodb_os_log_fsyncs'")[0][1])
                return r
            a = snap(); t0 = time.perf_counter()
            cur = c.cursor()
            for _ in range(n):
                cur.execute("INSERT INTO lab.f (pad) VALUES (REPEAT('x',100))")
            dt = time.perf_counter() - t0; b = snap()
            rows.append(dict(trx=trx, binlog=binlog, commits=n,
                             redo_fsyncs=b["os_log_fsyncs"] - a["os_log_fsyncs"],
                             binlog_sync_ops=int(b["wait/io/file/sql/binlog"] - a["wait/io/file/sql/binlog"]),
                             secs=round(dt, 2), commits_per_sec=round(n / dt),
                             us_per_commit=round(dt / n * 1e6)))
    stop(p)
    return rows

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["init", "crash", "fsync"])
    ap.add_argument("--trx", type=int, default=1)
    ap.add_argument("--binlog", type=int, default=1)
    ap.add_argument("--kill-after", type=float, default=5)
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--commits", type=int, default=2000)
    ap.add_argument("--extra", action="append", default=[], help="extra mysqld option, repeatable")
    a = ap.parse_args()
    EXTRA.extend(a.extra)
    print("server:", sh("mysqld --version").strip())
    if a.cmd == "init":
        init()
    elif a.cmd == "crash":
        for t in range(a.trials):
            print(crash_once(a.trx, a.binlog, a.kill_after), flush=True)
    else:
        for r in fsync_probe(a.commits):
            print(r, flush=True)
