#!/bin/sh
# Refresh Cloudflare's published ranges on every start, then trust only those
# ranges when reading the visitor address. A failed download refuses to start
# rather than treating every connecting address as a visitor.
set -eu

fetch() {
  wget -qO- --timeout=30 "$1"
}

v4="$(fetch https://www.cloudflare.com/ips-v4)" || {
  echo "could not download Cloudflare IPv4 ranges" >&2
  exit 1
}
v6="$(fetch https://www.cloudflare.com/ips-v6)" || {
  echo "could not download Cloudflare IPv6 ranges" >&2
  exit 1
}

ranges=""
count=0
old_ifs=$IFS
IFS='
'
for token in $v4 $v6; do
  token=$(printf '%s' "$token" | tr -d '[:space:]')
  if [ -z "$token" ]; then
    continue
  fi
  printf '%s' "$token" | grep -Eq '^[0-9A-Fa-f:.]+/[0-9]{1,3}$' || {
    echo "rejected Cloudflare range: $token" >&2
    exit 1
  }
  ranges="$ranges $token"
  count=$((count + 1))
done
IFS=$old_ifs

if [ "$count" -lt 8 ]; then
  echo "Cloudflare published too few ranges ($count)" >&2
  exit 1
fi

printf 'trusted_proxies static%s\n' "$ranges" > /tmp/cloudflare.caddy
exec caddy "$@"
