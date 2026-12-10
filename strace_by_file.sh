#!/bin/bash
# Attribute every fsync/fdatasync issued by mysqld to the file it targeted (strace -y), during N commits.
# Usage: sudo ./strace_by_file.sh <trx_commit> <sync_binlog> <commits>
set -e
SOCK=/var/lib/mysql-lab/mysqld.sock; T=$1; B=$2; N=${3:-1000}
M="mysql --no-defaults -S $SOCK -uroot"
$M -e "SET GLOBAL innodb_flush_log_at_trx_commit=$T; SET GLOBAL sync_binlog=$B;
       CREATE DATABASE IF NOT EXISTS lab; CREATE TABLE IF NOT EXISTS lab.s (id INT AUTO_INCREMENT PRIMARY KEY, pad CHAR(100));"
sleep 2
PID=$(cat /var/lib/mysql-lab/mysqld.pid)
strace -f -y -e trace=fsync,fdatasync -p $PID -o /tmp/sy.$T.$B 2>/dev/null &
SP=$!; sleep 1
START=$(date +%s.%N)
for i in $(seq $N); do echo "INSERT INTO lab.s (pad) VALUES ('x');"; done | $M
END=$(date +%s.%N)
kill -INT $SP; wait $SP 2>/dev/null || true
printf "== innodb_flush_log_at_trx_commit=%s sync_binlog=%s  commits=%s  wall=%.2fs\n" $T $B $N $(echo "$END-$START"|bc)
grep -oE "(fsync|fdatasync)\([0-9]+<[^>]+>" /tmp/sy.$T.$B | sed -E 's/\([0-9]+</ /; s/>$//; s#/var/lib/mysql-lab/data/##; s/ib_redo[0-9]+/ib_redoN/; s/binlog\.[0-9]+/binlog.NNNNNN/' | sort | uniq -c | sort -rn
