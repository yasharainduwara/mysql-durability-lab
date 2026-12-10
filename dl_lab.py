#!/usr/bin/env python3
"""
Deadlock / gap-lock lab -- companion to "MySQL Under Pressure, part 5".

Table used by the scripted scenarios:
  lab.t (id INT PRIMARY KEY, k INT NOT NULL, v INT NOT NULL, KEY ix_k (k))
  rows: id = k = 10, 20, 30, ..., 100

Scenarios (each prints JSON):
  check_insert --iso RR|RC --same-key 0|1
        A: BEGIN; SELECT * FROM t WHERE id=25 FOR UPDATE;   B: same for id=27 (or 25 with --same-key 1)
        A: INSERT id=25 ...   B: INSERT id=27 (or 25)
  range_map    --iso RR|RC --where "k BETWEEN 30 AND 50" | "v = 999"
        A: BEGIN; UPDATE t SET v=v+1 WHERE <where>;  B tries single-row INSERTs, lock_wait_timeout=1, maps blocked keys
  dup3
        the manual's three-session duplicate-key example (INSERT, INSERT, INSERT, ROLLBACK)
  bench        --pattern check_insert|iodku --iso RR|RC --threads N --secs S --keyspace K
        concurrent upserts; counts commits, deadlocks (1213), lock wait timeouts (1205), duplicate keys (1062)
"""
import argparse, json, random, threading, time
import pymysql
import lab

def conn(iso="RR", lwt=5):
    c = lab.conn()
    lab.q(c, f"SET SESSION transaction_isolation = '{'REPEATABLE-READ' if iso == 'RR' else 'READ-COMMITTED'}'")
    lab.q(c, f"SET SESSION innodb_lock_wait_timeout = {lwt}")
    return c

def pid(c):
    return lab.q(c, "SELECT CONNECTION_ID()")[0][0]

def setup(c):
    lab.q(c, "CREATE DATABASE IF NOT EXISTS lab")
    lab.q(c, "DROP TABLE IF EXISTS lab.t")
    lab.q(c, "CREATE TABLE lab.t (id INT PRIMARY KEY, k INT NOT NULL, v INT NOT NULL, KEY ix_k (k)) ENGINE=InnoDB")
    lab.q(c, "INSERT INTO lab.t VALUES " + ",".join(f"({i},{i},0)" for i in range(10, 101, 10)))

def locks(c, names):
    rows = lab.q(c, """SELECT t.PROCESSLIST_ID, l.INDEX_NAME, l.LOCK_TYPE, l.LOCK_MODE, l.LOCK_STATUS, l.LOCK_DATA, l.ENGINE_TRANSACTION_ID
                       FROM performance_schema.data_locks l
                       JOIN performance_schema.threads t ON t.THREAD_ID = l.THREAD_ID
                       WHERE l.OBJECT_SCHEMA = 'lab' ORDER BY t.PROCESSLIST_ID, l.INDEX_NAME, l.LOCK_DATA""")
    trx = dict(lab.q(c, "SELECT trx_id, trx_mysql_thread_id FROM information_schema.INNODB_TRX"))
    return [dict(session=names.get(r[0], r[0]), index=r[1], type=r[2], mode=r[3], status=r[4], data=r[5],
                 trx_id=r[6], trx_owner=names.get(trx.get(str(r[6]), trx.get(r[6])), trx.get(str(r[6]), trx.get(r[6])))) for r in rows]

def try_exec(c, sql, args=None):
    s = time.perf_counter()
    try:
        cur = c.cursor(); cur.execute(sql, args);
        try: cur.fetchall()
        except Exception: pass
        return dict(sql=sql if args is None else sql % args, ok=True, secs=round(time.perf_counter() - s, 3))
    except pymysql.err.MySQLError as e:
        return dict(sql=sql if args is None else sql % args, ok=False, errno=e.args[0], err=e.args[1], secs=round(time.perf_counter() - s, 3))

def latest_deadlock(c):
    st = lab.q(c, "SHOW ENGINE INNODB STATUS")[0][2]
    if "LATEST DETECTED DEADLOCK" not in st:
        return None
    sec = st.split("LATEST DETECTED DEADLOCK\n------------------------\n", 1)[1].split("\n------------\nTRANSACTIONS", 1)[0]
    return sec

# ------------------------------------------------------------------ scenarios
def check_insert(a):
    admin = lab.conn(); setup(admin)
    A, B = conn(a.iso), conn(a.iso); names = {pid(A): "A", pid(B): "B"}
    kb = 25 if a.same_key else 27
    steps = []
    steps.append(("A", try_exec(A, "BEGIN"))); steps.append(("B", try_exec(B, "BEGIN")))
    steps.append(("A", try_exec(A, "SELECT * FROM lab.t WHERE id = 25 FOR UPDATE")))
    steps.append(("B", try_exec(B, f"SELECT * FROM lab.t WHERE id = {kb} FOR UPDATE")))
    locks_after_select = locks(admin, names)
    res = {}
    ta = threading.Thread(target=lambda: res.__setitem__("A", try_exec(A, "INSERT INTO lab.t VALUES (25, 25, 0)")))
    ta.start(); time.sleep(0.5)
    locks_while_a_waits = locks(admin, names)
    tb = threading.Thread(target=lambda: res.__setitem__("B", try_exec(B, f"INSERT INTO lab.t VALUES ({kb}, {kb}, 0)")))
    tb.start(); time.sleep(1.0)
    locks_after_b_insert = locks(admin, names)
    order = []
    # whoever has finished its INSERT successfully commits first; that releases anyone waiting on it
    for _ in range(2):
        for name, cx, th in (("A", A, ta), ("B", B, tb)):
            if name in order: continue
            r = res.get(name)
            if r is not None:
                order.append(name); steps.append((name, r))
                steps.append((name, try_exec(cx, "COMMIT" if r.get("ok") else "ROLLBACK")))
        time.sleep(1.0)
    ta.join(10); tb.join(10)
    for name, cx in (("A", A), ("B", B)):
        if name not in order:
            order.append(name); steps.append((name, res.get(name))); steps.append((name, try_exec(cx, "COMMIT")))
    final = lab.q(admin, "SELECT id FROM lab.t WHERE id IN (25, 27) ORDER BY id")
    return dict(scenario="check_insert", iso=a.iso, same_key=a.same_key, steps=steps,
                locks_after_select=locks_after_select, locks_while_a_waits=locks_while_a_waits, locks_after_b_insert=locks_after_b_insert,
                final_rows=[r[0] for r in final], latest_deadlock=latest_deadlock(admin))

def range_map(a):
    admin = lab.conn(); setup(admin)
    A = conn(a.iso); names = {pid(A): "A"}
    lab.q(A, "BEGIN")
    upd = try_exec(A, f"UPDATE lab.t SET v = v + 1 WHERE {a.where}")
    held = locks(admin, names)
    B = conn(a.iso, lwt=1)
    probes = []
    # (id, k) pairs for B to insert; ids are unique and never collide with existing ids
    cand = [(1005, 5), (1015, 15), (19, 20), (1020, 20), (1025, 25), (1029, 29), (1031, 31), (1045, 45), (49, 50),
            (1050, 50), (1055, 55), (59, 60), (1060, 60), (1065, 65), (1075, 75), (1105, 105)]
    for i, k in cand:
        r = try_exec(B, "INSERT INTO lab.t VALUES (%s, %s, 0)", (i, k))
        probes.append(dict(id=i, k=k, blocked=(not r["ok"] and r.get("errno") == 1205), result=r))
        if r["ok"]:
            lab.q(B, "ROLLBACK") if False else None
    lab.q(B, "ROLLBACK")
    row_probes = []
    for rid in (20, 60, 70):
        r = try_exec(B, "UPDATE lab.t SET v = v WHERE id = %s", (rid,))
        row_probes.append(dict(id=rid, blocked=(not r["ok"] and r.get("errno") == 1205), result=r))
        lab.q(B, "ROLLBACK")
    lab.q(A, "ROLLBACK")
    return dict(scenario="range_map", row_update_probes=row_probes, iso=a.iso, where=a.where, update=upd, locks_held=held,
                lock_count=len(held), probes=probes)

def dup3(a):
    admin = lab.conn(); lab.q(admin, "CREATE DATABASE IF NOT EXISTS lab")
    lab.q(admin, "DROP TABLE IF EXISTS lab.t1"); lab.q(admin, "CREATE TABLE lab.t1 (i INT, PRIMARY KEY (i)) ENGINE=InnoDB")
    S1, S2, S3 = conn(a.iso), conn(a.iso), conn(a.iso)
    names = {pid(S1): "S1", pid(S2): "S2", pid(S3): "S3"}
    for s in (S1, S2, S3): lab.q(s, "BEGIN")
    r1 = try_exec(S1, "INSERT INTO lab.t1 VALUES (1)")
    res = {}
    t2 = threading.Thread(target=lambda: res.__setitem__("S2", try_exec(S2, "INSERT INTO lab.t1 VALUES (1)")))
    t3 = threading.Thread(target=lambda: res.__setitem__("S3", try_exec(S3, "INSERT INTO lab.t1 VALUES (1)")))
    t2.start(); time.sleep(0.3); t3.start(); time.sleep(0.5)
    waiting = locks(admin, names)
    rb = try_exec(S1, "ROLLBACK")
    t2.join(10); t3.join(10)
    c2 = try_exec(S2, "COMMIT"); c3 = try_exec(S3, "COMMIT")
    return dict(scenario="dup3", iso=a.iso, s1_insert=r1, locks_while_waiting=waiting, s1_rollback=rb,
                s2_insert=res.get("S2"), s3_insert=res.get("S3"), s2_commit=c2, s3_commit=c3,
                final=lab.q(admin, "SELECT i FROM lab.t1"), latest_deadlock=latest_deadlock(admin))

def bench(a):
    admin = lab.conn(); lab.q(admin, "CREATE DATABASE IF NOT EXISTS lab")
    lab.q(admin, "DROP TABLE IF EXISTS lab.counters")
    lab.q(admin, "CREATE TABLE lab.counters (id INT PRIMARY KEY, n INT NOT NULL) ENGINE=InnoDB")
    m0 = int(lab.q(admin, "SELECT COUNT FROM information_schema.INNODB_METRICS WHERE NAME='lock_deadlocks'")[0][0])
    stop = threading.Event(); stats = dict(commits=0, deadlock=0, lock_wait_timeout=0, duplicate=0, other=0, inserts=0)
    lk = threading.Lock()
    def worker(seed):
        c = conn(a.iso, lwt=5); cur = c.cursor(); rnd = random.Random(seed)
        while not stop.is_set():
            key = rnd.randrange(1, a.keyspace + 1)
            try:
                if a.pattern == "check_insert":
                    cur.execute("BEGIN")
                    cur.execute("SELECT n FROM lab.counters WHERE id = %s FOR UPDATE", (key,))
                    if cur.fetchone() is None:
                        cur.execute("INSERT INTO lab.counters VALUES (%s, 1)", (key,)); ins = 1
                    else:
                        cur.execute("UPDATE lab.counters SET n = n + 1 WHERE id = %s", (key,)); ins = 0
                    cur.execute("COMMIT")
                else:
                    cur.execute("INSERT INTO lab.counters VALUES (%s, 1) ON DUPLICATE KEY UPDATE n = n + 1", (key,))
                    ins = 1 if cur.rowcount == 1 else 0
                with lk: stats["commits"] += 1; stats["inserts"] += ins
            except pymysql.err.MySQLError as e:
                code = e.args[0]
                with lk:
                    if code == 1213: stats["deadlock"] += 1
                    elif code == 1205: stats["lock_wait_timeout"] += 1
                    elif code == 1062: stats["duplicate"] += 1
                    else: stats["other"] += 1; stats.setdefault("other_errors", []).append(str(e)[:80])
                try: cur.execute("ROLLBACK")
                except Exception: pass
    ths = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(a.threads)]
    for t in ths: t.start()
    time.sleep(a.secs); stop.set()
    for t in ths: t.join(10)
    m1 = int(lab.q(admin, "SELECT COUNT FROM information_schema.INNODB_METRICS WHERE NAME='lock_deadlocks'")[0][0])
    rows = lab.q(admin, "SELECT COUNT(*) FROM lab.counters")[0][0]
    attempts = stats["commits"] + stats["deadlock"] + stats["lock_wait_timeout"] + stats["duplicate"] + stats["other"]
    return dict(scenario="bench", pattern=a.pattern, iso=a.iso, threads=a.threads, secs=a.secs, keyspace=a.keyspace,
                stats=stats, attempts=attempts, rows_at_end=rows, lock_deadlocks_metric_delta=m1 - m0,
                deadlocks_per_10k=round(stats["deadlock"] / max(attempts, 1) * 10000, 1),
                commits_per_s=round(stats["commits"] / a.secs))

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=["check_insert", "range_map", "dup3", "bench"])
    ap.add_argument("--iso", default="RR", choices=["RR", "RC"])
    ap.add_argument("--same-key", type=int, default=0)
    ap.add_argument("--where", default="k BETWEEN 30 AND 50")
    ap.add_argument("--pattern", default="check_insert", choices=["check_insert", "iodku"])
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--secs", type=float, default=20)
    ap.add_argument("--keyspace", type=int, default=2000)
    ap.add_argument("--fresh", type=int, default=1, help="re-initialise the lab datadir first")
    a = ap.parse_args()
    if a.fresh: lab.init()
    p = lab.start(1, 1)
    try:
        out = dict(check_insert=check_insert, range_map=range_map, dup3=dup3, bench=bench)[a.scenario](a)
        out["server"] = lab.q(lab.conn(), "SELECT VERSION(), @@innodb_deadlock_detect, @@innodb_print_all_deadlocks, @@innodb_lock_wait_timeout")[0]
        print(json.dumps(out, default=str))
    finally:
        lab.stop(p)
