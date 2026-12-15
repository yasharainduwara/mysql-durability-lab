#!/usr/bin/env bash
# Run on SOURCE. One idle open transaction + one ALTER = every later query on the table waits.
source "$(dirname "$0")/common.sh"
start_log exp2-mdl
banner "EXP 2 - Metadata lock pile-up behind an idle transaction"
mysql -e "CREATE TABLE IF NOT EXISTS lab.t_mdl (id INT PRIMARY KEY, v INT); INSERT IGNORE INTO lab.t_mdl VALUES (1,1),(2,2),(3,3);"
q "SELECT @@lock_wait_timeout AS lock_wait_timeout_seconds, ROUND(@@lock_wait_timeout/86400) AS days"

step "Session 1: BEGIN; SELECT ... ; then goes idle without COMMIT"
( echo "BEGIN; SELECT * FROM lab.t_mdl LIMIT 1;"; sleep 120; echo "COMMIT;" ) | mysql >/dev/null 2>&1 &
IDLE=$!; sleep 2
step "Session 2: ALTER TABLE lab.t_mdl ADD COLUMN ...  (needs an exclusive metadata lock)"
( mysql -vv -e "ALTER TABLE lab.t_mdl ADD COLUMN c$(date +%s) INT" > /tmp/exp2-alter.txt 2>&1 ) &
sleep 2
step "Sessions 3-7: plain SELECT COUNT(*) FROM lab.t_mdl"
for _ in 1 2 3 4 5; do ( mysql -e "SELECT COUNT(*) FROM lab.t_mdl" >/dev/null 2>&1 ) & done
sleep 3

step "Processlist"
q "SELECT ID, COMMAND, TIME, STATE, LEFT(INFO,45) AS query FROM information_schema.PROCESSLIST
   WHERE USER='root' AND ID<>CONNECTION_ID() ORDER BY TIME DESC, ID"
step "performance_schema.metadata_locks on lab.t_mdl"
q "SELECT t.PROCESSLIST_ID AS conn, ml.LOCK_TYPE, ml.LOCK_DURATION, ml.LOCK_STATUS
   FROM performance_schema.metadata_locks ml JOIN performance_schema.threads t ON t.THREAD_ID = ml.OWNER_THREAD_ID
   WHERE ml.OBJECT_SCHEMA='lab' AND ml.OBJECT_NAME='t_mdl' ORDER BY ml.LOCK_STATUS, conn"
step "Who is blocking the ALTER (sys.schema_table_lock_waits)"
q "SELECT DISTINCT waiting_pid, LEFT(waiting_query,40) AS waiting_query, blocking_pid, blocking_lock_type, sql_kill_blocking_connection
   FROM sys.schema_table_lock_waits WHERE object_name='t_mdl' AND waiting_query LIKE 'ALTER%'"

BP=$(mysql -N -e "SELECT blocking_pid FROM sys.schema_table_lock_waits WHERE object_name='t_mdl' AND waiting_query LIKE 'ALTER%' LIMIT 1")
step "KILL $BP  (the idle transaction)"
mysql -e "KILL $BP"; pkill -P $IDLE 2>/dev/null; kill $IDLE 2>/dev/null; sleep 3
q "SELECT ID, COMMAND, TIME, STATE, LEFT(INFO,45) AS query FROM information_schema.PROCESSLIST
   WHERE USER='root' AND ID<>CONNECTION_ID() AND COMMAND<>'Sleep'"
echo "ALTER output:"; cat /tmp/exp2-alter.txt
wait 2>/dev/null
