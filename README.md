# mysql-durability-lab

Companion code for the **MySQL Under Pressure** series:

- Part 1, *I Crashed MySQL 31 Times to See What It Really Loses*: `lab.py`, `replica_test.py`, `strace_by_file.sh`
- Part 2, *One Idle Transaction Froze My Table*: `mdl_lab.py`, `mdl_checks.py` (see the Part 2 section below)
- Part 3, *Seconds_Behind_Source Said Zero. My Replica Disagreed.*: `repl_lab.py`, `repl_summary.py`, `repl_charts.py` (see the Part 3 section below)
- Part 4, *One Idle SELECT Grew My History List to 178,000*: `hll_lab.py`, `hll_summary.py`, `hll_checks.py`, `hll_chart.py` (see the Part 4 section below)
- Part 5, *Deadlocks Over Rows That Don't Exist*: `dl_lab.py`, `dl_show.py`, `dl_checks.py` (see the Part 5 section below)
- Part 6, *The Default Redo Log Cost Me 38% of My Write Throughput*: `redo_lab.py`, `redo_show.py`, `redo_phases.py` (see the Part 6 section below)
- Part 7, *My "Instant" ALTER Rebuilt the Whole Table*: `ddl_lab.py` (see the Part 7 section below)

## Before you run anything

These scripts are built to break MySQL on purpose. **Run them only on a throwaway VM, never on a host with a MySQL you care about.**

- They run as root (`sudo`), start their own `mysqld` with `--no-defaults`, and `SIGKILL` it in the crash tests.
- Each run **deletes and recreates** `/var/lib/mysql-lab` (and `/var/lib/mysql-lab-replica` for replica tests).
- They use ports 3307 (lab server), 3308 (replica) and 3309 (TCP proxy in part 3). Root has no password and a `repl`/`repl` user is created for replication: fine on a lab box, not elsewhere.

Tested on Ubuntu with the MySQL 8.0.46 package (`mysql-server-8.0`), Python 3 and PyMySQL:

```bash
sudo apt-get install -y mysql-server-8.0 python3-pymysql strace
sudo systemctl stop mysql   # the lab runs its own mysqld; the system one can stay stopped
```

Results in `results/` are the raw output behind each post (2 vCPU / 7 GB cloud VM). Your numbers will differ; the posts say which behaviours should transfer.

## Part 1

Reproduces, on a single Linux host:

1. **Experiment 1** - SIGKILL mysqld mid-workload under every `innodb_flush_log_at_trx_commit` × `sync_binlog`
   combination; compare client-acknowledged commits vs InnoDB rows vs binary-log rows vs `gtid_executed`.
2. **Experiment 2** - the same crash with a live GTID replica attached; compare row counts, GTID sets and checksums.
3. **Experiment 3** - attribute every `fsync`/`fdatasync` mysqld issues during commits to the file it targets,
   plus commit latency per setting.

## Requirements

- Linux, root (the scripts start their own `mysqld` as user `mysql` under `/var/lib/mysql-lab*`)
- MySQL server binaries on `PATH` (tested: 8.0.46, Ubuntu 24.04 package)
- `pip install pymysql`, `strace`, `bc` (and `matplotlib` for `repl_charts.py` / `hll_chart.py`, which write PNGs to `results/charts/`)
- Stop any other mysqld using ports 3307/3308.

## Run

```bash
sudo python3 lab.py init
# Experiment 1 (one setting; repeat for each)
sudo python3 lab.py crash --trx 0 --binlog 1 --kill-after 4 --trials 3
sudo python3 lab.py crash --trx 0 --binlog 1 --kill-after 4 --trials 3 --extra=--innodb-log-writer-threads=OFF
# Experiment 2
sudo python3 replica_test.py --trx 0 --extra=--innodb-log-writer-threads=OFF
sudo python3 replica_test.py --trx 1            # control
# Experiment 3
sudo python3 lab.py fsync --commits 3000        # counters + latency
#   strace attribution: start a lab server (python3 -c "import lab; lab.start(1,1)") then
sudo ./strace_by_file.sh 2 1 1000
```

## Output fields (crash)

| field | meaning |
|---|---|
| `acked` | highest id whose INSERT (autocommit) returned OK to the client |
| `innodb_rows` | `COUNT(*)` after crash recovery |
| `binlog_rows` | rows decoded from the binlog (`mysqlbinlog -v`) written since the run started |
| `lost_acked` | `acked − innodb_rows`; negative = committed but the OK never reached the client |
| `in_binlog_not_innodb` | transactions present in the binlog but missing from InnoDB |
| `missing_but_gtid_executed` | for each of those: its GTID and whether `@@gtid_executed` claims it |

## Raw results from the article

`results/` holds the unedited output used for every table in the post (MySQL 8.0.46, 2 vCPU VM, ext4/virtio).

## Not covered

Power loss is not simulated (see Experiment 3 for the inference and its limits); single writer only; 9.x not run.


## Part 2 - metadata lock pile-ups

```bash
sudo python3 lab.py init                      # once; Part 2 reuses the same lab instance
sudo python3 mdl_lab.py --scenario instant    # > results/mdl/instant.json
python3 mdl_summary.py results/mdl/instant.json   # per-0.5 s timeline + mid-freeze snapshot
python3 mdl_compact.py results/mdl/*.json         # one-line summary per run
sudo python3 mdl_checks.py                    # PyMySQL default autocommit + blocker query
```

Scenarios: `control`, `instant`, `inplace_index`, `copy`, `rc_blocker`, `autocommit_blocker`,
`timeout` (ALTER with `lock_wait_timeout=3`), `kill` (kill the idle transaction), `kill_ddl` (kill the ALTER),
`arrivals` (adds a new connection per request every 20 ms; the app user has no admin privileges).

Each run: 16 autocommit readers; at ~2 s an `app` session runs `BEGIN; SELECT ... WHERE id=1;` and idles;
at ~4 s the ALTER starts from an admin session; the idle transaction ends 10 s after the ALTER starts.


## Part 3 - replication lag forensics

Topology on one host: source `:3307` <- TCP proxy `:3309` (inside `repl_lab.py`) <- replica `:3308`, GTID auto-position.
Ground truth: the source writes `REPLACE INTO lab.hb VALUES (1, NOW(6))` every 100 ms; on the replica, lag = `NOW(6) - ts`.

```bash
sudo python3 repl_lab.py --scenario throttle                                 # slow link, steady traffic
sudo python3 repl_lab.py --scenario throttle --load-rps 0.001 --rate 1500    # slow link, light traffic
sudo python3 repl_lab.py --scenario blackhole --hole 90                      # silent drop (sockets held open)
sudo python3 repl_lab.py --scenario big_update --tail 40                     # 1M-row UPDATE on the source
sudo python3 repl_lab.py --scenario sleepy_trx --tail 5 --sample-ms 20       # transaction left open 15 s
# each prints one JSON line (pipe through `grep '^{'` to drop the init message)
python3 repl_summary.py results/repl/blackhole.json 2                        # timeline, every 2 s
python3 repl_charts.py                                                       # charts -> results/charts/*.png
```


## Part 4 - history list length and purge lag

Workload: two threads updating a 1,000-row table, plus a job queue (insert at one end, `SELECT ... ORDER BY id LIMIT 1` + `DELETE` at the other).
A probe samples history list length (`INNODB_METRICS.trx_rseg_history_len`), undo file sizes, query latency and throughput every 0.5 s.

```bash
sudo python3 hll_lab.py --blocker rr   --block-at 20 --block-until 140 --tail 80   # two-minute idle REPEATABLE READ snapshot
sudo python3 hll_lab.py --blocker none --block-at 20 --block-until 140 --tail 80   # control
# 60-second variants: rc | begin_only | autocommit | snapshot | pymysql_default
sudo python3 hll_lab.py --blocker snapshot --block-at 20 --block-until 80 --tail 20
# undo truncation with a low threshold (10 MiB)
sudo python3 hll_lab.py --blocker rr --block-at 20 --block-until 80 --tail 60 --max-undo 10485760
# each prints one JSON line (pipe through `grep '^{'`)
python3 hll_summary.py results/hll/rr.json 10      # timeline every 10 s
python3 hll_chart.py                                # chart -> results/charts/hll.png
sudo python3 hll_checks.py                          # diagnostics: INNODB_TRX culprit query, InnoDB status, statement history
```


## Part 5 - deadlocks, gap locks and data_locks

Scripted sessions on `lab.t (id INT PRIMARY KEY, k INT, v INT, KEY ix_k (k))` with rows id = k = 10..100, capturing
`performance_schema.data_locks` after each step, plus an upsert concurrency benchmark.

```bash
sudo python3 dl_lab.py check_insert --iso RR                 # SELECT ... FOR UPDATE on 25 and 27, then INSERT -> deadlock
sudo python3 dl_lab.py check_insert --iso RC --same-key 1    # same key under READ COMMITTED -> duplicate-key error
sudo python3 dl_lab.py range_map --iso RR --where "k BETWEEN 30 AND 50"   # which inserts/updates a range UPDATE blocks
sudo python3 dl_lab.py range_map --iso RR --where "v = 999"               # unindexed column, matches nothing
sudo python3 dl_lab.py dup3 --iso RC                         # the manual's three-session duplicate-key deadlock
sudo python3 dl_lab.py bench --pattern check_insert --iso RR --threads 8 --secs 20 --keyspace 10000000
sudo python3 dl_lab.py bench --pattern iodku        --iso RR --threads 8 --secs 20 --keyspace 10000000
# each prints one JSON line (pipe through `grep '^{'`); pretty-print with:
python3 dl_show.py results/dl/check_insert_rr.json
sudo python3 dl_checks.py    # THREAD_ID vs ENGINE_TRANSACTION_ID attribution, sys.innodb_lock_waits, innodb_print_all_deadlocks
```


## Part 6 - redo log capacity, checkpoint age and crash recovery

8 threads of random 20-row updates on `lab.big` (2M rows, ~0.5 GB, 2 GiB buffer pool), sampled every 0.5 s:
commits/s, slowest transaction, checkpoint age (`Innodb_redo_log_current_lsn - Innodb_redo_log_checkpoint_lsn`),
dirty pages, redo MB/s, pages flushed/s, `Innodb_buffer_pool_wait_free`.

```bash
sudo python3 redo_lab.py defaults                                   # print redo/flushing defaults of the lab server
sudo python3 redo_lab.py run --capacity 8M   --secs 90 > results/redo/run_8M.json
sudo python3 redo_lab.py run --capacity 100M --secs 90 > results/redo/run_100M.json
sudo python3 redo_lab.py run --capacity 1G   --secs 300 > results/redo/run_1G_300.json
sudo python3 redo_lab.py run --capacity 100M --secs 90 \
  --extra=--innodb-io-capacity=2000 --extra=--innodb-io-capacity-max=4000 > results/redo/run_100M_io2000.json
sudo python3 redo_lab.py crash --capacity 1G --secs 60 --extra=--log-error-verbosity=3 > results/redo/crash2_1G.json
sudo python3 redo_lab.py run --capacity 100M --secs 180 --resize-to 1G --resize-at 60 > results/redo/resize_100M_to_1G.json
# each prints one JSON line (pipe through `grep '^{'`)
python3 redo_show.py results/redo/run_100M.json 5                 # timeline in 5 s steps
python3 redo_phases.py results/redo/errorlog_crash2_1G.log        # crash-recovery phases from a verbose error log
```

A stall window is a 0.5 s sample below 25% of the run's median commits/s. Single runs per configuration on a 2-vCPU VM;
recovery times were measured with redo and data in the OS page cache.


## Part 7 - online DDL on a busy table

`lab.big (id INT PK, v INT, k INT, pad CHAR(100))`, 2M rows (~284 MB), 2 GiB buffer pool, 1 GiB redo.
Load: 8 writer threads (autocommit `UPDATE ... SET v = v + 1 WHERE id = <random>`) + 2 reader threads (PK SELECT);
every statement timed. 10 s baseline, the ALTER, 10 s after. "Longest pause" = longest stretch with no completed write/read.

Ops (`--op`): `instant_add`, `default_add` (no ALGORITHM clause), `add_index` (on k), `add_index_v` (on v, the updated column),
`rebuild` (`ENGINE=InnoDB`), `inplace_add`, `copy_type` (`MODIFY v BIGINT`).

```bash
for op in instant_add add_index rebuild copy_type; do
  sudo python3 ddl_lab.py run --op $op --rows 2000000 | grep '^{' > results/ddl/run_$op.json
done
sudo python3 ddl_lab.py run --op rebuild --log-max 1048576 | grep '^{' > results/ddl/logmax_1048576.json   # online log overflow
sudo python3 ddl_lab.py versions --rows 2000000 | grep '^{' > results/ddl/versions_2M.json               # 64 instant changes, the 65th
sudo python3 ddl_lab.py run --op default_add --versions 64 | grep '^{' > results/ddl/run_default_add_v64.json
sudo python3 ddl_lab.py run --op rebuild --replica --writer-sleep 0.025 --pre 20 --post 5 \
  | grep '^{' > results/ddl/replica_rebuild.json                                                     # replica + heartbeat
```

Replica runs use a second mysqld on the same VM (port 3308); the load is throttled (~300 writes/s) so the replica
keeps up before the DDL. Single runs per configuration except the rebuild (5 successful runs).
