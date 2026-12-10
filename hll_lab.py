#!/usr/bin/env python3
"""
History list length / purge lag lab -- companion to "MySQL Under Pressure, part 4".

Workload (all autocommit, starts at t=0):
  * 2 updater threads: UPDATE lab.hot SET v = v + 1, note = ... WHERE id = <random 1..1000>
  * 1 producer + 1 consumer on lab.queue (a job-queue table):
      producer: INSERT INTO lab.queue (payload) VALUES (...)
      consumer: SELECT id FROM lab.queue ORDER BY id LIMIT 1; DELETE FROM lab.queue WHERE id = ?
  * probe, every 0.5 s, from a fresh autocommit session:
      - time of the consumer's query  (SELECT id FROM lab.queue ORDER BY id LIMIT 1)
      - time of a PK point read on lab.hot
      - time of a secondary-index range read on lab.hot (WHERE k BETWEEN ...)
      - history list length (information_schema.INNODB_METRICS 'trx_rseg_history_len')
      - undo tablespace file sizes on disk
      - live rows in lab.queue, updater/consumer throughput

The blocker (a separate session) starts at --block-at and ends at --block-until:
  rr         BEGIN; SELECT * FROM lab.hot WHERE id = 1;            (REPEATABLE READ, then idle)
  rc         same, but SET SESSION transaction_isolation='READ-COMMITTED'
  begin_only BEGIN;  (no statement after it)
  autocommit SELECT * FROM lab.hot WHERE id = 1;  (autocommit, then idle)
  none       no blocker (control)
At several points the blocker re-runs reads INSIDE its transaction and times them.

Usage: sudo python3 hll_lab.py --blocker rr
"""
import argparse, glob, json, os, random, threading, time
import pymysql
import lab

def undo_sizes():
    out = {}
    for f in sorted(glob.glob(f"{lab.DATADIR}/undo_*")):
        out[os.path.basename(f)] = os.path.getsize(f)
    return out

def run(a):
    lab.init()
    p = lab.start(1, 1)
    c = lab.conn()
    lab.q(c, "CREATE DATABASE lab")
    lab.q(c, """CREATE TABLE lab.hot (id INT PRIMARY KEY, k INT NOT NULL, v BIGINT NOT NULL,
                note CHAR(100) NOT NULL, KEY ix_k (k)) ENGINE=InnoDB""")
    lab.q(c, "SET SESSION cte_max_recursion_depth = 100000")
    lab.q(c, """INSERT INTO lab.hot WITH RECURSIVE s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s WHERE n<1000)
                SELECT n, n, 0, REPEAT('x',100) FROM s""")
    lab.q(c, """CREATE TABLE lab.queue (id BIGINT AUTO_INCREMENT PRIMARY KEY, payload CHAR(200) NOT NULL,
                created DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)) ENGINE=InnoDB""")
    lab.q(c, "SET GLOBAL innodb_monitor_enable = 'trx_rseg_history_len'")
    if a.max_undo:
        lab.q(c, f"SET GLOBAL innodb_max_undo_log_size = {a.max_undo}")
    settings = dict(zip(["innodb_purge_threads", "innodb_max_purge_lag", "innodb_undo_log_truncate",
                         "innodb_max_undo_log_size", "innodb_purge_rseg_truncate_frequency", "transaction_isolation"],
                        lab.q(c, """SELECT @@innodb_purge_threads, @@innodb_max_purge_lag, @@innodb_undo_log_truncate,
                                    @@innodb_max_undo_log_size, @@innodb_purge_rseg_truncate_frequency, @@transaction_isolation""")[0]))

    stop = threading.Event(); T0 = time.time(); rel = lambda: round(time.time() - T0, 2)
    counters = dict(updates=0, consumed=0, produced=0)
    events, samples, blocker_reads = [], [], []

    def updater(seed):
        u = lab.conn(); cur = u.cursor(); rnd = random.Random(seed)
        while not stop.is_set():
            cur.execute("UPDATE lab.hot SET v = v + 1, note = REPEAT(CHAR(65 + %s), 100) WHERE id = %s",
                        (rnd.randrange(26), rnd.randrange(1, 1001)))
            counters["updates"] += 1

    def producer():
        u = lab.conn(); cur = u.cursor()
        while not stop.is_set():
            cur.execute("INSERT INTO lab.queue (payload) VALUES (REPEAT('j', 200))"); counters["produced"] += 1
            time.sleep(1 / a.queue_rps)

    def consumer():
        u = lab.conn(); cur = u.cursor()
        while not stop.is_set():
            cur.execute("SELECT id FROM lab.queue ORDER BY id LIMIT 1"); r = cur.fetchone()
            if r:
                cur.execute("DELETE FROM lab.queue WHERE id = %s", (r[0],)); counters["consumed"] += 1
            else:
                time.sleep(0.002)

    def timed(cur, sql, n=5):
        best = None
        for _ in range(n):
            s = time.perf_counter(); cur.execute(sql); cur.fetchall(); d = time.perf_counter() - s
            best = d if best is None else min(best, d)
        return round(best * 1000, 3)   # ms, best of n (removes scheduler noise on a 2-vCPU VM)

    def probe():
        s = lab.conn(); cur = s.cursor(); last = dict(counters); lt = time.time()
        while not stop.is_set():
            hll = int(lab.q(s, "SELECT COUNT FROM information_schema.INNODB_METRICS WHERE NAME='trx_rseg_history_len'")[0][0])
            q_ms = timed(cur, "SELECT id FROM lab.queue ORDER BY id LIMIT 1")
            pk_ms = timed(cur, "SELECT v FROM lab.hot WHERE id = 500")
            rng_ms = timed(cur, "SELECT COUNT(*) FROM lab.hot WHERE k BETWEEN 100 AND 200")
            live = lab.q(s, "SELECT COUNT(*) FROM lab.queue")[0][0]
            now = time.time(); dt = now - lt
            rates = {k + "_per_s": round((counters[k] - last[k]) / dt) for k in counters}
            last = dict(counters); lt = now
            samples.append(dict(t=rel(), hll=hll, queue_head_ms=q_ms, pk_ms=pk_ms, range_ms=rng_ms,
                                queue_live_rows=live, undo_bytes=sum(undo_sizes().values()), **rates))
            time.sleep(0.5)

    for f, args in [(updater, (1,)), (updater, (2,)), (producer, ()), (consumer, ()), (probe, ())]:
        threading.Thread(target=f, args=args, daemon=True).start()

    time.sleep(a.block_at)
    b = None
    if a.blocker != "none":
        if a.blocker == "pymysql_default":
            b = pymysql.connect(unix_socket=lab.SOCK, user="root")   # library defaults: no autocommit argument
        else:
            b = lab.conn(); lab.q(b, "SET SESSION autocommit = 1")
        bc = b.cursor()
        if a.blocker == "rc":
            lab.q(b, "SET SESSION transaction_isolation = 'READ-COMMITTED'")
        if a.blocker == "autocommit":
            bc.execute("SELECT * FROM lab.hot WHERE id = 1"); bc.fetchall()
            events.append((rel(), "blocker: autocommit SELECT, then idle"))
        elif a.blocker == "snapshot":
            bc.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            events.append((rel(), "blocker: START TRANSACTION WITH CONSISTENT SNAPSHOT, then idle (no statement)"))
        elif a.blocker == "pymysql_default":
            bc.execute("SELECT @@session.autocommit"); ac = bc.fetchone()[0]
            bc.execute("SELECT * FROM lab.hot WHERE id = 1"); bc.fetchall()
            events.append((rel(), f"blocker: PyMySQL defaults (@@session.autocommit={ac}), one SELECT, no BEGIN, no commit()"))
        elif a.blocker == "begin_only":
            bc.execute("BEGIN"); events.append((rel(), "blocker: BEGIN, then idle (no statement)"))
        else:
            bc.execute("BEGIN"); bc.execute("SELECT * FROM lab.hot WHERE id = 1"); bc.fetchall()
            events.append((rel(), f"blocker: BEGIN; SELECT ... ({a.blocker.upper()}), then idle"))

        def blocker_read(label):
            s1 = time.perf_counter(); bc.execute("SELECT v FROM lab.hot WHERE id = 1"); bc.fetchall()
            pk = time.perf_counter() - s1
            s2 = time.perf_counter(); bc.execute("SELECT COUNT(*), SUM(v) FROM lab.hot"); r = bc.fetchall()
            full = time.perf_counter() - s2
            blocker_reads.append(dict(t=rel(), label=label, pk_ms=round(pk * 1000, 3), full_scan_ms=round(full * 1000, 3),
                                      hll=int(lab.q(c, "SELECT COUNT FROM information_schema.INNODB_METRICS WHERE NAME='trx_rseg_history_len'")[0][0])))
        if a.blocker in ("rr", "rc"):
            blocker_read("right after BEGIN")
        span = a.block_until - a.block_at
        for frac in (0.25, 0.5, 0.75):
            time.sleep(span * 0.25)
            if a.blocker in ("rr", "rc"):
                blocker_read(f"{int(frac*100)}% through")
        time.sleep(span * 0.25)
        if a.blocker in ("rr", "rc"):
            blocker_read("just before COMMIT")
        try:
            bc.execute("COMMIT")
        except Exception:
            pass
        events.append((rel(), "blocker: COMMIT"))
    else:
        time.sleep(a.block_until - a.block_at)
        events.append((rel(), "(no blocker)"))

    time.sleep(a.tail)
    stop.set(); time.sleep(1.5)
    final_undo = undo_sizes()
    status = lab.q(c, "SHOW ENGINE INNODB STATUS")[0][2]
    purge_lines = [l for l in status.splitlines() if "History list length" in l or "Purge done" in l]
    lab.stop(p)
    return dict(blocker=a.blocker, settings=settings, args=vars(a), events=events, samples=samples,
                blocker_reads=blocker_reads, final_undo_files=final_undo, innodb_status_purge=purge_lines)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--blocker", default="rr", choices=["rr", "rc", "begin_only", "autocommit", "none", "snapshot", "pymysql_default"])
    ap.add_argument("--block-at", type=float, default=20)
    ap.add_argument("--block-until", type=float, default=140)
    ap.add_argument("--tail", type=float, default=80)
    ap.add_argument("--queue-rps", type=float, default=500)
    ap.add_argument("--max-undo", type=int, default=0, help="if set, SET GLOBAL innodb_max_undo_log_size to this many bytes")
    print(json.dumps(run(ap.parse_args()), default=str))
