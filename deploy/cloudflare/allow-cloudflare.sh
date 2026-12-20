#!/usr/bin/env bash
# Allow SSH from anywhere, and allow 80/443 only from Cloudflare's current ranges.
# Other hosts never reach the origin, so the address is useless without Cloudflare.
#
# Preview:  ./deploy/cloudflare/allow-cloudflare.sh
# Install:  CONFIRM_SSH=yes sudo ./deploy/cloudflare/allow-cloudflare.sh --apply
# Keep a second SSH session open. If it dies, use the provider's web console.
set -euo pipefail

apply=0
if [[ "${1:-}" == "--apply" ]]; then
  apply=1
elif [[ -n "${1:-}" ]]; then
  echo "usage: allow-cloudflare.sh [--apply]" >&2
  exit 2
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

curl --fail --silent --show-error --max-time 30 https://www.cloudflare.com/ips-v4 -o "$tmp/v4"
curl --fail --silent --show-error --max-time 30 https://www.cloudflare.com/ips-v6 -o "$tmp/v6"

ranges=()
while IFS= read -r token || [[ -n "$token" ]]; do
  token="${token//$'\r'/}"
  token="${token#"${token%%[![:space:]]*}"}"
  token="${token%"${token##*[![:space:]]}"}"
  [[ -z "$token" ]] && continue
  if [[ ! "$token" =~ ^[0-9A-Fa-f:.]+/[0-9]{1,3}$ ]]; then
    echo "rejected range: $token" >&2
    exit 1
  fi
  ranges+=("$token")
done < <(cat "$tmp/v4" "$tmp/v6")

if ((${#ranges[@]} < 8)); then
  echo "Cloudflare published too few ranges (${#ranges[@]})" >&2
  exit 1
fi

echo "Cloudflare published ${#ranges[@]} ranges."

if ((apply == 0)); then
  echo "Re-run with --apply and CONFIRM_SSH=yes to install the ufw rules."
  exit 0
fi

if [[ "${CONFIRM_SSH:-}" != "yes" ]]; then
  echo "Open a second SSH session, then re-run with CONFIRM_SSH=yes --apply." >&2
  exit 1
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root to change ufw." >&2
  exit 1
fi

if ! command -v ufw >/dev/null 2>&1; then
  echo "ufw is not installed." >&2
  exit 1
fi

ufw allow 22/tcp comment "ssh"

while ufw status | grep -q 'cloudflare-'; do
  number="$(ufw status numbered | grep 'cloudflare-' | head -n 1 | sed -n 's/^\[ *\([0-9][0-9]*\)\].*/\1/p')"
  if [[ -z "$number" ]]; then
    break
  fi
  ufw --force delete "$number"
done

for range in "${ranges[@]}"; do
  ufw allow from "$range" to any port 80 proto tcp comment "cloudflare-http"
  ufw allow from "$range" to any port 443 proto tcp comment "cloudflare-https"
done

ufw deny 80/tcp comment "block-non-cloudflare-http"
ufw deny 443/tcp comment "block-non-cloudflare-https"
ufw --force enable
ufw status verbose
