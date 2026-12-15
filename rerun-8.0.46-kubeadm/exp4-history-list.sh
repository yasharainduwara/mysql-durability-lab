#!/usr/bin/env bash
# Run on SOURCE. One session with autocommit=0 runs a single SELECT and never commits:
# its read view stops purge, and the history list grows under any write load.
source "$(dirname "$0")/common.sh"
DUR=${DUR:-120}
start_log exp4-history
banner "EXP 4 - One idle SELECT vs the InnoDB history list"
ensure_sbtest lab 1 200000
hl() { mysql -e "SHOW ENGINE INNODB STATUS\G" | grep -o "History list length [0-9]*" | awk '{print $4}'; }

step "Baseline"
echo "History list length: $(hl)"
q "SELECT @@transaction_isolation, @@innodb_purge_threads"

step "Idle session: SET autocommit=0; SELECT ...;  (never commits - like a driver with autocommit off)"
( echo "SET autocommit=0; SELECT COUNT(*) FROM lab.sbtest1 WHERE id <= 10;"; sleep 1800 ) | mysql >/dev/null 2>&1 &
IDLE=$!; sleep 2
q "SELECT trx_mysql_thread_id AS conn, trx_state, trx_started, trx_isolation_level, trx_is_read_only FROM information_schema.INNODB_TRX"

step "Write load: sysbench oltp_update_non_index, 8 threads, ${DUR}s  (history list every 15 s)"
( for t in $(seq 15 15 "$DUR"); do sleep 15; echo "  t+${t}s  History list length: $(hl)"; done ) &
MON=$!
$SB --mysql-db=lab --tables=1 --table-size=200000 --threads=8 --time="$DUR" oltp_update_non_index run | grep -E "transactions:|queries:"
wait $MON

step "Still open"
q "SELECT trx_mysql_thread_id AS conn, trx_state, trx_started, TIMESTAMPDIFF(SECOND, trx_started, NOW()) AS open_seconds FROM information_schema.INNODB_TRX"
echo "History list length: $(hl)"

CID=$(mysql -N -e "SELECT trx_mysql_thread_id FROM information_schema.INNODB_TRX ORDER BY trx_started LIMIT 1")
step "KILL $CID (the idle session) - purge resumes"
mysql -e "KILL $CID"; pkill -P $IDLE 2>/dev/null; kill $IDLE 2>/dev/null
for t in 5 10 15 20 25 30; do sleep 5; echo "  +${t}s  History list length: $(hl)"; done
