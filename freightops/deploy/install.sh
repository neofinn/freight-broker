#!/usr/bin/env bash
# Installs or updates FreightOps on the server that already runs Caddy and OpenClaw. Safe to run again: data and
# login are kept.   sudo bash install.sh freightops.example.com
set -euo pipefail
DIR="${FREIGHTOPS_DIR:-/opt/freightops}"
REPO="${FREIGHTOPS_REPO:-https://github.com/neofinn/freight-broker}"
REF="${FREIGHTOPS_REF:-main}"
APP="$DIR/freightops"; ENV="$APP/.env"
ST="${FREIGHTOPS_UPDATE_DIR:-/var/lib/freightops-update}"
BACKUPS="${FREIGHTOPS_BACKUPS:-/var/backups/freightops}"
UNITS="${FREIGHTOPS_UNITS:-/etc/systemd/system}"
die() { echo "Error: $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run it as root"
DOMAIN="${1:-$(sed -n 's/^DOMAIN=//p' "$ENV" 2>/dev/null || true)}"
[[ "$DOMAIN" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || die "give the address, e.g. freightops.example.com"
for need in docker git curl openssl; do command -v "$need" >/dev/null || die "$need is missing on this server"; done

mkdir -p "$ST/ask"; chmod 755 "$ST"
exec 9> "$ST/lock"
flock -n 9 || die "an install or update is already running"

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
[ -f "$ST/status.json" ] || echo '{}' > "$ST/status.json"   # its presence tells the app the updater is here
docker tag freightops:latest freightops:previous 2>/dev/null || true
docker compose build --quiet
if docker inspect freightops >/dev/null 2>&1; then
  echo "==> Backing up the data"   # stopped for a few seconds, so the copy is complete
  mkdir -p "$BACKUPS"; chmod 700 "$BACKUPS"
  FILE="$BACKUPS/freightops-$(date -u +%Y%m%d-%H%M%S).tar.gz"
  docker compose stop -t 20
  if ! docker cp freightops:/data - | (umask 077; gzip > "$FILE"); then
    rm -f "$FILE"; docker start freightops >/dev/null; die "the backup failed, so nothing was changed"
  fi
  find "$BACKUPS" -name 'freightops-*.tar.gz' | sort | head -n -7 | xargs -r rm -f --
fi
if ! docker compose up -d --no-build --wait; then
  docker compose logs --tail 40 || true
  if docker image inspect freightops:previous >/dev/null 2>&1; then
    docker tag freightops:previous freightops:latest
    docker compose up -d --no-build --wait || true
    die "the new version did not start, so the previous one was put back"
  fi
  die "FreightOps did not start"
fi
git -C "$DIR" rev-parse HEAD > "$ST/installed"
printf '%s\n' "$REF" > "$ST/ref"
echo "==> Connecting OpenClaw"
bash deploy/openclaw.sh || echo "Continuing without OpenClaw. Web search is used until it is connected."
echo "==> Adding the address to Caddy"
bash deploy/caddy.sh || echo "HTTPS is not set up yet, see above."
printf '*/10 * * * * root cd %s/deploy && { bash openclaw.sh --relink; bash caddy.sh; } >/var/log/freightops.log 2>&1\n' "$APP" > "${FREIGHTOPS_CRON:-/etc/cron.d/freightops}"

echo "==> Switching on updates from Settings"
cat > "$UNITS/freightops-update.service" <<UNIT
[Unit]
Description=FreightOps updater
After=docker.service network-online.target
[Service]
Type=oneshot
Environment=FREIGHTOPS_DIR=$DIR
ExecStart=/bin/bash $APP/deploy/updater.sh
UNIT
cat > "$UNITS/freightops-update.path" <<UNIT
[Unit]
Description=Update FreightOps when asked in Settings
[Path]
PathExists=$ST/ask/request
[Install]
WantedBy=multi-user.target
UNIT
cat > "$UNITS/freightops-update.timer" <<UNIT
[Unit]
Description=Update FreightOps every night
[Timer]
OnCalendar=*-*-* 03:40:00
RandomizedDelaySec=10m
Persistent=true
[Install]
WantedBy=timers.target
UNIT
{ systemctl daemon-reload && systemctl enable --now freightops-update.path freightops-update.timer; } >/dev/null 2>&1 ||
  echo "Could not switch on updates from Settings (systemd). Update by running this again."
[ -z "${FREIGHTOPS_UPDATE:-}" ] || exit 0
printf check > "$ST/ask/request"   # so Settings shows the version straight away

echo
echo "FreightOps: https://$DOMAIN"
echo "Sign in with this token (keep it private): $(sed -n 's/^SALESBOT_WEB_TOKEN=//p' "$ENV")"
echo "Update later in Settings, Update now, or by running this again."
