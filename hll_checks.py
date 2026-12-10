#!/usr/bin/env python3
"""
Part 4 checks: what the diagnostics show while one idle REPEATABLE READ snapshot blocks purge.
  - is the trx_rseg_history_len metric enabled by default?
  - INNODB_TRX + PROCESSLIST for the blocker (the culprit-finding query used in the post)
  - the TRANSACTIONS section of SHOW ENGINE INNODB STATUS
  - the blocker's last statements from performance_schema
Usage: sudo python3 hll_checks.py
"""
import random, threading, time
import pymysql
import lab

CULPRIT = """
SELECT t.trx_mysql_thread_id                          AS pid,
       p.USER, p.HOST, p.COMMAND,
       p.TIME                                         AS state_seconds,
       TIMESTAMPDIFF(SECOND, t.trx_started, NOW())    AS trx_age_s,
       t.trx_isolation_level,
       t.trx_rows_modified,
       p.INFO                                         AS running_now
FROM information_schema.INNODB_TRX t
JOIN information_schema.PROCESSLIST p ON p.ID = t.trx_mysql_thread_id
ORDER BY t.trx_started
LIMIT 5
"""

def main():
    lab.init(); p = lab.start(1, 1)
    try:
        c = lab.conn()
        print("trx_rseg_history_len metric by default:",
              lab.q(c, "SELECT NAME, STATUS, COUNT FROM information_schema.INNODB_METRICS WHERE NAME='trx_rseg_history_len'"))
        lab.q(c, "CREATE DATABASE lab")
        lab.q(c, "CREATE TABLE lab.hot (id INT PRIMARY KEY, v BIGINT NOT NULL)")
        lab.q(c, "INSERT INTO lab.hot WITH RECURSIVE s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s WHERE n<1000) SELECT n, 0 FROM s")
        lab.q(c, "CREATE USER 'app'@'localhost' IDENTIFIED BY 'app'")
        lab.q(c, "GRANT SELECT, UPDATE ON lab.* TO 'app'@'localhost'")
        stop = threading.Event()
        def upd():
            u = lab.conn(); cur = u.cursor(); r = random.Random(1)
            while not stop.is_set():
                cur.execute("UPDATE lab.hot SET v = v + 1 WHERE id = %s", (r.randrange(1, 1001),))
        threading.Thread(target=upd, daemon=True).start()

        b = pymysql.connect(unix_socket=lab.SOCK, user="app", password="app")   # PyMySQL defaults: autocommit off
        bc = b.cursor(); bc.execute("SELECT v FROM lab.hot WHERE id = 1"); bc.fetchall()
        time.sleep(15)

        print("\nHLL (INNODB_STATUS):", [l for l in lab.q(c, "SHOW ENGINE INNODB STATUS")[0][2].splitlines() if "History list length" in l])
        cur = c.cursor(); cur.execute(CULPRIT); cols = [d[0] for d in cur.description]
        print("\nculprit query:")
        for r in cur.fetchall(): print("  ", dict(zip(cols, r)))
        st = lab.q(c, "SHOW ENGINE INNODB STATUS")[0][2]
        sec = st.split("TRANSACTIONS\n------------\n", 1)[1].split("\n--------\nFILE I/O", 1)[0]
        print("\nSHOW ENGINE INNODB STATUS, TRANSACTIONS section (first 25 lines):")
        print("\n".join(sec.splitlines()[:25]))
        print("\nlines mentioning ACTIVE or thread id 9 or read view:")
        lines = sec.splitlines()
        for i, l in enumerate(lines):
            if "ACTIVE" in l or " app" in l or "read view" in l or "not started" in l:
                print("  ", l)
        print("\nblocker's statement history:",
              lab.q(c, """SELECT h.SQL_TEXT FROM performance_schema.events_statements_history h
                          JOIN performance_schema.threads t ON t.THREAD_ID = h.THREAD_ID
                          WHERE t.PROCESSLIST_USER = 'app' ORDER BY h.EVENT_ID"""))
        stop.set(); b.close()
    finally:
        lab.stop(p)

if __name__ == "__main__":
    main()
