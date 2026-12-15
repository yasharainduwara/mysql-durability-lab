#!/usr/bin/env bash
# Run on SOURCE first, leave it running, then start exp3b on the replica within ~20 s.
# Writes NOW(6) into lab.hb once per second for DURATION seconds.
source "$(dirname "$0")/common.sh"
DURATION=${DURATION:-240}
start_log exp3a-heartbeat
banner "EXP 3a - heartbeat writer on source (${DURATION}s)"
mysql -e "CREATE TABLE IF NOT EXISTS lab.hb (id INT PRIMARY KEY, ts DATETIME(6))"
timedatectl | grep -E "System clock synchronized|NTP service"
for i in $(seq 1 "$DURATION"); do
  echo "REPLACE INTO lab.hb VALUES (1, NOW(6));"
  [ $((i % 15)) -eq 0 ] && echo "SELECT NOW(6) AS source_now, ts AS heartbeat_written FROM lab.hb;" 
  sleep 1
done | mysql --table
echo "heartbeat writer finished"
