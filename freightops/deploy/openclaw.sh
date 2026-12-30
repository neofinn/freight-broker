#!/usr/bin/env bash
# Connects FreightOps to the OpenClaw container already on this server. Prints no secrets.
# The two talk over a private Docker network: OpenClaw refuses task requests that come through its public address.
#   openclaw.sh            connect, turning on OpenClaw's task endpoint if it is off
#   openclaw.sh --relink   only rejoin the network, for when OpenClaw's container was replaced
set -euo pipefail
cd "$(dirname "$0")/.."
KEY=gateway.http.endpoints.chatCompletions.enabled

CT="$(docker ps --format '{{.Names}} {{.Image}}' | awk '$2 ~ /openclaw/ {print $1; exit}')"
if [ -z "$CT" ] || [ "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$CT")" = host ]; then
  echo "No OpenClaw container to connect. Add its address and token in FreightOps, Connections."; exit 1
fi
if [ -z "$(docker inspect -f '{{with index .NetworkSettings.Networks "freightops"}}{{.NetworkID}}{{end}}' "$CT")" ]; then
  docker network connect --alias openclaw freightops "$CT"
fi
[ "${1:-}" != --relink ] || exit 0

if [ "$(docker exec "$CT" node dist/index.js config get "$KEY" 2>/dev/null | tail -1 | tr -d '[:space:]')" != true ]; then
  docker exec "$CT" node dist/index.js config set "$KEY" true >/dev/null || { echo "OpenClaw refused the setting $KEY."; exit 1; }
  echo "OpenClaw's task endpoint is on."
fi
TOKEN="$(docker exec "$CT" printenv OPENCLAW_GATEWAY_TOKEN || true)"
if [ -z "$TOKEN" ]; then   # `config get` hides secrets, so read the file
  TOKEN="$(docker exec "$CT" node -e '
    const file = process.env.OPENCLAW_CONFIG_PATH || process.env.HOME + "/.openclaw/openclaw.json";
    const token = JSON.parse(require("fs").readFileSync(file, "utf8")).gateway?.auth?.token;
    if (typeof token === "string" && !token.startsWith("$")) process.stdout.write(token);' 2>/dev/null || true)"
fi
[ -n "$TOKEN" ] || { echo "Could not read OpenClaw's token. Paste it in FreightOps, Connections, with the address http://openclaw:18789"; exit 1; }
sed -i '/^OPENCLAW_URL=/d;/^OPENCLAW_TOKEN=/d' .env
printf 'OPENCLAW_URL=http://openclaw:18789\nOPENCLAW_TOKEN=%s\n' "$TOKEN" >> .env
docker compose up -d --wait >/dev/null 2>&1

# An empty request costs nothing: 400 means the endpoint is on and the token is right.
for try in $(seq 1 40); do
  CODE="$(docker exec freightops python -c '
import httpx, os
try:
    print(httpx.post(os.environ["OPENCLAW_URL"] + "/v1/chat/completions", json={}, timeout=10,
                     headers={"Authorization": "Bearer " + os.environ["OPENCLAW_TOKEN"]}).status_code)
except httpx.HTTPError:
    print("nothing")')"
  [ "$CODE" = 400 ] && { echo "OpenClaw is connected."; exit 0; }
  [ "$try" != 10 ] || docker restart "$CT" >/dev/null   # older versions only read the setting at start
  sleep 2
done
echo "OpenClaw answered $CODE. Look at: docker logs $CT"; exit 1
