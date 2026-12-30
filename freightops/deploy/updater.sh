#!/usr/bin/env bash
# FreightOps's updater, run on the server by systemd (install.sh sets it up):
#   freightops-update.path    when someone presses "Update now" or "Check for updates" in Settings
#   freightops-update.timer   every night at 03:40, unless nightly updates are switched off
# The app and this script talk through files in /var/lib/freightops-update (the app sees it as /update):
#   ask/request, ask/auto   from the app, the only folder it may write to
#   status.json, installed, ref, last.log   from the server
set -uo pipefail
DIR="${FREIGHTOPS_DIR:-/opt/freightops}"
ST="${FREIGHTOPS_UPDATE_DIR:-/var/lib/freightops-update}"
MODE="$(head -c 20 "$ST/ask/request" 2>/dev/null | tr -dc a-z)"
rm -f "$ST/ask/request"
MODE="${MODE:-nightly}"
REF="$(cat "$ST/ref" 2>/dev/null || echo main)"
INSTALLED="$(cat "$ST/installed" 2>/dev/null || true)"
LATEST=""
status() {   # state, message (plain text, no quotes)
  printf '{"ref":"%s","installed":"%s","latest":"%s","state":"%s","message":"%s","at":"%s"}\n' \
    "$REF" "$INSTALLED" "$LATEST" "$1" "$2" "$(date -u +%FT%TZ)" > "$ST/status.json.tmp" && mv "$ST/status.json.tmp" "$ST/status.json"
}

if ! timeout 60 git -C "$DIR" fetch -q --depth 1 origin "$REF" 2>/dev/null; then
  status failed "Could not reach GitHub to look for a new version. Try again later."; exit 1
fi
LATEST="$(git -C "$DIR" rev-parse FETCH_HEAD)"
if [ "$MODE" = check ] || [ "$LATEST" = "$INSTALLED" ] ||
   { [ "$MODE" = nightly ] && [ "$(head -c 1 "$ST/ask/auto" 2>/dev/null)" = 0 ]; }; then
  status idle ""; exit 0
fi

status updating ""
umask 077
git -C "$DIR" show FETCH_HEAD:freightops/deploy/install.sh > "$ST/install.sh"   # the new version's own installer
if FREIGHTOPS_UPDATE=1 FREIGHTOPS_REF="$REF" bash "$ST/install.sh" > "$ST/last.log" 2>&1; then
  INSTALLED="$(cat "$ST/installed")"; status done ""
else
  status failed "The update did not finish, so the version you had was kept. Details are in $ST/last.log on the server."
fi
rm -f "$ST/install.sh"
