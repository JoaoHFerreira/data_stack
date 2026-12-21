#!/usr/bin/env bash
# Start (or check) the local services the integration tests use, e.g. after a machine restart:
# PostgreSQL 16 (wal_level=logical) on 5432, MySQL 8 (binlog ROW, GTID) on 3306, Docker.
# Values follow docs/component-contract.md (user/password test/test).
#   scripts/dev-services.sh [up|status]
set -uo pipefail
status() {
  PGPASSWORD=test psql -h localhost -U test -d postgres -tAc "select 'postgres ok, wal_level=' || current_setting('wal_level')" 2>/dev/null || echo "postgres DOWN"
  mysql -h127.0.0.1 -utest -ptest -Nse "select concat('mysql ok, binlog=', @@binlog_format, ' gtid=', @@gtid_mode)" 2>/dev/null || echo "mysql DOWN"
  timeout 10 docker info --format 'docker ok {{.ServerVersion}}' 2>/dev/null || echo "docker DOWN"
}
up() {
  pg_ctlcluster 16 main start 2>/dev/null || true
  mkdir -p /var/run/mysqld && chown mysql:mysql /var/run/mysqld 2>/dev/null
  service mysql start >/dev/null 2>&1 || true
  if ! timeout 5 docker info >/dev/null 2>&1; then
    pkill -f dockerd 2>/dev/null; pkill -f containerd 2>/dev/null; sleep 1
    rm -f /var/run/docker.pid /var/run/docker/containerd/containerd.pid
    nohup dockerd >/tmp/dockerd.log 2>&1 &
    for _ in $(seq 30); do timeout 2 docker info >/dev/null 2>&1 && break; sleep 1; done
  fi
  status
}
case ${1:-up} in up) up ;; status) status ;; *) echo "usage: $0 [up|status]"; exit 2 ;; esac
