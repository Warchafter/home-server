#!/bin/bash
# upgrade-2026-12.sh — December 2026 upgrade, one app at a time.
# Run on the server after `git pull` and the image download; steps, checks and
# rollback are in docs/upgrade-2026-12.md. Safe to run again after a failure.
set -u
cd "$(dirname "$0")/.." || exit 1
COPIES=/srv/pre-upgrade-2026-12-21

stopped=        # the app that's stopped while its data is copied
keep_off=       # an app that may still be converting its database

# start <app>: recreate it and wait until it's healthy. A database conversion can
# take a while, so up to 45 minutes; one that keeps crashing fails right away.
start() {
  local i state restarts
  docker compose up -d --no-deps "$1" || return 1
  stopped= keep_off=$1
  for i in $(seq 270); do
    read -r state restarts < <(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}} {{.RestartCount}}' "$1")
    case "$state" in healthy|running) keep_off=; echo "✓ $1"; return 0 ;; esac
    if [ "${restarts:-0}" -ge 3 ]; then
      keep_off=
      echo "✗ $1 keeps crashing. Look at: docker logs $1 --tail 50"; return 1
    fi
    [ $((i % 30)) = 0 ] && echo "  $1 isn't ready after $((i / 6)) minutes, still waiting (docker logs $1 --tail 5)"
    sleep "${WAIT:-10}"
  done
  echo "✗ $1 is still not healthy. Look at: docker logs $1 --tail 50"; return 1
}
# upgrade <app> [<volume>...]: copy its volumes first; a copy is never overwritten
upgrade() {
  local app=$1; shift
  if [ $# -gt 0 ]; then stopped=$app; docker compose stop "$app" || return 1; fi
  for v in "$@"; do
    docker run --rm -v "$v":/v:ro -v "$COPIES":/b alpine sh -c \
      "chmod 700 /b; [ -e /b/$v.tgz ] || { tar czf /b/$v.part -C /v . && mv /b/$v.part /b/$v.tgz; }" ||
      { echo "✗ copying $v failed, $app not upgraded"; return 1; }
  done
  start "$app"
}
# AdGuard 1.x refuses to start on settings it doesn't accept: try them on a copy first
adguard_ok() {
  docker run --rm -v adguard_conf:/c:ro --entrypoint sh adguard/adguardhome:v1.0.3 -c \
    'cp /c/AdGuardHome.yaml /tmp/ && /opt/adguardhome/AdGuardHome --check-config -c /tmp/AdGuardHome.yaml -w /tmp'
}
run() {
  local app
  # With their data copied first, the most urgent one first
  upgrade homeassistant homeassistant_config &&
  upgrade prowlarr prowlarr_config &&
  upgrade radarr radarr_config &&
  upgrade kavita kavita_config &&
  upgrade bazarr bazarr_config &&
  upgrade cleanuparr cleanuparr_config &&
  upgrade seerr seerr_config &&
  upgrade uptime-kuma uptime_kuma_data &&
  upgrade storyteller storyteller_data &&
  upgrade grafana grafana_data || return 1
  # Reversible versions, and apps that only get new settings
  for app in prometheus node-exporter cadvisor homepage \
             sonarr qbittorrent vaultwarden vaultwarden-backup mcp mcp-admin; do
    start "$app" || return 1
  done
  # Diun last: it scans every image when it starts
  if ! adguard_ok; then
    echo "✗ AdGuard 1.x rejects the current settings (above); left on the old version"
    start diun; return 1
  fi
  upgrade adguard adguard_conf adguard_work && start diun
}

# Autoheal would restart an app in the middle of its database conversion.
finish() {
  local rc=$?
  trap '' INT TERM HUP
  if [ -n "$stopped" ]; then docker compose start "$stopped"; fi      # interrupted while copying
  if [ -n "$keep_off" ]; then
    echo "autoheal stays OFF so it can't restart $keep_off. Once that's sorted out:"
    echo "  docker compose up -d --no-deps autoheal-proxy autoheal"
  elif ! docker compose up -d --no-deps autoheal-proxy autoheal; then
    echo "✗ autoheal didn't start: docker compose up -d --no-deps autoheal-proxy autoheal"; rc=1
  fi
  python3 scripts/alert-check.py --mute 0
  if [ $rc = 0 ]; then echo "ALL DONE"; else echo "STOPPED. See above, and docs/upgrade-2026-12.md for rollback."; fi
  exit $rc
}
trap finish EXIT
trap 'exit 130' INT TERM HUP
python3 scripts/alert-check.py --mute 240
docker compose stop autoheal || exit 1
run
