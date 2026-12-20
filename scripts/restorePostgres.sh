#!/usr/bin/env bash
# Prove a dump can be read by restoring it into a throwaway database, then drop that database.
# Replace the live database only with: RESTORE_CONFIRM=yes scripts/restorePostgres.sh --replace DUMP
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "usage: restorePostgres.sh DUMP" >&2
  echo "       RESTORE_CONFIRM=yes restorePostgres.sh --replace DUMP" >&2
  exit 2
fi

replace=0
if [[ "$1" == "--replace" ]]; then
  replace=1
  shift
fi

dump="${1:-}"
if [[ -z "$dump" || ! -f "$dump" ]]; then
  echo "dump file not found: ${dump:-<missing>}" >&2
  exit 2
fi

root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/deploy/.env"
compose=(docker compose -f "$root/deploy/docker-compose.yml")

if [[ -f "$env_file" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$env_file"
  set +a
fi

if [[ -z "${POSTGRES_PASSWORD:-}" ]]; then
  echo "POSTGRES_PASSWORD is missing from deploy/.env" >&2
  exit 1
fi

target="driftwatch_restore_check"
if ((replace == 1)); then
  if [[ "${RESTORE_CONFIRM:-}" != "yes" ]]; then
    echo "Refusing to replace the live database. Re-run with RESTORE_CONFIRM=yes." >&2
    exit 1
  fi
  target="driftwatch"
  "${compose[@]}" stop api worker poller
fi

cleanup() {
  "${compose[@]}" exec -T postgres rm -f /tmp/restore.dump >/dev/null 2>&1 || true
}
trap cleanup EXIT

"${compose[@]}" cp "$dump" postgres:/tmp/restore.dump

"${compose[@]}" exec -T postgres \
  psql --username=driftwatch --dbname=postgres --set ON_ERROR_STOP=1 \
  --command "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${target}' AND pid <> pg_backend_pid();" \
  >/dev/null || true

if ((replace == 0)); then
  "${compose[@]}" exec -T postgres \
    psql --username=driftwatch --dbname=postgres --set ON_ERROR_STOP=1 \
    --command "DROP DATABASE IF EXISTS ${target};" \
    --command "CREATE DATABASE ${target};"
fi

restore_args=(--no-owner --exit-on-error --dbname="$target" --username=driftwatch /tmp/restore.dump)
if ((replace == 1)); then
  restore_args=(--clean --if-exists "${restore_args[@]}")
fi

"${compose[@]}" exec -T -e "PGPASSWORD=${POSTGRES_PASSWORD}" postgres \
  pg_restore "${restore_args[@]}"

count="$("${compose[@]}" exec -T postgres \
  psql --username=driftwatch --dbname="$target" --tuples-only --no-align \
  --command "SELECT count(*) FROM api_provider;")"
count="${count//[[:space:]]/}"
echo "restored ${target}; api_provider rows: ${count}"

if ((replace == 0)); then
  "${compose[@]}" exec -T postgres \
    psql --username=driftwatch --dbname=postgres --set ON_ERROR_STOP=1 \
    --command "DROP DATABASE ${target};"
  echo "restore drill passed and the throwaway database was dropped"
else
  echo "live database replaced from $dump"
  echo "start the app again with: docker compose -f deploy/docker-compose.yml up -d"
fi
