#!/usr/bin/env bash
# Save the live Cloudflare DNS records somewhere that is not the origin.
# The file includes the origin address, so it stays in deploy/backups/ (gitignored)
# and is uploaded only when the backup script has an off-site bucket.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/deploy/.env"
backup_dir="${BACKUP_DIR:-$root/deploy/backups}"

if [[ -f "$env_file" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$env_file"
  set +a
fi

if [[ -z "${CLOUDFLARE_API_TOKEN:-}" || -z "${CLOUDFLARE_ZONE_ID:-}" ]]; then
  echo "DNS history was not saved. Set CLOUDFLARE_API_TOKEN and CLOUDFLARE_ZONE_ID." >&2
  exit 3
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required to export DNS records." >&2
  exit 1
fi

mkdir -p "$backup_dir"
umask 077
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
outfile="$backup_dir/dns-$stamp.json"

BACKUP_DIR="$backup_dir" DNS_OUTFILE="$outfile" python3 - <<'PY'
import json
import os
import sys
import urllib.request

token = os.environ["CLOUDFLARE_API_TOKEN"]
zone = os.environ["CLOUDFLARE_ZONE_ID"]
records = []
page = 1
while True:
    request = urllib.request.Request(
        f"https://api.cloudflare.com/client/v4/zones/{zone}/dns_records?per_page=100&page={page}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    if not payload.get("success"):
        raise SystemExit("Cloudflare refused the DNS export")
    batch = payload.get("result") or []
    records.extend(batch)
    total_pages = int((payload.get("result_info") or {}).get("total_pages") or 1)
    if page >= total_pages:
        break
    page += 1

destination = os.environ["DNS_OUTFILE"]
with open(destination, "w", encoding="utf-8") as handle:
    json.dump({"records": records}, handle, indent=2)
    handle.write("\n")
print(f"saved {len(records)} DNS records to {destination}", file=sys.stderr)
PY

chmod 600 "$outfile"
printf '%s\n' "$outfile"
