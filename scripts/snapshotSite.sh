#!/usr/bin/env bash
# Ask the Internet Archive to store a public copy of the site.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
env_file="$root/deploy/.env"

if [[ -f "$env_file" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$env_file"
  set +a
fi

url="${1:-${PUBLIC_URL:-}}"
if [[ -z "$url" && -n "${PUBLIC_DOMAIN:-}" ]]; then
  url="https://${PUBLIC_DOMAIN}"
fi

if [[ -z "$url" ]]; then
  echo "usage: snapshotSite.sh https://your-domain" >&2
  exit 2
fi

case "$url" in
  https://*) ;;
  *)
    echo "refusing to snapshot a non-https URL: $url" >&2
    exit 2
    ;;
esac

echo "asking the Internet Archive to save $url"
curl --fail --silent --show-error --location --max-time 120 \
  --output /dev/null \
  --write-out "archive status %{http_code}\n" \
  "https://web.archive.org/save/${url}"
