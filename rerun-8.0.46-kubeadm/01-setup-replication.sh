#!/usr/bin/env bash
# Run on the REPLICA (k8s-worker) after 00-install.sh has run on both nodes.
source "$(dirname "$0")/common.sh"
start_log 01-replication
banner "Configure GTID replication  $SOURCE_IP -> $(hostname)"
mysql -e "STOP REPLICA; RESET REPLICA ALL;" 2>/dev/null
mysql -e "CHANGE REPLICATION SOURCE TO
            SOURCE_HOST='$SOURCE_IP', SOURCE_PORT=3306,
            SOURCE_USER='repl', SOURCE_PASSWORD='$REPL_PW',
            SOURCE_AUTO_POSITION=1, GET_SOURCE_PUBLIC_KEY=1,
            SOURCE_CONNECT_RETRY=5;
          START REPLICA;"
sleep 5
step "SHOW REPLICA STATUS"
mysql -e "SHOW REPLICA STATUS\G" | grep -E ' (Source_Host|Replica_IO_Running|Replica_SQL_Running|Seconds_Behind_Source|Last_IO_Error|Last_SQL_Error|Executed_Gtid_Set|Auto_Position):'
step "Replicated objects arrived"
q "SELECT user, host FROM mysql.user WHERE user IN ('repl','lab'); SHOW DATABASES LIKE 'lab';"
