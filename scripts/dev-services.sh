#!/usr/bin/env bash
# Local services for the integration tests, without containers for the databases:
# PostgreSQL 16 (wal_level=logical) on 5432, MySQL 8 (binlog ROW, GTID) on 3306, Docker.
# Values follow docs/component-contract.md (user/password test/test).
#   scripts/dev-services.sh setup    install and configure on a new Ubuntu 24.04 machine (root)
#   scripts/dev-services.sh up       start what is not running (default)
#   scripts/dev-services.sh status
set -uo pipefail
PG_CONF=/etc/postgresql/16/main/conf.d/data-stack.conf
MYSQL_CONF=/etc/mysql/conf.d/zz-data-stack.cnf
DOCKER_LOG=/tmp/dockerd.log

status() {
  PGPASSWORD='test' psql -h localhost -U test -d postgres -tAc "select 'postgres ok, wal_level=' || current_setting('wal_level')" 2>/dev/null || echo "postgres DOWN"
  MYSQL_PWD='test' mysql -h127.0.0.1 -utest -Nse "select concat('mysql ok, binlog=', @@binlog_format, ' gtid=', @@gtid_mode)" 2>/dev/null || echo "mysql DOWN"
  timeout 10 docker info --format 'docker ok {{.ServerVersion}}' 2>/dev/null | grep "ok [0-9]" || echo "docker DOWN"
}

installed() { [[ -d /etc/postgresql/16 ]] && command -v mysqld >/dev/null; }
# 9>&-: a server that inherits the lock (see below) would hold it until it stops.
start_databases() {
  pg_ctlcluster 16 main start 2>/dev/null 9>&- || true
  mkdir -p /var/run/mysqld && chown mysql:mysql /var/run/mysqld 2>/dev/null
  service mysql start >/dev/null 2>&1 9>&- || true
}

docker_answers() { timeout 5 docker info >/dev/null 2>&1; }
start_docker() {
  docker_answers && return
  # A daemon that is still starting is waited for; only one that never answers is replaced.
  if pgrep -x dockerd >/dev/null; then
    for _ in $(seq 20); do docker_answers && return; sleep 1; done
    pkill -x dockerd; pkill -x containerd; sleep 2
  fi
  rm -f /var/run/docker.pid /var/run/docker/containerd/containerd.pid
  setsid nohup dockerd >"$DOCKER_LOG" 2>&1 9>&- &
  for _ in $(seq 30); do docker_answers && return; sleep 1; done
}

up() {
  if ! installed; then echo "PostgreSQL or MySQL is not installed: run $0 setup"; exit 1; fi
  start_databases
  start_docker
  status
}

setup() {
  set -e
  [[ "$(id -u)" == 0 ]] || { echo "setup installs packages: run it as root"; exit 1; }
  export DEBIAN_FRONTEND=noninteractive
  if ! installed; then
    apt-get update -qq
    apt-get install -y -qq postgresql-16 mysql-server >/dev/null
  fi
  mkdir -p "$(dirname "$PG_CONF")"
  printf '%s\n' "wal_level = logical" "max_replication_slots = 20" "max_wal_senders = 20" >"$PG_CONF"
  printf '%s\n' "[mysqld]" "server-id = 1" "log_bin = mysql-bin" "binlog_format = ROW" \
    "binlog_row_image = FULL" "gtid_mode = ON" "enforce_gtid_consistency = ON" "bind-address = 127.0.0.1" >"$MYSQL_CONF"
  chmod 644 "$PG_CONF" "$MYSQL_CONF" # MySQL ignores a world-writable file, with only a warning
  pg_ctlcluster 16 main stop 2>/dev/null || true
  service mysql stop >/dev/null 2>&1 || true
  start_databases
  local role
  role="$(su postgres -c "psql -qtAc \"SELECT 1 FROM pg_roles WHERE rolname='test'\"")"
  [[ "$role" == 1 ]] || su postgres -c "psql -qc \"CREATE ROLE test LOGIN SUPERUSER REPLICATION PASSWORD 'test'\""
  mysql -uroot -e "CREATE USER IF NOT EXISTS 'test'@'%' IDENTIFIED BY 'test'; GRANT ALL PRIVILEGES ON *.* TO 'test'@'%' WITH GRANT OPTION;"
  set +e
  if command -v dockerd >/dev/null; then start_docker; else echo "Docker is not installed: images and kind tests will not run"; fi
  local result
  result="$(status)"
  echo "$result"
  if [[ "$result" != *"wal_level=logical"* || "$result" != *"binlog=ROW gtid=ON"* ]]; then
    echo "setup FAILED: a database is down or did not take its settings"
    exit 1
  fi
}

# One at a time: two starts would delete each other's Docker socket.
lock() { exec 9>/tmp/data-stack-dev-services.lock; flock -w 120 9 || { echo "another $0 is still running"; exit 1; }; }
case ${1:-up} in
  setup) lock; setup ;;
  up) lock; up ;;
  status) status ;;
  *) echo "usage: $0 [setup|up|status]"; exit 2 ;;
esac
