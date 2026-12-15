#!/usr/bin/env bash
# Run on SOURCE. INSTANT ADD/DROP COLUMN is limited to 64 row versions per table.
# After that, a plain ADD COLUMN silently rebuilds the whole table.
source "$(dirname "$0")/common.sh"
start_log exp7-instant
banner "EXP 7 - \"Instant\" ADD COLUMN that rebuilds the table"
ensure_sbtest lab_inst 1 1000000
T=lab_inst.sbtest1
timed() {  # timed "<sql>" : run one statement, print mysql's output and the wall-clock time
  local t0 t1; t0=$(date +%s.%N)
  mysql -vv -e "$1" 2>&1 | grep -E "ALTER|Query OK|Records|ERROR"
  t1=$(date +%s.%N)
  printf '  -> elapsed: %.2f s\n' "$(awk -v a="$t0" -v b="$t1" 'BEGIN{print b-a}')"
}
rv() { mysql -N -e "SELECT TOTAL_ROW_VERSIONS FROM information_schema.INNODB_TABLES WHERE NAME='lab_inst/sbtest1'"; }

# reset from any previous run: drop probe columns, rebuild -> row versions back to 0
for c in $(mysql -N -e "SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='lab_inst' AND TABLE_NAME='sbtest1' AND COLUMN_NAME LIKE 'x_%'"); do
  mysql -e "ALTER TABLE $T DROP COLUMN $c"; done
[ "$(rv)" -gt 0 ] && mysql -e "ALTER TABLE $T FORCE"

step "Table size and row versions"
q "SELECT COUNT(*) AS row_count FROM $T; SELECT NAME, TOTAL_ROW_VERSIONS FROM information_schema.INNODB_TABLES WHERE NAME='lab_inst/sbtest1';"

step "ADD COLUMN on a fresh table (no ALGORITHM given)"
timed "ALTER TABLE $T ADD COLUMN x_first INT"
echo "TOTAL_ROW_VERSIONS = $(rv)"

step "INSTANT ADD/DROP until the 64 row-version limit"
while [ "$(rv)" -lt 64 ]; do
  if mysql -N -e "SHOW COLUMNS FROM $T LIKE 'x_toggle'" | grep -q x_toggle; then
    mysql -e "ALTER TABLE $T DROP COLUMN x_toggle, ALGORITHM=INSTANT"
  else
    mysql -e "ALTER TABLE $T ADD COLUMN x_toggle INT, ALGORITHM=INSTANT"
  fi
  v=$(rv); [ $((v % 8)) -eq 0 ] && echo "  TOTAL_ROW_VERSIONS = $v"
done

step "Explicit ALGORITHM=INSTANT is now refused"
timed "ALTER TABLE $T ADD COLUMN x_second INT, ALGORITHM=INSTANT"

step "Same ADD COLUMN without ALGORITHM - no error, no warning"
timed "ALTER TABLE $T ADD COLUMN x_second INT"
echo "TOTAL_ROW_VERSIONS = $(rv)   (back to 0 = the table was rebuilt)"
