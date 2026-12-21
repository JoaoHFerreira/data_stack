#!/usr/bin/env bash
# Integration-test services of docs/component-contract.md (PostgreSQL 16 with logical
# decoding, MySQL 8.0 with ROW binlog + GTID, S3 via moto), the same in CI and locally.
#
# Usage:
#   ci/scripts/test-services.sh up   [--github-env] [SERVICE...]   start, wait, init, print env
#   ci/scripts/test-services.sh env  [--github-env] [SERVICE...]   print the TEST_* variables
#   ci/scripts/test-services.sh down                               stop and remove everything
#   ci/scripts/test-services.sh logs [SERVICE...]                  service logs (for debugging)
#   ci/scripts/test-services.sh ps                                 container status
#
# SERVICE: postgres | mysql | s3 (default: all). Space- or comma-separated.
# --github-env: also append the variables to $GITHUB_ENV (used by CI).
# Needs Docker with the compose plugin; bash 3.2+ (macOS default works).
#
# Environment: TEST_PG_PORT (5432), TEST_MYSQL_PORT (3306), TEST_S3_PORT (5000),
# TEST_SERVICES_PROJECT (compose project, default data-stack-test),
# TEST_SERVICES_TIMEOUT (seconds to wait for health, default 300),
# TEST_SERVICES_COMPOSE_FILE (default ci/services/compose.yaml).
#
# Example (local):
#   eval "$(ci/scripts/test-services.sh up postgres mysql | sed 's/^/export /')"
#   make -C processors/duckdb/bronze test-integration
#   ci/scripts/test-services.sh down
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="${TEST_SERVICES_COMPOSE_FILE:-${SCRIPT_DIR}/../services/compose.yaml}"
TIMEOUT="${TEST_SERVICES_TIMEOUT:-300}"
KNOWN_SERVICES=(postgres mysql s3)

die() {
  echo "test-services: $*" >&2
  exit 2
}

usage() {
  sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed -e '$d' -e 's/^# \{0,1\}//'
}

compose() {
  docker compose -f "${COMPOSE_FILE}" "$@"
}

# parse_services ARG... -> sets SERVICES (validated, deduplicated), default: all.
# (A global array, not stdout: `die` in a process substitution would not stop the script.)
SERVICES=()
parse_services() {
  local raw=() parts=() item known found seen
  SERVICES=()
  for item in "$@"; do
    IFS=', ' read -r -a parts <<<"${item}"
    raw+=(${parts[@]+"${parts[@]}"})
  done
  if [[ ${#raw[@]} -eq 0 ]]; then
    SERVICES=("${KNOWN_SERVICES[@]}")
    return
  fi
  for item in "${raw[@]}"; do
    [[ -z "${item}" ]] && continue
    found=0
    for known in "${KNOWN_SERVICES[@]}"; do
      [[ "${item}" == "${known}" ]] && found=1
    done
    [[ ${found} -eq 1 ]] || die "unknown service '${item}' (known: ${KNOWN_SERVICES[*]})"
    seen=0
    for known in ${SERVICES[@]+"${SERVICES[@]}"}; do
      [[ "${item}" == "${known}" ]] && seen=1
    done
    [[ ${seen} -eq 1 ]] || SERVICES+=("${item}")
  done
}

env_lines() {
  local service
  for service in "$@"; do
    case "${service}" in
      postgres)
        echo "TEST_PG_HOST=127.0.0.1"
        echo "TEST_PG_PORT=${TEST_PG_PORT:-5432}"
        echo "TEST_PG_USER=test"
        echo "TEST_PG_PASSWORD=test"
        ;;
      mysql)
        echo "TEST_MYSQL_HOST=127.0.0.1"
        echo "TEST_MYSQL_PORT=${TEST_MYSQL_PORT:-3306}"
        echo "TEST_MYSQL_USER=test"
        echo "TEST_MYSQL_PASSWORD=test"
        ;;
      s3)
        echo "TEST_S3_ENDPOINT=http://127.0.0.1:${TEST_S3_PORT:-5000}"
        echo "AWS_ACCESS_KEY_ID=test"
        echo "AWS_SECRET_ACCESS_KEY=test"
        echo "AWS_REGION=us-east-1"
        echo "AWS_DEFAULT_REGION=us-east-1"
        ;;
    esac
  done
}

emit_env() {
  local github_env="$1"
  shift
  local lines
  lines="$(env_lines "$@")"
  [[ -n "${lines}" ]] || return 0
  echo "${lines}"
  if [[ "${github_env}" == "1" ]]; then
    [[ -n "${GITHUB_ENV:-}" ]] || die "--github-env: GITHUB_ENV is not set"
    echo "${lines}" >>"${GITHUB_ENV}"
  fi
}

# retry N CMD...: run CMD until it succeeds, at most N times, 2 s apart.
retry() {
  local attempts="$1" n=1
  shift
  until "$@"; do
    if ((n >= attempts)); then
      return 1
    fi
    n=$((n + 1))
    sleep 2
  done
}

init_postgres() {
  local level
  level="$(compose exec -T postgres psql -U test -d test -tAc 'SHOW wal_level')"
  [[ "${level//[[:space:]]/}" == "logical" ]] || die "postgres: wal_level is '${level}', expected 'logical'"
  echo "test-services: postgres ready (wal_level=logical)" >&2
}

init_mysql() {
  retry 15 compose exec -T mysql mysql -uroot -proot --protocol=TCP -h 127.0.0.1 -e \
    "GRANT ALL PRIVILEGES ON *.* TO 'test'@'%' WITH GRANT OPTION; FLUSH PRIVILEGES;" \
    || die "mysql: could not grant privileges to test"
  local modes
  modes="$(compose exec -T mysql mysql -uroot -proot --protocol=TCP -h 127.0.0.1 -N -B -e \
    'SELECT @@gtid_mode, @@binlog_format, @@binlog_row_image, @@server_id')"
  [[ "$(echo "${modes}" | tr -s '[:space:]' ' ' | sed 's/ $//')" == "ON ROW FULL 1" ]] \
    || die "mysql: expected 'ON ROW FULL 1' for gtid_mode/binlog_format/binlog_row_image/server_id, got '${modes}'"
  echo "test-services: mysql ready (gtid_mode=ON, binlog_format=ROW, test has ALL PRIVILEGES)" >&2
}

cmd_up() {
  local github_env="$1"
  shift
  local services=() service
  parse_services "$@"
  services=("${SERVICES[@]}")
  echo "test-services: starting ${services[*]} (compose project ${TEST_SERVICES_PROJECT:-data-stack-test})" >&2
  if ! compose up --detach --wait --wait-timeout "${TIMEOUT}" "${services[@]}"; then
    compose ps --all >&2 || true
    compose logs --no-color --tail 100 "${services[@]}" >&2 || true
    die "services did not become healthy within ${TIMEOUT}s"
  fi
  for service in "${services[@]}"; do
    case "${service}" in
      postgres) init_postgres ;;
      mysql) init_mysql ;;
      s3) echo "test-services: s3 (moto) ready" >&2 ;;
    esac
  done
  emit_env "${github_env}" "${services[@]}"
}

main() {
  [[ $# -ge 1 ]] || {
    usage >&2
    exit 2
  }
  local command="$1"
  shift
  local github_env=0 args=()
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --github-env) github_env=1 ;;
      -h | --help)
        usage
        exit 0
        ;;
      -*) die "unknown option $1" ;;
      *) args+=("$1") ;;
    esac
    shift
  done
  case "${command}" in
    up) cmd_up "${github_env}" ${args[@]+"${args[@]}"} ;;
    env)
      parse_services ${args[@]+"${args[@]}"}
      emit_env "${github_env}" "${SERVICES[@]}"
      ;;
    down) compose down --volumes --remove-orphans --timeout 5 ;;
    logs) compose logs --no-color --timestamps ${args[@]+"${args[@]}"} ;;
    ps) compose ps --all ;;
    -h | --help | help) usage ;;
    *)
      usage >&2
      die "unknown command '${command}'"
      ;;
  esac
}

main "$@"
