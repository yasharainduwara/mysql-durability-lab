#!/usr/bin/env bash
# Run on SOURCE. Shows the install, both servers, replication health, and the k8s VMs they run on.
source "$(dirname "$0")/common.sh"
start_log exp0-baseline
banner "EXP 0 - Lab environment"
step "Binary install (tarball, not apt)"
ls -ld /usr/local/mysql; /usr/local/mysql/bin/mysqld --version
step "Service"
systemctl --no-pager status mysqld | head -4
step "Source (this server)"
q "SELECT @@hostname, @@version, @@server_id, @@gtid_mode, @@innodb_redo_log_capacity/1048576 AS redo_MiB, @@innodb_flush_log_at_trx_commit AS flush, @@sync_binlog"
step "Replica (remote)"
qrep "SELECT @@hostname, @@version, @@server_id, @@read_only"
mysql --defaults-file=$LABCNF -h "$REPLICA_IP" -e "SHOW REPLICA STATUS\G" | grep -E ' (Source_Host|Replica_IO_Running|Replica_SQL_Running|Seconds_Behind_Source):'
step "Kubernetes nodes these VMs belong to"
KUBECONFIG=/etc/kubernetes/admin.conf kubectl get nodes -o wide 2>/dev/null || echo "(kubectl not available for root on this node)"
