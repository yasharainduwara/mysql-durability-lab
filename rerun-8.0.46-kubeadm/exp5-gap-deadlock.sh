#!/usr/bin/env bash
# Run on SOURCE. Two sessions lock the same gap by selecting rows that don't exist,
# then both try to insert into it -> insert-intention locks wait on each other -> deadlock.
source "$(dirname "$0")/common.sh"
start_log exp5-gap
banner "EXP 5 - Deadlock over rows that don't exist"
mysql -e "DROP TABLE IF EXISTS lab.t_gap; CREATE TABLE lab.t_gap (id INT PRIMARY KEY); INSERT INTO lab.t_gap VALUES (10),(20),(30);"
q "SELECT @@transaction_isolation; SELECT id FROM lab.t_gap"
LOCKS="SELECT t.PROCESSLIST_ID AS conn, dl.ENGINE_TRANSACTION_ID AS trx, dl.LOCK_TYPE, dl.LOCK_MODE, dl.LOCK_STATUS, dl.LOCK_DATA
       FROM performance_schema.data_locks dl JOIN performance_schema.threads t ON t.THREAD_ID = dl.THREAD_ID
       WHERE dl.OBJECT_NAME='t_gap' ORDER BY conn, dl.LOCK_TYPE DESC"

# timeline: A select t0, B select t1, A insert t6, B insert t10
( echo "SELECT CONNECTION_ID() AS A_conn; BEGIN; SELECT id FROM lab.t_gap WHERE id=15 FOR UPDATE;"; sleep 6
  echo "INSERT INTO lab.t_gap VALUES (15);"; sleep 8; echo "ROLLBACK;" ) | mysql -vv --force > /tmp/exp5-A.txt 2>&1 &
sleep 1
( echo "SELECT CONNECTION_ID() AS B_conn; BEGIN; SELECT id FROM lab.t_gap WHERE id=16 FOR UPDATE;"; sleep 9
  echo "INSERT INTO lab.t_gap VALUES (16);"; sleep 4; echo "ROLLBACK;" ) | mysql -vv --force > /tmp/exp5-B.txt 2>&1 &
sleep 3
step "t+4s  A: SELECT ... WHERE id=15 FOR UPDATE   B: SELECT ... WHERE id=16 FOR UPDATE   (0 rows each)"
q "$LOCKS"
sleep 4
step "t+8s  A: INSERT VALUES (15)  -> waits for B's gap lock"
q "$LOCKS"
sleep 5
step "t+13s  B: INSERT VALUES (16)  -> deadlock"
echo "== Session A =="; grep -vE '^-+$|^$' /tmp/exp5-A.txt
echo "== Session B =="; grep -vE '^-+$|^$' /tmp/exp5-B.txt
step "SHOW ENGINE INNODB STATUS - LATEST DETECTED DEADLOCK"
mysql -e "SHOW ENGINE INNODB STATUS\G" | sed -n '/LATEST DETECTED DEADLOCK/,/^TRANSACTIONS$/p' | head -70
wait
