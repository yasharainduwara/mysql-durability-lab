#!/usr/bin/env bash
# Install MySQL 8.0 from the official generic Linux binary tarball (no apt mysql-server).
# Usage:  sudo ./00-install.sh source     (on k8s-master)
#         sudo ./00-install.sh replica    (on k8s-worker)
source "$(dirname "$0")/common.sh"
ROLE=${1:-}
case "$ROLE" in source) SID=1; RO=OFF ;; replica) SID=2; RO=ON ;; *) echo "Usage: sudo $0 source|replica"; exit 1 ;; esac
set -e
start_log "00-install-$ROLE"
banner "Install MySQL $MYSQL_VERSION from binary tarball ($ROLE)"

if [ -d /var/lib/mysql/mysql ]; then
  echo "/var/lib/mysql is already initialised - refusing to overwrite. Remove it first if you want a clean install."; exit 1
fi

step "OS packages (runtime libs + sysbench)"
apt-get update -qq
LIBAIO=libaio1; apt-cache show libaio1t64 >/dev/null 2>&1 && LIBAIO=libaio1t64
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $LIBAIO libnuma1 libncurses6 xz-utils wget sysbench iptables >/dev/null
# Ubuntu 24.04 renamed libaio.so.1 -> libaio.so.1t64; the MySQL tarball still links against libaio.so.1
[ -e /usr/lib/x86_64-linux-gnu/libaio.so.1 ] || ln -s libaio.so.1t64 /usr/lib/x86_64-linux-gnu/libaio.so.1
echo "done"

step "Download official tarball"
TB=mysql-${MYSQL_VERSION}-linux-glibc2.28-x86_64.tar.xz
mkdir -p /opt/mysql-src && cd /opt/mysql-src
[ -f "$TB" ] || wget -q --show-progress "https://dev.mysql.com/get/Downloads/MySQL-8.0/$TB" \
              || wget -q --show-progress "https://cdn.mysql.com/archives/mysql-8.0/$TB"
ls -lh "$TB"; sha256sum "$TB"

step "Unpack to /usr/local/mysql"
[ -d "/usr/local/${TB%.tar.xz}" ] || tar -xJf "$TB" -C /usr/local
ln -sfn "/usr/local/${TB%.tar.xz}" /usr/local/mysql
ls -ld /usr/local/mysql
/usr/local/mysql/bin/mysqld --version

step "mysql user, directories, /etc/my.cnf"
getent group mysql >/dev/null || groupadd -r mysql
id mysql >/dev/null 2>&1 || useradd -r -g mysql -M -s /bin/false mysql
mkdir -p /var/lib/mysql /var/log/mysql /var/run/mysqld
chown mysql:mysql /var/lib/mysql /var/log/mysql /var/run/mysqld; chmod 750 /var/lib/mysql
cat > /etc/my.cnf <<CNF
[mysqld]
user                     = mysql
basedir                  = /usr/local/mysql
datadir                  = /var/lib/mysql
socket                   = $SOCK
pid-file                 = /var/run/mysqld/mysqld.pid
log-error                = $ERRLOG
port                     = 3306
bind-address             = 0.0.0.0
server-id                = $SID
log-bin                  = binlog
relay-log                = relay-bin
gtid-mode                = ON
enforce-gtid-consistency = ON
read-only                = $RO
innodb_buffer_pool_size  = 512M
innodb_redo_log_capacity = 104857600
max_connections          = 300

[client]
socket                   = $SOCK
CNF
cat /etc/my.cnf
echo 'export PATH=/usr/local/mysql/bin:$PATH' > /etc/profile.d/mysql.sh

step "Initialise data directory"
mysqld --defaults-file=/etc/my.cnf --initialize-insecure
tail -3 "$ERRLOG"

step "systemd unit"
cat > /etc/systemd/system/mysqld.service <<UNIT
[Unit]
Description=MySQL $MYSQL_VERSION (binary tarball install)
After=network-online.target

[Service]
User=mysql
Group=mysql
Type=simple
ExecStart=/usr/local/mysql/bin/mysqld --defaults-file=/etc/my.cnf
RuntimeDirectory=mysqld
RuntimeDirectoryPreserve=yes
LimitNOFILE=65535
Restart=no
TimeoutStartSec=900
TimeoutStopSec=900

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now mysqld
wait_ready

step "Root password + client config"
mysql -uroot -e "ALTER USER 'root'@'localhost' IDENTIFIED BY '$ROOT_PW'"
printf '[client]\nuser=root\npassword="%s"\nsocket=%s\n' "$ROOT_PW" "$SOCK" > /root/.my.cnf
printf '[client]\nuser=lab\npassword="%s"\n' "$LAB_PW" > $LABCNF
chmod 600 /root/.my.cnf $LABCNF

if [ "$ROLE" = source ]; then
  step "Replication + lab users, lab schema"
  mysql -e "CREATE USER 'repl'@'%' IDENTIFIED BY '$REPL_PW'; GRANT REPLICATION SLAVE ON *.* TO 'repl'@'%';
            CREATE USER 'lab'@'%'  IDENTIFIED BY '$LAB_PW';  GRANT ALL ON *.* TO 'lab'@'%';
            CREATE DATABASE IF NOT EXISTS lab;"
fi

step "Result"
systemctl --no-pager status mysqld | head -4
q "SELECT @@hostname, @@version, @@server_id, @@gtid_mode, @@read_only, @@datadir"
echo; echo "Install finished. Log: $LOG"
