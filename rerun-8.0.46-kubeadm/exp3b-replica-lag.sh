#!/usr/bin/env bash
# Run on REPLICA while exp3a is running on the source.
# Silently drops traffic from the source's port 3306 for ~50 s (a stalled network path).
# The SQL thread has applied everything it received, so Seconds_Behind_Source reports 0,
# while the heartbeat shows the replica falling further behind every second.
source "$(dirname "$0")/common.sh"
start_log exp3b-replica-lag
banner "EXP 3b - Seconds_Behind_Source vs real lag"
timedatectl | grep -E "System clock synchronized|NTP service"
q "SELECT @@replica_net_timeout AS replica_net_timeout_s"

row() {
  local st sbs io sql hb
  st=$(mysql -e "SHOW REPLICA STATUS\G")
  io=$(awk  '/ Replica_IO_Running:/{print $2}'   <<<"$st")
  sql=$(awk '/ Replica_SQL_Running:/{print $2}'  <<<"$st")
  sbs=$(awk '/ Seconds_Behind_Source:/{print $2}' <<<"$st")
  hb=$(mysql -N -e "SELECT ROUND(TIMESTAMPDIFF(MICROSECOND, ts, NOW(6))/1e6, 1) FROM lab.hb WHERE id=1")
  printf '%-10s %-6s %-6s %-22s %s\n' "$(date +%T)" "$io" "$sql" "$sbs" "$hb"
}
hdr() { printf '%-10s %-6s %-6s %-22s %s\n' time IO SQL Seconds_Behind_Source "heartbeat_age_s (real lag)"; }

cleanup() { iptables -D INPUT -p tcp -s "$SOURCE_IP" --sport 3306 -j DROP 2>/dev/null; }
trap cleanup EXIT

step "Healthy replication"
hdr; for _ in 1 2 3; do row; sleep 2; done

step "iptables -I INPUT -p tcp -s $SOURCE_IP --sport 3306 -j DROP   (stall the source->replica stream)"
iptables -I INPUT -p tcp -s "$SOURCE_IP" --sport 3306 -j DROP
hdr; for _ in $(seq 1 10); do sleep 5; row; done

step "Remove the rule - replica catches up"
cleanup
hdr; for _ in $(seq 1 6); do sleep 3; row; done
step "Final SHOW REPLICA STATUS"
mysql -e "SHOW REPLICA STATUS\G" | grep -E ' (Replica_IO_Running|Replica_SQL_Running|Seconds_Behind_Source|Last_IO_Error):'
