#!/usr/bin/env bash
# Run on SOURCE. Same write load with innodb_redo_log_capacity = 100 MiB (default) and 1 GiB,
# then the cost side: crash recovery time after kill -9 under load at each size.
source "$(dirname "$0")/common.sh"
DUR=${DUR:-120}; THREADS=${THREADS:-16}
start_log exp6-redo
banner "EXP 6 - Redo log capacity: 100 MiB vs 1 GiB"
ensure_sbtest lab_redo 4 200000
mysql -e "SET PERSIST log_error_verbosity = 3"   # log InnoDB recovery notes, not just warnings
SBW="$SB --mysql-db=lab_redo --tables=4 --table-size=200000 oltp_write_only"

for CAP in 104857600 1073741824; do
  MIB=$((CAP/1048576))
  step "innodb_redo_log_capacity = ${MIB} MiB  (SET PERSIST, survives the crash below)"
  mysql -e "SET PERSIST innodb_redo_log_capacity = $CAP"; sleep 10
  q "SELECT @@innodb_redo_log_capacity/1048576 AS redo_MiB; SHOW GLOBAL STATUS LIKE 'Innodb_redo_log_capacity_resized';"
  echo "sysbench oltp_write_only: $THREADS threads, ${DUR}s"
  $SBW --threads="$THREADS" --time="$DUR" --percentile=99 run | grep -E "transactions:|queries:|min:|avg:|max:|percentile:"

  echo; echo "crash under load at ${MIB} MiB:"
  $SBW --threads="$THREADS" --time=60 run >/dev/null 2>&1 &
  LOAD=$!; sleep 30
  crash_mysqld; kill $LOAD 2>/dev/null; wait $LOAD 2>/dev/null
  T0=$(date +%s.%N); restart_mysqld; T1=$(date +%s.%N)
  printf "restart + crash recovery until ready: %.1f s\n" "$(awk -v a="$T0" -v b="$T1" 'BEGIN{print b-a}')"
  grep -E "not shutdown normally|Starting to parse redo|redo log|Apply batch completed|Starting crash recovery|crash recovery finished" "$ERRLOG" | tail -6
done

step "Restore default (100 MiB)"
mysql -e "SET PERSIST innodb_redo_log_capacity = 104857600; RESET PERSIST log_error_verbosity; SET GLOBAL log_error_verbosity = 2;"
q "SELECT @@innodb_redo_log_capacity/1048576 AS redo_MiB"
