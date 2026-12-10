#!/usr/bin/env python3
"""
Part 5 checks:
  1. While a READ COMMITTED duplicate-key insert waits, compare three ways of finding the blocker:
       a. data_locks joined to threads on THREAD_ID (the usual join)
       b. data_locks joined to INNODB_TRX on ENGINE_TRANSACTION_ID (the post's query)
       c. sys.innodb_lock_waits
  2. Default status of the lock_deadlocks metric; innodb_print_all_deadlocks writes to the error log?
Usage: sudo python3 dl_checks.py
"""
import threading, time
import lab
from dl_lab import conn, pid, setup, try_exec

BY_TRX = """
SELECT l.ENGINE_TRANSACTION_ID          AS trx_id,
       trx.trx_mysql_thread_id          AS owner_pid,
       l.OBJECT_NAME, l.INDEX_NAME, l.LOCK_MODE, l.LOCK_STATUS, l.LOCK_DATA,
       t.PROCESSLIST_ID                 AS recorded_on_thread_of_pid
FROM performance_schema.data_locks l
LEFT JOIN information_schema.INNODB_TRX trx ON trx.trx_id = l.ENGINE_TRANSACTION_ID
LEFT JOIN performance_schema.threads t      ON t.THREAD_ID = l.THREAD_ID
WHERE l.LOCK_TYPE = 'RECORD'
ORDER BY l.ENGINE_TRANSACTION_ID
"""

def main():
    lab.init(); p = lab.start(1, 1)
    try:
        admin = lab.conn(); setup(admin)
        print("lock_deadlocks metric:", lab.q(admin, "SELECT NAME, STATUS FROM information_schema.INNODB_METRICS WHERE NAME='lock_deadlocks'"))
        print("innodb_print_all_deadlocks default:", lab.q(admin, "SELECT @@innodb_print_all_deadlocks")[0][0])

        # 1. RC duplicate-key wait
        A, B = conn("RC"), conn("RC"); pa, pb = pid(A), pid(B)
        print(f"\nsession A = pid {pa}, session B = pid {pb}")
        lab.q(A, "BEGIN"); lab.q(B, "BEGIN")
        lab.q(A, "INSERT INTO lab.t VALUES (25, 25, 0)")
        res = {}
        th = threading.Thread(target=lambda: res.__setitem__("B", try_exec(B, "INSERT INTO lab.t VALUES (25, 25, 0)")))
        th.start(); time.sleep(0.5)
        print("\n(a) data_locks joined on THREAD_ID:")
        for r in lab.q(admin, """SELECT t.PROCESSLIST_ID, l.LOCK_MODE, l.LOCK_STATUS, l.LOCK_DATA FROM performance_schema.data_locks l
                                 JOIN performance_schema.threads t ON t.THREAD_ID = l.THREAD_ID WHERE l.LOCK_TYPE='RECORD'"""):
            print("   pid", r[0], r[1:], )
        print("\n(b) data_locks joined on ENGINE_TRANSACTION_ID:")
        cur = admin.cursor(); cur.execute(BY_TRX); cols = [d[0] for d in cur.description]
        for r in cur.fetchall(): print("  ", dict(zip(cols, r)))
        print("\n(c) sys.innodb_lock_waits:")
        cur.execute("""SELECT waiting_pid, waiting_query, waiting_lock_mode, blocking_pid, blocking_query, blocking_lock_mode,
                              sql_kill_blocking_connection FROM sys.innodb_lock_waits""")
        cols = [d[0] for d in cur.description]
        for r in cur.fetchall(): print("  ", dict(zip(cols, r)))
        lab.q(A, "COMMIT"); th.join(10); print("\nB's insert after A commits:", res.get("B")); lab.q(B, "ROLLBACK")

        # 2. innodb_print_all_deadlocks
        lab.q(admin, "SET GLOBAL innodb_print_all_deadlocks = ON")
        size0 = len(open(lab.ERRLOG).read())
        A, B = conn("RR"), conn("RR")
        for c in (A, B): lab.q(c, "BEGIN")
        lab.q(A, "SELECT * FROM lab.t WHERE id = 33 FOR UPDATE"); lab.q(B, "SELECT * FROM lab.t WHERE id = 37 FOR UPDATE")
        res = {}
        ta = threading.Thread(target=lambda: res.__setitem__("A", try_exec(A, "INSERT INTO lab.t VALUES (33, 33, 0)"))); ta.start(); time.sleep(0.3)
        res["B"] = try_exec(B, "INSERT INTO lab.t VALUES (37, 37, 0)"); ta.join(10)
        print("\nlogging test results:", res)
        lab.q(A, "COMMIT"); lab.q(B, "ROLLBACK")
        time.sleep(0.5)
        new = open(lab.ERRLOG).read()[size0:]
        lines = new.splitlines()
        print("\nerror log lines added by one deadlock with innodb_print_all_deadlocks=ON:", len(lines))
        for l in lines[:6]: print("   ", l[:160])
        print("deadlocks counted by lock_deadlocks so far:", lab.q(admin, "SELECT COUNT FROM information_schema.INNODB_METRICS WHERE NAME='lock_deadlocks'")[0][0])
    finally:
        lab.stop(p)

if __name__ == "__main__":
    main()
