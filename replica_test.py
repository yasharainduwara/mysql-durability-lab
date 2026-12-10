#!/usr/bin/env python3
"""
Source/replica divergence after a source mysqld crash.

Starts a source (lab.py instance, port 3307) and a GTID auto-position replica (port 3308),
runs the autocommit INSERT workload on the source, SIGKILLs the source, restarts it,
lets the replica reconnect and catch up, then compares both servers.

Usage: sudo python3 replica_test.py --trx 0 [--extra=--innodb-log-writer-threads=OFF]
"""
import argparse, os, signal, subprocess, threading, time
import pymysql
import lab

RBASE = "/var/lib/mysql-lab-replica"; RDATA = f"{RBASE}/data"; RSOCK = f"{RBASE}/mysqld.sock"

def rconn():
    return pymysql.connect(unix_socket=RSOCK, user="root", autocommit=True)

def start_replica():
    if not os.path.exists(RDATA):
        lab.sh(f"mkdir -p {RBASE} && chown mysql:mysql {RBASE}")
        lab.sh(f"mysqld --no-defaults --user=mysql --datadir={RDATA} --initialize-insecure")
    p = subprocess.Popen(["mysqld", "--no-defaults", "--user=mysql", f"--datadir={RDATA}",
        f"--socket={RSOCK}", "--port=3308", f"--log-error={RBASE}/error.log",
        f"--pid-file={RBASE}/mysqld.pid", "--mysqlx=OFF", "--server-id=2",
        "--log-bin=binlog", "--gtid-mode=ON", "--enforce-gtid-consistency=ON",
        "--read-only=ON", "--relay-log-recovery=ON", "--innodb-buffer-pool-size=256M"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):
        try: rconn().close(); return p
        except Exception: time.sleep(0.5)
    raise RuntimeError("replica did not start")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trx", type=int, default=0)
    ap.add_argument("--binlog", type=int, default=1)
    ap.add_argument("--kill-after", type=float, default=4)
    ap.add_argument("--extra", action="append", default=[])
    a = ap.parse_args(); lab.EXTRA.extend(a.extra)

    lab.init(); lab.sh(f"rm -rf {RBASE}")
    src = lab.start(a.trx, a.binlog)
    c = lab.conn()
    lab.q(c, "CREATE USER 'repl'@'127.0.0.1' IDENTIFIED BY 'repl'")
    lab.q(c, "GRANT REPLICATION SLAVE ON *.* TO 'repl'@'127.0.0.1'")
    lab.q(c, "CREATE DATABASE lab")
    lab.q(c, "CREATE TABLE lab.t (id BIGINT PRIMARY KEY, pad CHAR(100) NOT NULL) ENGINE=InnoDB")

    rep = start_replica(); r = rconn()
    lab.q(r, """CHANGE REPLICATION SOURCE TO SOURCE_HOST='127.0.0.1', SOURCE_PORT=3307,
                SOURCE_USER='repl', SOURCE_PASSWORD='repl', SOURCE_AUTO_POSITION=1,
                GET_SOURCE_PUBLIC_KEY=1, SOURCE_CONNECT_RETRY=1, SOURCE_RETRY_COUNT=1000""")
    lab.q(r, "START REPLICA")
    time.sleep(2)

    acked = 0
    threading.Timer(a.kill_after, lambda: os.kill(src.pid, signal.SIGKILL)).start()
    cur = c.cursor()
    try:
        i = 0
        while True:
            i += 1
            cur.execute("INSERT INTO lab.t VALUES (%s, REPEAT('x',100))", (i,)); acked = i
    except Exception:
        pass
    src.wait()
    src = lab.start(a.trx, a.binlog); c = lab.conn()

    # wait for the replica to reconnect and apply everything the source's GTID set says exists
    src_gtids = lab.q(c, "SELECT @@GLOBAL.gtid_executed")[0][0]
    for _ in range(120):
        if lab.q(r, f"SELECT GTID_SUBSET('{src_gtids}', @@GLOBAL.gtid_executed)")[0][0]: break
        time.sleep(0.5)

    s_rows = lab.q(c, "SELECT COUNT(*) FROM lab.t")[0][0]
    r_rows = lab.q(r, "SELECT COUNT(*) FROM lab.t")[0][0]
    r_gtids = lab.q(r, "SELECT @@GLOBAL.gtid_executed")[0][0]
    s_sum = lab.q(c, "CHECKSUM TABLE lab.t")[0][1]
    r_sum = lab.q(r, "CHECKSUM TABLE lab.t")[0][1]
    missing = [row[0] for row in lab.q(r, f"SELECT id FROM lab.t WHERE id > {lab.q(c,'SELECT COALESCE(MAX(id),0) FROM lab.t')[0][0]} ORDER BY id")]
    io_err = lab.q(r, "SELECT LAST_ERROR_MESSAGE FROM performance_schema.replication_connection_status")[0][0]
    sql_err = lab.q(r, "SELECT LAST_ERROR_MESSAGE FROM performance_schema.replication_applier_status_by_worker LIMIT 1")[0][0]

    print(f"settings              : innodb_flush_log_at_trx_commit={a.trx} sync_binlog={a.binlog} extra={a.extra}")
    print(f"client acknowledged   : {acked}")
    print(f"source rows           : {s_rows}")
    print(f"replica rows          : {r_rows}")
    print(f"source gtid_executed  : {src_gtids}")
    print(f"replica gtid_executed : {r_gtids}")
    same_sql = f"SELECT GTID_SUBSET('{r_gtids}','{src_gtids}') AND GTID_SUBSET('{src_gtids}','{r_gtids}')"
    print(f"GTID sets identical   : {lab.q(c, same_sql)[0][0] == 1}")
    print(f"CHECKSUM TABLE src/rep: {s_sum} / {r_sum}")
    print(f"ids on replica only   : {missing[:10]}{' ...' if len(missing) > 10 else ''} ({len(missing)} rows)")
    print(f"replica IO/SQL errors : {io_err!r} / {sql_err!r}")
    lab.q(r, "STOP REPLICA"); lab.q(r, "SHUTDOWN"); rep.wait(60); lab.stop(src)

if __name__ == "__main__":
    main()
