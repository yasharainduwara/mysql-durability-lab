#!/usr/bin/env python3
"""
Metadata lock pile-up lab -- companion to "MySQL Under Pressure, part 2".

Timeline of every scenario (seconds from start):
  0   readers start (persistent connections) and, optionally, an "arrival" load that
      opens a NEW connection per request (like a PHP / serverless app)
  2   BLOCKER: BEGIN; SELECT ... FROM lab.orders WHERE id=1;   then sits idle, no COMMIT
  4   DDL session runs the ALTER under test
  4+H blocker ends (COMMIT, or KILL from an admin session)
  end sampler + readers stop; per-0.5 s timeline printed

Usage:
  sudo python3 mdl_lab.py --scenario instant
  scenarios: control | instant | inplace_index | copy | rc_blocker | autocommit_blocker
             | timeout | kill | arrivals
"""
import argparse, json, threading, time
import pymysql
import lab

ROWS = 200_000
APP = dict(user="app", password="app")

def admin():
    return lab.conn()

def appconn():
    return pymysql.connect(unix_socket=lab.SOCK, autocommit=True, **APP)

def setup():
    c = admin()
    lab.q(c, "CREATE DATABASE IF NOT EXISTS lab")
    lab.q(c, "DROP TABLE IF EXISTS lab.orders")
    lab.q(c, "CREATE TABLE lab.orders (id INT PRIMARY KEY, v INT NOT NULL, pad CHAR(200) NOT NULL) ENGINE=InnoDB")
    lab.q(c, "SET SESSION cte_max_recursion_depth = 1000000")
    lab.q(c, f"""INSERT INTO lab.orders WITH RECURSIVE s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s WHERE n<{ROWS})
                 SELECT n, n % 1000, REPEAT('x',200) FROM s""")
    lab.q(c, "CREATE USER IF NOT EXISTS 'app'@'localhost' IDENTIFIED BY 'app'")
    lab.q(c, "GRANT SELECT, INSERT, UPDATE ON lab.* TO 'app'@'localhost'")
    c.close()

DDL = {
    "control":            "ALTER TABLE lab.orders ADD COLUMN c1 INT, ALGORITHM=INSTANT",
    "instant":            "ALTER TABLE lab.orders ADD COLUMN c1 INT, ALGORITHM=INSTANT",
    "inplace_index":      "ALTER TABLE lab.orders ADD INDEX ix_v (v), ALGORITHM=INPLACE, LOCK=NONE",
    "copy":               "ALTER TABLE lab.orders ADD COLUMN c1 INT, ALGORITHM=COPY",
    "rc_blocker":         "ALTER TABLE lab.orders ADD COLUMN c1 INT, ALGORITHM=INSTANT",
    "autocommit_blocker": "ALTER TABLE lab.orders ADD COLUMN c1 INT, ALGORITHM=INSTANT",
    "timeout":            "ALTER TABLE lab.orders ADD COLUMN c1 INT, ALGORITHM=INSTANT",
    "kill":               "ALTER TABLE lab.orders ADD COLUMN c1 INT, ALGORITHM=INSTANT",
    "kill_ddl":           "ALTER TABLE lab.orders ADD COLUMN c1 INT, ALGORITHM=INSTANT",
    "arrivals":           "ALTER TABLE lab.orders ADD COLUMN c1 INT, ALGORITHM=INSTANT",
}

def run(scenario, readers, hold, duration, arrival_ms):
    stop = threading.Event()
    T0 = time.time()
    rel = lambda: round(time.time() - T0, 3)
    lat = []            # (start, end) of every completed reader query
    lat_lock = threading.Lock()
    errors = []         # (t, errno, msg) from arrival connections
    events = []         # (t, label)
    samples = []        # sampler rows

    def reader(i):
        c = appconn(); cur = c.cursor(); k = i
        while not stop.is_set():
            k = (k * 7919 + 1) % ROWS + 1
            s = time.time()
            try:
                cur.execute("SELECT v FROM lab.orders WHERE id=%s", (k,)); cur.fetchall()
            except Exception as e:
                errors.append((rel(), getattr(e, "args", [None])[0], str(e)[:80])); break
            with lat_lock: lat.append((s - T0, time.time() - T0))
            time.sleep(0.005)
        c.close()

    def one_request():
        s = time.time()
        try:
            c = appconn(); cur = c.cursor()
            cur.execute("SELECT v FROM lab.orders WHERE id=%s", (int(s * 1000) % ROWS + 1,)); cur.fetchall(); c.close()
            with lat_lock: lat.append((s - T0, time.time() - T0))
        except Exception as e:
            errors.append((round(s - T0, 3), e.args[0] if e.args else None, str(e)[:80]))

    def arrivals():
        while not stop.is_set():
            threading.Thread(target=one_request, daemon=True).start()
            time.sleep(arrival_ms / 1000)

    def sampler():
        c = admin()
        while not stop.is_set():
            st = dict(lab.q(c, """SELECT IFNULL(STATE,''), COUNT(*) FROM information_schema.PROCESSLIST
                                  WHERE USER IN ('app','root') GROUP BY STATE"""))
            tc = int(lab.q(c, "SHOW GLOBAL STATUS LIKE 'Threads_connected'")[0][1])
            samples.append(dict(t=rel(), waiting_mdl=int(st.get("Waiting for table metadata lock", 0)),
                                threads_connected=tc))
            time.sleep(0.25)
        c.close()

    snap = {}
    def snapshot(c, blocker_id):
        """Everything an on-call engineer would look at, captured mid-freeze."""
        snap["processlist_blocker"] = lab.q(c, f"""SELECT ID, USER, COMMAND, TIME, IFNULL(STATE,''), INFO
                                                   FROM information_schema.PROCESSLIST WHERE ID={blocker_id}""")
        snap["processlist_ddl"] = lab.q(c, """SELECT ID, COMMAND, TIME, STATE, LEFT(INFO,70) FROM information_schema.PROCESSLIST
                                             WHERE INFO LIKE 'ALTER TABLE%'""")
        snap["innodb_trx"] = lab.q(c, """SELECT trx_mysql_thread_id, trx_state, TIMESTAMPDIFF(SECOND,trx_started,NOW()), trx_query
                                         FROM information_schema.INNODB_TRX""")
        snap["metadata_locks"] = lab.q(c, """SELECT t.PROCESSLIST_ID, m.LOCK_TYPE, m.LOCK_DURATION, m.LOCK_STATUS, COUNT(*)
                                             FROM performance_schema.metadata_locks m
                                             JOIN performance_schema.threads t ON t.THREAD_ID = m.OWNER_THREAD_ID
                                             WHERE m.OBJECT_SCHEMA='lab' AND m.OBJECT_NAME='orders'
                                             GROUP BY t.PROCESSLIST_ID, m.LOCK_TYPE, m.LOCK_DURATION, m.LOCK_STATUS
                                             ORDER BY m.LOCK_STATUS, t.PROCESSLIST_ID""")
        snap["sys_lock_waits_summary"] = lab.q(c, """SELECT blocking_pid, blocking_lock_type, waiting_lock_type, COUNT(*), MIN(sql_kill_blocking_connection)
                                                     FROM sys.schema_table_lock_waits GROUP BY blocking_pid, blocking_lock_type, waiting_lock_type""")
        snap["blocker_last_statement"] = lab.q(c, f"""SELECT h.SQL_TEXT FROM performance_schema.events_statements_history h
                                                     JOIN performance_schema.threads t ON t.THREAD_ID=h.THREAD_ID
                                                     WHERE t.PROCESSLIST_ID={blocker_id} ORDER BY h.EVENT_ID""")

    p = lab.start(1, 1)
    setup()
    try:
        threads = [threading.Thread(target=reader, args=(i,), daemon=True) for i in range(readers)]
        threads.append(threading.Thread(target=sampler, daemon=True))
        if scenario == "arrivals":
            threads.append(threading.Thread(target=arrivals, daemon=True))
        for t in threads: t.start()

        time.sleep(2)
        blocker = appconn(); bcur = blocker.cursor()
        blocker_id = lab.q(blocker, "SELECT CONNECTION_ID()")[0][0]
        if scenario != "control":
            if scenario == "rc_blocker":
                lab.q(blocker, "SET SESSION transaction_isolation='READ-COMMITTED'")
            if scenario == "autocommit_blocker":
                bcur.execute("SELECT * FROM lab.orders WHERE id=1"); bcur.fetchall()   # autocommit: lock released at statement end
                events.append((rel(), "blocker ran autocommit SELECT and went idle"))
            else:
                bcur.execute("BEGIN"); bcur.execute("SELECT * FROM lab.orders WHERE id=1"); bcur.fetchall()
                events.append((rel(), "blocker: BEGIN; SELECT ... ; then idle"))

        time.sleep(2)
        ddl_result = {}
        def ddl():
            c = admin()
            if scenario == "timeout":
                lab.q(c, "SET SESSION lock_wait_timeout = 3")
            s = time.time(); events.append((rel(), "ALTER started: " + DDL[scenario]))
            try:
                lab.q(c, DDL[scenario]); ddl_result["status"] = "ok"
            except Exception as e:
                ddl_result["status"] = f"error {e.args[0]}: {e.args[1]}"
            ddl_result["secs"] = round(time.time() - s, 3)
            events.append((rel(), f"ALTER finished ({ddl_result['status']}) after {ddl_result['secs']} s"))
            c.close()
        dt = threading.Thread(target=ddl, daemon=True); dt.start()

        if scenario != "control":
            time.sleep(min(2.5, hold - 0.5))
            snapshot(admin(), blocker_id)
            time.sleep(hold - min(2.5, hold - 0.5))
            if scenario == "kill_ddl":
                c = admin(); ddl_pid = lab.q(c, "SELECT ID FROM information_schema.PROCESSLIST WHERE INFO LIKE 'ALTER TABLE%'")[0][0]
                events.append((rel(), f"admin ran: KILL {ddl_pid} (the ALTER)")); lab.q(c, f"KILL {ddl_pid}")
                time.sleep(3)
                try:
                    blocker.commit()
                except Exception:
                    pass
                events.append((rel(), "blocker COMMIT (3 s after the KILL)"))
            elif scenario == "kill":
                c = admin(); kill_sql = lab.q(c, f"""SELECT sql_kill_blocking_connection FROM sys.schema_table_lock_waits
                                                    WHERE blocking_pid={blocker_id} LIMIT 1""")
                kill_sql = kill_sql[0][0] if kill_sql else f"KILL {blocker_id}"
                events.append((rel(), f"admin ran: {kill_sql}"))
                lab.q(c, kill_sql)
            else:
                try:
                    blocker.commit(); bcur.execute("COMMIT")
                except Exception:
                    pass
                events.append((rel(), "blocker COMMIT"))
        dt.join(60)
        time.sleep(max(0, duration - (time.time() - T0)))
        stop.set()
        time.sleep(1)
    finally:
        lab.stop(p)

    # ---- timeline (0.5 s buckets)
    buckets = []
    for b in range(int(duration * 2)):
        lo, hi = b / 2, b / 2 + 0.5
        done = [(s, e) for s, e in lat if lo <= e < hi]
        worst = max([e - s for s, e in done], default=0)
        smp = [x for x in samples if lo <= x["t"] < hi]
        buckets.append(dict(t=lo, completed=len(done), worst_latency_s=round(worst, 3),
                            waiting_mdl=max([x["waiting_mdl"] for x in smp], default=None),
                            threads_connected=max([x["threads_connected"] for x in smp], default=None),
                            conn_errors=sum(1 for x in errors if lo <= x[0] < hi)))
    return dict(scenario=scenario, ddl=DDL[scenario], readers=readers, hold=hold,
                events=events, ddl_result=ddl_result, snapshot=snap, buckets=buckets,
                error_kinds=sorted({(e[1], e[2]) for e in errors})[:5], total_errors=len(errors),
                max_latency_s=round(max([e - s for s, e in lat], default=0), 3))

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default="instant", choices=list(DDL))
    ap.add_argument("--readers", type=int, default=16)
    ap.add_argument("--hold", type=float, default=10, help="seconds the blocker stays open after the ALTER starts")
    ap.add_argument("--duration", type=float, default=20)
    ap.add_argument("--arrival-ms", type=float, default=20)
    a = ap.parse_args()
    print(json.dumps(run(a.scenario, a.readers, a.hold, a.duration, a.arrival_ms), default=str))
