#!/usr/bin/env bash
# Installs or updates FreightOps on the server that already runs Caddy and OpenClaw. Safe to run again: data and
# login are kept.   sudo bash install.sh freightops.example.com
set -euo pipefail
DIR="${FREIGHTOPS_DIR:-/opt/freightops}"
REPO="${FREIGHTOPS_REPO:-https://github.com/neofinn/freight-broker}"
REF="${FREIGHTOPS_REF:-main}"
APP="$DIR/freightops"; ENV="$APP/.env"
die() { echo "Error: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run it as root"
DOMAIN="${1:-$(sed -n 's/^DOMAIN=//p' "$ENV" 2>/dev/null || true)}"
[[ "$DOMAIN" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || die "give the address, e.g. freightops.example.com"
for need in docker git curl openssl; do command -v "$need" >/dev/null || die "$need is missing on this server"; done

IP="$(curl -4fsS -m 10 https://api.ipify.org || true)"
DNS="$(getent ahostsv4 "$DOMAIN" | awk '{print $1; exit}' || true)"
[ -z "$IP" ] || [ "$DNS" = "$IP" ] || echo "NOTE: add a DNS A record for $DOMAIN pointing to $IP (now: ${DNS:-nothing}). HTTPS starts after that."

echo "==> Getting FreightOps ($REF)"
[ -d "$DIR/.git" ] || git clone -q --depth 1 --no-checkout "$REPO" "$DIR"
git -C "$DIR" fetch -q --depth 1 origin "$REF"
git -C "$DIR" checkout -q --force --detach FETCH_HEAD
[ -f "$APP/docker-compose.yml" ] || die "FreightOps is not in $REF"

touch "$ENV"; chmod 600 "$ENV"
sed -i '/^DOMAIN=/d;/^SALESBOT_PUBLIC_URL=/d' "$ENV"
printf 'DOMAIN=%s\nSALESBOT_PUBLIC_URL=https://%s\n' "$DOMAIN" "$DOMAIN" >> "$ENV"
grep -q '^SALESBOT_WEB_TOKEN=.' "$ENV" || printf 'SALESBOT_WEB_TOKEN=%s\n' "$(openssl rand -hex 24)" >> "$ENV"

echo "==> Starting FreightOps"
cd "$APP"
docker network inspect freightops >/dev/null 2>&1 || docker network create freightops >/dev/null
docker compose up -d --build --quiet-pull --wait
echo "==> Connecting OpenClaw"
bash deploy/openclaw.sh || echo "Continuing without OpenClaw. Web search is used until it is connected."
echo "==> Adding the address to Caddy"
bash deploy/caddy.sh || echo "HTTPS is not set up yet, see above."
printf '*/10 * * * * root cd %s/deploy && { bash openclaw.sh --relink; bash caddy.sh; } >/var/log/freightops.log 2>&1\n' "$APP" > /etc/cron.d/freightops

echo
echo "FreightOps: https://$DOMAIN"
echo "Sign in with this token (keep it private): $(sed -n 's/^SALESBOT_WEB_TOKEN=//p' "$ENV")"
echo "Update later by running this again."
