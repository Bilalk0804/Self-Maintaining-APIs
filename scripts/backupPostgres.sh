#!/usr/bin/env bash
# Dump Postgres to a directory that is not the database volume, then copy that
# dump off the machine when R2/S3 is configured.
#
# Exit 0: dump and DNS history are stored off this server.
# Exit 3: a local dump exists, but off-site storage is not configured yet.
# Exit 1: the dump or a configured upload failed.
#
# Cron, from the clone on the server:
#   15 3 * * * /path/to/scripts/backupPostgres.sh >> /var/log/driftwatch-backup.log 2>&1
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/deploy/.env"
backup_dir="${BACKUP_DIR:-$root/deploy/backups}"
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

mkdir -p "$backup_dir"
umask 077
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
outfile="$backup_dir/driftwatch-$stamp.dump"
partial="${outfile}.partial"
trap 'rm -f "$partial"' EXIT

echo "writing $outfile"
"${compose[@]}" exec -T \
  -e "PGPASSWORD=${POSTGRES_PASSWORD}" \
  postgres \
  pg_dump --format=custom --no-owner --username=driftwatch --dbname=driftwatch \
  > "$partial"
mv "$partial" "$outfile"
chmod 600 "$outfile"
trap - EXIT

# Keep the three newest dumps, and drop anything else older than 14 days.
now="$(date -u +%s)"
index=0
while IFS= read -r path; do
  [[ -n "$path" ]] || continue
  index=$((index + 1))
  if ((index <= 3)); then
    continue
  fi
  modified="$(stat -c %Y "$path")"
  age="$((now - modified))"
  if ((age > 14 * 24 * 60 * 60)); then
    rm -f "$path"
  fi
done < <(find "$backup_dir" -maxdepth 1 -name 'driftwatch-*.dump' -printf '%T@ %p\n' | sort -nr | cut -d' ' -f2-)

dns_file=""
dns_status=0
if dns_file="$("$root/scripts/exportDns.sh")"; then
  dns_status=0
else
  dns_status=$?
  dns_file=""
fi
if ((dns_status == 1)); then
  exit 1
fi

offsite=0
if [[ -n "${BACKUP_S3_URI:-}" ]]; then
  if [[ -z "${AWS_ACCESS_KEY_ID:-}" || -z "${AWS_SECRET_ACCESS_KEY:-}" || -z "${AWS_ENDPOINT_URL:-}" ]]; then
    echo "BACKUP_S3_URI is set but the AWS access key, secret, or endpoint is missing." >&2
    exit 1
  fi
  if ! command -v aws >/dev/null 2>&1; then
    echo "aws cli is not installed, so the dump cannot leave this machine." >&2
    exit 1
  fi
  prefix="${BACKUP_S3_URI%/}"
  aws s3 cp "$outfile" "${prefix}/$(basename "$outfile")" \
    --endpoint-url "$AWS_ENDPOINT_URL" \
    --only-show-errors
  if [[ -n "$dns_file" ]]; then
    aws s3 cp "$dns_file" "${prefix}/dns/$(basename "$dns_file")" \
      --endpoint-url "$AWS_ENDPOINT_URL" \
      --only-show-errors
  fi
  offsite=1
fi

if [[ -n "${PUBLIC_DOMAIN:-}" ]]; then
  "$root/scripts/snapshotSite.sh" "https://${PUBLIC_DOMAIN}" || echo "site snapshot was not saved" >&2
fi

if ((offsite == 1 && dns_status == 0)); then
  echo "off-site backup stored"
  exit 0
fi

echo "Local dump: $outfile" >&2
if ((offsite == 0)); then
  echo "Set BACKUP_S3_URI so the dump is copied off this server." >&2
fi
if ((dns_status != 0)); then
  echo "Set CLOUDFLARE_API_TOKEN and CLOUDFLARE_ZONE_ID so DNS history is saved." >&2
fi
exit 3
