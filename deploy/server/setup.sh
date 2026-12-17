#!/usr/bin/env bash
# Installs or updates DFW Municipal OPCC on the server, beside version 1. deploy/upload.sh runs it there; it can be run again.
#
#     cd ~/dfw-opcc/server && ./setup.sh <address of the page>
#
# What it changes:
#   ~/dfw-opcc                 package/ and server/ (sent by upload.sh), state/ (the answers of DeepSeek), secrets/ (filled by the
#                              owner: deepseek_api_key and access_code; nothing here prints or copies them)
#   the container dfw-opcc     built, tried with the known answer, and only then started in the place of the one that runs
#   version 1's Caddyfile      one more site between two marks; the file before it is kept as ~/dfw-opcc/Caddyfile.before
# Version 1's containers are not stopped, built or started again, and when version 1 does not answer afterwards, its Caddyfile goes
# back to what it was.
set -euo pipefail

SITE="${1:?usage: ./setup.sh <address of the page>}"
cd "$(dirname "${BASH_SOURCE[0]}")"
BASE="$(dirname "$PWD")"
CADDY=opcc-caddy-1
say() { printf '\n== %s\n' "$*"; }
die() { printf '\nSTOP: %s\n' "$*" >&2; exit 1; }
answers() { curl -fsS --max-time 15 -o /dev/null "https://$1/api/health" 2>/dev/null; }

# ---- before anything is changed
docker info >/dev/null 2>&1 || die "this user cannot use Docker"
CADDYFILE="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/etc/caddy/Caddyfile"}}{{.Source}}{{end}}{{end}}' "$CADDY" 2>/dev/null)" \
  || die "version 1's Caddy ($CADDY) is not here"
VERSION_1="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$CADDY" | sed -n 's/^SITE_HOST=//p')"
[ "$SITE" != "$VERSION_1" ] || die "$SITE is the address of version 1"
answers "$VERSION_1" || die "version 1 does not answer at the moment; nothing was changed"
for secret in deepseek_api_key access_code; do
  [ -s "$BASE/secrets/$secret" ] || die "the owner has not put secrets/$secret here yet"
done
[ "$(stat -c %u "$BASE/secrets/access_code")" = "$(id -u)" ] || die "run it as the user who owns ~/dfw-opcc/secrets"
[ "$(df --output=avail -k "$BASE" | tail -n 1)" -gt 6000000 ] || die "less than 6 GB of the disk are free"
[ "$(awk '/MemAvailable/{print $2}' /proc/meminfo)" -gt 3000000 ] || die "less than 3 GB of memory are free"

# ---- the page
mkdir -p "$BASE/state"
printf 'APP_USER=%s:%s\n' "$(id -u)" "$(id -g)" > .env
say "Building (some minutes the first time)"
docker compose build --quiet
say "The known answer, and one question to DeepSeek"
docker compose run --rm -T dfw-opcc python known_answer/check.py --ask \
  || die "the new page does not give the known answer; it was not started"
say "Starting"
docker compose up -d
ready=""
for _ in $(seq 60); do
  if docker exec dfw-opcc python -c "import json, urllib.request as u; raise SystemExit(not json.load(u.urlopen('http://127.0.0.1:7860/api/health', timeout=4))['ready'])" 2>/dev/null; then
    ready=1; break
  fi
  sleep 3
done
[ -n "$ready" ] || { docker compose logs --tail 40; die "the page did not load its tables"; }
docker image prune -f --filter "label=org.opencontainers.image.title=DFW Municipal OPCC" >/dev/null

# ---- its address: one more site in version 1's Caddy
# Caddy gets the new text through its own door and not from the file: a file that version 1 has sent since Caddy was started stands
# on the disk, where Caddy finds it after the next start, but the running container still sees the one before it.
load() { docker exec -i "$CADDY" sh -c 'cat > /tmp/Caddyfile.dfw && caddy '"$1"' --config /tmp/Caddyfile.dfw --adapter caddyfile' < "$2" 2>&1 | tail -n 3; }
{ sed '/^# BEGIN dfw-opcc/,/^# END dfw-opcc/d' "$CADDYFILE"; sed "s/^SITE /$SITE /" site.caddy; } > "$BASE/Caddyfile.new"
if ! cmp -s "$BASE/Caddyfile.new" "$CADDYFILE" || ! answers "$SITE"; then
  say "Adding $SITE to Caddy"
  load validate "$BASE/Caddyfile.new" || die "Caddy does not accept the new site; nothing of version 1 was changed"
  cp "$CADDYFILE" "$BASE/Caddyfile.before"
  cat "$BASE/Caddyfile.new" > "$CADDYFILE"
  load reload "$BASE/Caddyfile.new" || true
  well=""
  for _ in 1 2 3 4 5; do
    sleep 2
    if answers "$VERSION_1"; then well=1; break; fi
  done
  if [ -z "$well" ]; then
    cat "$BASE/Caddyfile.before" > "$CADDYFILE"
    load reload "$BASE/Caddyfile.before" || true
    die "version 1 did not answer with the new site; its Caddyfile is as it was before"
  fi
fi

say "Checking the address (a new certificate can take a minute)"
for _ in $(seq 24); do
  if answers "$SITE"; then
    answers "$VERSION_1" || die "version 1 does not answer"
    docker compose ps --format '{{.Name}}: {{.Status}}'
    printf '\nOK: https://%s is up, and version 1 (https://%s) as well\n' "$SITE" "$VERSION_1"
    exit 0
  fi
  sleep 5
done
docker logs --tail 20 "$CADDY" 2>&1 | grep -F "$SITE" | tail -n 5 || true
die "the page runs, but https://$SITE does not answer yet. Run this again in some minutes."
