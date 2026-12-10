#!/usr/bin/env python3
"""
Replication lag forensics lab -- companion to "MySQL Under Pressure, part 3".

Topology (one host):
  source  mysqld :3307  <-- proxy :3309 (this script) <-- replica mysqld :3308 (GTID auto-position)

Ground truth: the source writes REPLACE INTO lab.hb VALUES (1, NOW(6)) every 100 ms.
On the replica, staleness = NOW(6) - hb.ts  (same host, same clock).

Scenarios
  throttle   : 0-5 s normal; 5-35 s proxy limits source->replica to --rate bytes/s; then normal
  blackhole  : 0-5 s normal; 5 s .. 5+--hole s the proxy silently stops forwarding (sockets stay open);
               new connections are accepted and then ignored, like a firewall dropping packets
  sleepy_trx : a source transaction that stays open 15 s doing almost nothing, then commits
  big_update : a source UPDATE over --rows rows (slow to apply on the replica too)

Usage: sudo python3 repl_lab.py --scenario throttle
"""
import argparse, json, os, socket, subprocess, threading, time
import pymysql
import lab

RBASE = "/var/lib/mysql-lab-replica"; RDATA = f"{RBASE}/data"; RSOCK = f"{RBASE}/mysqld.sock"
PROXY_PORT = 3309

# ---------------------------------------------------------------- proxy
class Proxy:
    def __init__(self, listen_port, up_port):
        self.mode = "normal"; self.rate = None
        self.srv = socket.socket(); self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", listen_port)); self.srv.listen(16); self.up_port = up_port
        self.bytes_down = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            c, _ = self.srv.accept()
            if self.mode == "blackhole":
                threading.Thread(target=self._swallow, args=(c,), daemon=True).start(); continue
            u = socket.create_connection(("127.0.0.1", self.up_port))
            threading.Thread(target=self._pump, args=(c, u, False), daemon=True).start()
            threading.Thread(target=self._pump, args=(u, c, True), daemon=True).start()

    def _swallow(self, c):
        while self.mode == "blackhole":
            time.sleep(0.2)
        c.close()                                   # once the hole ends, drop it; the client retries

    def _pump(self, src, dst, downstream):
        try:
            while True:
                while self.mode == "blackhole":
                    time.sleep(0.05)                # hold the bytes, keep the socket open
                data = src.recv(16384 if not (downstream and self.mode == "throttle") else 4096)
                if not data:
                    break
                while self.mode == "blackhole":
                    time.sleep(0.05)
                dst.sendall(data)
                if downstream:
                    self.bytes_down += len(data)
                    if self.mode == "throttle" and self.rate:
                        time.sleep(len(data) / self.rate)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try: s.close()
                except OSError: pass

# ---------------------------------------------------------------- servers
def rconn():
    return pymysql.connect(unix_socket=RSOCK, user="root", autocommit=True)

def start_replica():
    lab.sh(f"rm -rf {RBASE} && mkdir -p {RBASE} && chown mysql:mysql {RBASE}")
    lab.sh(f"mysqld --no-defaults --user=mysql --datadir={RDATA} --initialize-insecure")
    p = subprocess.Popen(["mysqld", "--no-defaults", "--user=mysql", f"--datadir={RDATA}",
        f"--socket={RSOCK}", "--port=3308", f"--log-error={RBASE}/error.log",
        f"--pid-file={RBASE}/mysqld.pid", "--mysqlx=OFF", "--server-id=2",
        "--log-bin=binlog", "--gtid-mode=ON", "--enforce-gtid-consistency=ON",
        "--read-only=ON", "--relay-log-recovery=ON", "--innodb-buffer-pool-size=512M"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):
        try: rconn().close(); return p
        except Exception: time.sleep(0.5)
    raise RuntimeError("replica did not start")

def replica_status(r):
    cur = r.cursor(pymysql.cursors.DictCursor); cur.execute("SHOW REPLICA STATUS"); return cur.fetchone() or {}

# ---------------------------------------------------------------- run
def run(a):
    lab.init()
    src = lab.start(1, 1)
    c = lab.conn()
    lab.q(c, "CREATE USER 'repl'@'127.0.0.1' IDENTIFIED BY 'repl'")
    lab.q(c, "GRANT REPLICATION SLAVE ON *.* TO 'repl'@'127.0.0.1'")
    lab.q(c, "CREATE DATABASE lab")
    lab.q(c, "CREATE TABLE lab.hb (id INT PRIMARY KEY, ts DATETIME(6) NOT NULL)")
    lab.q(c, "CREATE TABLE lab.load_t (id BIGINT AUTO_INCREMENT PRIMARY KEY, pad VARCHAR(1024) NOT NULL)")
    lab.q(c, "CREATE TABLE lab.big (id INT PRIMARY KEY, v INT NOT NULL, pad CHAR(100) NOT NULL)")
    if a.scenario == "big_update":
        lab.q(c, "SET SESSION cte_max_recursion_depth = 10000000")
        lab.q(c, f"""INSERT INTO lab.big WITH RECURSIVE s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s WHERE n<{a.rows})
                     SELECT n, 0, REPEAT('x',100) FROM s""")
    lab.q(c, "INSERT INTO lab.hb VALUES (1, NOW(6))")

    proxy = Proxy(PROXY_PORT, lab.PORT)
    rep = start_replica(); r = rconn()
    lab.q(r, f"""CHANGE REPLICATION SOURCE TO SOURCE_HOST='127.0.0.1', SOURCE_PORT={PROXY_PORT},
                 SOURCE_USER='repl', SOURCE_PASSWORD='repl', SOURCE_AUTO_POSITION=1,
                 GET_SOURCE_PUBLIC_KEY=1, SOURCE_CONNECT_RETRY=5, SOURCE_RETRY_COUNT=1000""")
    lab.q(r, "START REPLICA")
    # wait until the replica has everything (including the big table)
    for _ in range(600):
        if lab.q(r, f"SELECT GTID_SUBSET('{lab.q(c,'SELECT @@gtid_executed')[0][0]}', @@gtid_executed)")[0][0]: break
        time.sleep(0.5)
    settings = dict(zip(["replica_net_timeout", "replica_parallel_workers", "replica_preserve_commit_order", "heartbeat_period"],
        lab.q(r, """SELECT @@replica_net_timeout, @@replica_parallel_workers, @@replica_preserve_commit_order,
                    (SELECT HEARTBEAT_INTERVAL FROM performance_schema.replication_connection_configuration LIMIT 1)""")[0]))

    stop = threading.Event(); T0 = time.time(); rel = lambda: round(time.time() - T0, 2)
    events, samples = [], []

    def heartbeat():
        h = lab.conn()
        while not stop.is_set():
            lab.q(h, "REPLACE INTO lab.hb VALUES (1, NOW(6))"); time.sleep(0.1)

    def load():
        l = lab.conn(); cur = l.cursor()
        while not stop.is_set():
            cur.execute("INSERT INTO lab.load_t (pad) VALUES (REPEAT(MD5(RAND()), 32))")  # ~1 KB row
            time.sleep(1 / a.load_rps)

    def sampler():
        s = rconn()
        while not stop.is_set():
            st = replica_status(s)
            row = lab.q(s, """SELECT TIMESTAMPDIFF(MICROSECOND, ts, NOW(6))/1e6 FROM lab.hb WHERE id=1""")
            truth = float(row[0][0]) if row else None
            conn = lab.q(s, """SELECT SERVICE_STATE,
                      TIMESTAMPDIFF(MICROSECOND, LAST_QUEUED_TRANSACTION_ORIGINAL_COMMIT_TIMESTAMP, NOW(6))/1e6,
                      TIMESTAMPDIFF(MICROSECOND, LAST_HEARTBEAT_TIMESTAMP, NOW(6))/1e6
                      FROM performance_schema.replication_connection_status""")[0]
            app = lab.q(s, """SELECT TIMESTAMPDIFF(MICROSECOND, MAX(LAST_APPLIED_TRANSACTION_ORIGINAL_COMMIT_TIMESTAMP), NOW(6))/1e6
                      FROM performance_schema.replication_applier_status_by_worker""")[0][0]
            sbs = st.get("Seconds_Behind_Source")
            samples.append(dict(t=rel(), sbs=sbs, io=st.get("Replica_IO_Running"), sql=st.get("Replica_SQL_Running"),
                                io_state=st.get("Replica_IO_State"), truth=truth,
                                conn_state=conn[0], received_age=float(conn[1]) if conn[1] is not None else None,
                                since_source_heartbeat=float(conn[2]) if conn[2] is not None else None,
                                applied_age=float(app) if app is not None else None,
                                proxy_mode=proxy.mode, proxy_bytes=proxy.bytes_down,
                                io_error=st.get("Last_IO_Error") or ""))
            time.sleep(a.sample_ms / 1000)

    for f in (heartbeat, load, sampler):
        threading.Thread(target=f, daemon=True).start()

    time.sleep(5)
    if a.scenario == "throttle":
        proxy.rate = a.rate; proxy.mode = "throttle"; events.append((rel(), f"proxy throttles source->replica to {a.rate} B/s"))
        time.sleep(30); proxy.mode = "normal"; events.append((rel(), "proxy back to normal"))
        time.sleep(a.tail)
    elif a.scenario == "blackhole":
        proxy.mode = "blackhole"; events.append((rel(), "proxy silently stops forwarding"))
        time.sleep(a.hole); proxy.mode = "normal"; events.append((rel(), "proxy forwards again"))
        time.sleep(a.tail)
    elif a.scenario == "sleepy_trx":
        s2 = lab.conn(); cur = s2.cursor()
        cur.execute("BEGIN"); cur.execute("INSERT INTO lab.load_t (pad) VALUES ('sleepy-start')")
        events.append((rel(), "source: BEGIN; INSERT; (transaction left open)"))
        time.sleep(15)
        cur.execute("INSERT INTO lab.load_t (pad) VALUES ('sleepy-end')"); cur.execute("COMMIT")
        events.append((rel(), "source: INSERT; COMMIT (transaction was open 15 s)"))
        time.sleep(a.tail)
    elif a.scenario == "big_update":
        s2 = lab.conn(); t = time.time()
        events.append((rel(), f"source: UPDATE lab.big SET v = v + 1 ({a.rows} rows) starts"))
        lab.q(s2, "UPDATE lab.big SET v = v + 1")
        events.append((rel(), f"source: UPDATE committed after {round(time.time()-t,2)} s"))
        time.sleep(a.tail)
    stop.set(); time.sleep(1)
    final = replica_status(r)
    events.append((rel(), f"end: IO={final.get('Replica_IO_Running')} SQL={final.get('Replica_SQL_Running')} SBS={final.get('Seconds_Behind_Source')}"))
    lab.q(r, "STOP REPLICA"); lab.q(r, "SHUTDOWN"); rep.wait(60); lab.stop(src)
    return dict(scenario=a.scenario, settings=settings, args=vars(a), events=events, samples=samples)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True, choices=["throttle", "blackhole", "sleepy_trx", "big_update"])
    ap.add_argument("--rate", type=int, default=100_000, help="throttle: bytes/s source->replica")
    ap.add_argument("--load-rps", type=float, default=300, help="background ~1 KB inserts per second")
    ap.add_argument("--hole", type=float, default=90, help="blackhole duration, s")
    ap.add_argument("--rows", type=int, default=1_000_000)
    ap.add_argument("--tail", type=float, default=25)
    ap.add_argument("--sample-ms", type=float, default=500, help="replica sampling interval")
    print(json.dumps(run(ap.parse_args()), default=str))
