#!/usr/bin/env bash
# Run on SOURCE. kill -9 mysqld under load for each flush/sync_binlog combination,
# then compare: commits the client got OK for, rows on source after recovery, rows on replica.
source "$(dirname "$0")/common.sh"
COMBOS=${COMBOS:-"1:1 1:0 2:1 2:0 0:1 0:0"}     # innodb_flush_log_at_trx_commit:sync_binlog
LOAD_SECONDS=${LOAD_SECONDS:-6}
start_log exp1-crash
banner "EXP 1 - kill -9 under every flush / sync_binlog combination"
q "CREATE TABLE IF NOT EXISTS lab.t_crash (run VARCHAR(40), id INT, pad CHAR(100), PRIMARY KEY (run, id))"

replica_caught_up() {
  local g; g=$(mysql -N -e "SELECT REPLACE(@@gtid_executed, '\n', '')")
  for _ in $(seq 1 240); do
    [ "$(mysql --defaults-file=$LABCNF -h "$REPLICA_IP" -N -e "SELECT GTID_SUBSET('$g', @@gtid_executed)" 2>/dev/null)" = 1 ] && return 0
    sleep 0.5
  done; echo "(replica did not catch up within 120 s)"
}

RESULTS=()
for c in $COMBOS; do
  F=${c%:*}; S=${c#*:}; RUN="f${F}_s${S}_$(date +%H%M%S)"
  step "Run $RUN : innodb_flush_log_at_trx_commit=$F  sync_binlog=$S"
  mysql -e "SET GLOBAL innodb_flush_log_at_trx_commit=$F; SET GLOBAL sync_binlog=$S;"
  # single client session, one autocommit INSERT per row; count the "Query OK" acks it received
  ( seq 1 100000000 | awk -v r="$RUN" '{printf "INSERT INTO lab.t_crash VALUES (\"%s\",%d,REPEAT(\"x\",100));\n", r, $1}' \
      | mysql -vv lab 2>/dev/null | grep -c "^Query OK" > /tmp/acked.$RUN ) &
  LOADER=$!
  sleep "$LOAD_SECONDS"
  crash_mysqld
  wait $LOADER 2>/dev/null
  ACK=$(cat /tmp/acked.$RUN)
  T0=$(date +%s.%N); restart_mysqld; T1=$(date +%s.%N)
  SRC=$(mysql -N -e "SELECT COUNT(*) FROM lab.t_crash WHERE run='$RUN'")
  replica_caught_up
  REP=$(mysql --defaults-file=$LABCNF -h "$REPLICA_IP" -N -e "SELECT COUNT(*) FROM lab.t_crash WHERE run='$RUN'")
  printf "acked=%s  source=%s  replica=%s  restart=%.1fs\n" "$ACK" "$SRC" "$REP" "$(awk -v a="$T0" -v b="$T1" 'BEGIN{print b-a}')"
  RESULTS+=("$(printf '%-5s %-11s %10s %10s %10s %12s %14s' "$F" "$S" "$ACK" "$SRC" "$REP" "$((ACK>SRC ? ACK-SRC : 0))" "$((REP>SRC ? REP-SRC : 0))")")
done

mysql -e "SET GLOBAL innodb_flush_log_at_trx_commit=1; SET GLOBAL sync_binlog=1;"
step "Summary (rows)"
printf '%-5s %-11s %10s %10s %10s %12s %14s\n' flush sync_binlog acked source replica "acked-lost" "replica-only"
printf '%s\n' "${RESULTS[@]}"
step "GTID sets after the last run"
q "SELECT @@hostname AS host, @@gtid_executed AS gtid_executed"
qrep "SELECT @@hostname AS host, @@gtid_executed AS gtid_executed"
step "Crash recovery lines from $ERRLOG (last run)"
grep -E "Database was not shutdown normally|Starting crash recovery|Apply batch|crash recovery|ready for connections" "$ERRLOG" | tail -8
