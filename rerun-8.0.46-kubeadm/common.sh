# Shared helpers. Sourced by every script.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/config.env"
export PATH=/usr/local/mysql/bin:$PATH
SOCK=/var/run/mysqld/mysqld.sock
ERRLOG=/var/log/mysql/error.log
LABCNF=/root/.my-lab.cnf

[ "$(id -u)" -eq 0 ] || { echo "Run as root:  sudo $0 $*"; exit 1; }
mkdir -p "$EVIDENCE_DIR"

start_log() {  # tee all output into the evidence folder
  LOG="$EVIDENCE_DIR/$1-$(date +%Y%m%d-%H%M%S).log"
  exec > >(tee -a "$LOG") 2>&1
}

banner() {
  echo
  echo "=================================================================="
  echo " $1"
  echo " host: $(hostname) ($(hostname -I | awk '{print $1}'))   user: ${SUDO_USER:-root}   $(date '+%Y-%m-%d %H:%M:%S %Z')"
  if command -v mysql >/dev/null 2>&1 && mysqladmin ping >/dev/null 2>&1; then
    mysql -N -e "SELECT CONCAT(' MySQL ', @@version, ' ', @@version_comment, '   server_id=', @@server_id)" 2>/dev/null
  fi
  echo "=================================================================="
}

step() { echo; echo "--- $* ---"; }

q()    { mysql --table -e "$1"; }                                            # local, root
qsrc() { mysql --defaults-file=$LABCNF -h "$SOURCE_IP"  --table -e "$1"; }
qrep() { mysql --defaults-file=$LABCNF -h "$REPLICA_IP" --table -e "$1"; }

wait_ready() {
  for _ in $(seq 1 1200); do
    mysqladmin --connect-timeout=2 ping >/dev/null 2>&1 && return 0
    sleep 0.5
  done
  echo "mysqld did not come up; check $ERRLOG"; return 1
}

crash_mysqld() {  # kill -9 the running server
  local pid; pid=$(systemctl show -p MainPID --value mysqld)
  echo "kill -9 $pid   (mysqld)"
  kill -9 "$pid"
  sleep 1
}

restart_mysqld() { systemctl reset-failed mysqld 2>/dev/null; systemctl start mysqld; wait_ready; }

SB="sysbench --db-driver=mysql --mysql-socket=$SOCK --mysql-user=root --mysql-password=$ROOT_PW"

ensure_sbtest() {  # ensure_sbtest <schema> <tables> <rows>
  mysql -e "CREATE DATABASE IF NOT EXISTS $1"
  if ! mysql -N -e "SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA='$1' AND TABLE_NAME='sbtest1'" | grep -q 1; then
    echo "(preparing $1: $2 table(s) x $3 rows - one-time setup)"
    $SB --mysql-db="$1" --tables="$2" --table-size="$3" oltp_common prepare >/dev/null
  fi
}
