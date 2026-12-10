#!/usr/bin/env python3
"""
Two checks for part 2's recommendations:
  1. A blocker-finding query: who holds a GRANTED lock on the table a pending EXCLUSIVE (DDL) is waiting for.
  2. Does a PyMySQL connection with default settings (autocommit not set) leave a transaction open after a SELECT?
Usage: sudo python3 mdl_checks.py
"""
import threading, time
import pymysql
import lab

FIND_BLOCKERS = """
SELECT p.OBJECT_SCHEMA, p.OBJECT_NAME,
       pt.PROCESSLIST_ID              AS ddl_pid,
       gt.PROCESSLIST_ID              AS blocker_pid,
       g.LOCK_TYPE                    AS blocker_lock,
       gt.PROCESSLIST_COMMAND         AS blocker_command,
       trx.trx_started                AS blocker_trx_started,
       TIMESTAMPDIFF(SECOND, trx.trx_started, NOW()) AS blocker_trx_age_s
FROM performance_schema.metadata_locks p
JOIN performance_schema.metadata_locks g
  ON g.OBJECT_TYPE = p.OBJECT_TYPE AND g.OBJECT_SCHEMA = p.OBJECT_SCHEMA AND g.OBJECT_NAME = p.OBJECT_NAME
 AND g.LOCK_STATUS = 'GRANTED' AND g.OWNER_THREAD_ID <> p.OWNER_THREAD_ID
JOIN performance_schema.threads pt ON pt.THREAD_ID = p.OWNER_THREAD_ID
JOIN performance_schema.threads gt ON gt.THREAD_ID = g.OWNER_THREAD_ID
LEFT JOIN information_schema.INNODB_TRX trx ON trx.trx_mysql_thread_id = gt.PROCESSLIST_ID
WHERE p.LOCK_STATUS = 'PENDING' AND p.LOCK_TYPE = 'EXCLUSIVE'
"""

def main():
    p = lab.start(1, 1)
    try:
        c = lab.conn()
        lab.q(c, "CREATE DATABASE IF NOT EXISTS lab")
        lab.q(c, "DROP TABLE IF EXISTS lab.t2")
        lab.q(c, "CREATE TABLE lab.t2 (id INT PRIMARY KEY, v INT)")
        lab.q(c, "INSERT INTO lab.t2 VALUES (1,1),(2,2)")
        print("wait_timeout =", lab.q(c, "SELECT @@GLOBAL.wait_timeout")[0][0])

        # PyMySQL with library defaults -- no autocommit argument, no BEGIN anywhere
        app = pymysql.connect(unix_socket=lab.SOCK, user="root")
        print("pymysql default autocommit_mode:", app.autocommit_mode,
              "| server @@session.autocommit:", lab.q(app, "SELECT @@session.autocommit")[0][0])
        cur = app.cursor(); cur.execute("SELECT v FROM lab.t2 WHERE id=1"); cur.fetchall()
        app_pid = lab.q(app, "SELECT CONNECTION_ID()")[0][0]
        # after the SELECT, the app does nothing (think: request finished, connection returned to a pool)
        print("INNODB_TRX after the app's SELECT:",
              lab.q(c, f"SELECT trx_mysql_thread_id, trx_state FROM information_schema.INNODB_TRX WHERE trx_mysql_thread_id={app_pid}"))
        print("app's granted metadata locks on lab.t2:",
              lab.q(c, f"""SELECT m.LOCK_TYPE, m.LOCK_DURATION, m.LOCK_STATUS FROM performance_schema.metadata_locks m
                           JOIN performance_schema.threads t ON t.THREAD_ID=m.OWNER_THREAD_ID
                           WHERE t.PROCESSLIST_ID={app_pid} AND m.OBJECT_NAME='t2'"""))

        res = {}
        def ddl():
            d = lab.conn(); lab.q(d, "SET SESSION lock_wait_timeout=4")
            s = time.time()
            try:
                lab.q(d, "ALTER TABLE lab.t2 ADD COLUMN c INT, ALGORITHM=INSTANT"); res["r"] = "ok"
            except Exception as e:
                res["r"] = f"error {e.args[0]}"
            res["secs"] = round(time.time() - s, 2)
        t = threading.Thread(target=ddl); t.start(); time.sleep(1.5)
        print("\nblocker query output while the ALTER waits:")
        cur2 = c.cursor(); cur2.execute(FIND_BLOCKERS)
        cols = [d[0] for d in cur2.description]
        for row in cur2.fetchall():
            print("  ", dict(zip(cols, row)))
        t.join()
        print("ALTER result with the default-settings PyMySQL session idle:", res)
        app.close()
    finally:
        lab.stop(p)

if __name__ == "__main__":
    main()
