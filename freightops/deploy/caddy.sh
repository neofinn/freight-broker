#!/usr/bin/env bash
# Serves FreightOps through the Caddy already running on this server (in a container or on the host).
# Runs every 10 minutes too, because updating another app can replace the shared Caddyfile or its container.
# Your other sites are not changed: the Caddyfile is backed up, checked, and put back if Caddy refuses it.
set -euo pipefail
DOMAIN="$(sed -n 's/^DOMAIN=//p' "$(dirname "$0")/../.env")"
[ -n "$DOMAIN" ] || { echo "No DOMAIN in .env"; exit 1; }

UPSTREAM=127.0.0.1:8140
CT="$(docker ps --format '{{.Names}} {{.Image}}' | awk '$2 ~ /(^|\/)caddy(:|@|$)/ {print $1; exit}')"
mount() { docker inspect -f "{{range .Mounts}}{{if eq .Destination \"$1\"}}{{.Source}}{{end}}{{end}}" "$CT"; }
if [ -n "$CT" ]; then
  run() { docker exec "$CT" caddy "$@" --config /etc/caddy/Caddyfile --adapter caddyfile; }
  if [ "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$CT")" != host ]; then
    docker network connect freightops "$CT" 2>/dev/null || true
    UPSTREAM=freightops:8000
  fi
  FILE="$(mount /etc/caddy/Caddyfile)"
  if [ -z "$FILE" ]; then DIR="$(mount /etc/caddy)"; FILE="${DIR:+$DIR/Caddyfile}"; fi
elif command -v caddy >/dev/null; then
  run() { caddy "$@" --config /etc/caddy/Caddyfile --adapter caddyfile; }
  FILE=/etc/caddy/Caddyfile
fi
BLOCK="$(printf '# FreightOps (added by freightops/deploy/caddy.sh)\n%s {\n\tencode zstd gzip\n\treverse_proxy %s\n}' "$DOMAIN" "$UPSTREAM")"
if [ -z "${FILE:-}" ] || [ ! -f "$FILE" ]; then
  echo "No Caddyfile found. Add this to your web server yourself:"; echo "$BLOCK"; exit 1
fi
grep -qE "^[[:space:]]*(https://)?${DOMAIN//./\\.}([[:space:],{]|$)" "$FILE" && exit 0

BACKUP="$FILE.bak.freightops"
cp -p "$FILE" "$BACKUP"
printf '\n%s\n' "$BLOCK" >> "$FILE"   # appended in place, so a mounted file keeps its identity
if run validate >/dev/null 2>&1 && run reload >/dev/null 2>&1; then
  echo "Caddy now serves $DOMAIN (previous file: $BACKUP)"
else
  cat "$BACKUP" > "$FILE"
  run reload >/dev/null 2>&1 || true
  echo "Caddy refused the new site, so the old Caddyfile was put back."; exit 1
fi
