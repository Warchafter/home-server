# Deployment Guide

## First-Time Setup

```bash
# 1. Clone the repo on your HP server
git clone https://github.com/Warchafter/home-server.git
cd home-server

# 2. Run the bootstrap script
bash scripts/setup.sh

# 3. Log out and back in (for Docker group permissions)
exit
# SSH back in, then:
cd home-server

# 4. Review and edit your config
nano .env

# 5. Start everything
docker compose up -d

# 6. IMPORTANT: Complete AdGuard setup wizard at http://SERVER_IP:3000
#    - Set an admin username and password
#    - Choose an encrypted upstream DNS (docs/security-hardening.md section 5)
#    After the wizard, access AdGuard normally at http://SERVER_IP:8091
```

## Common Operations

### Check status
```bash
docker compose ps
```

### View logs
```bash
# All services
docker compose logs -f

# Specific service
docker compose logs -f caddy
```

### Restart a single service
```bash
docker compose restart caddy
```

### Update after changing config files
```bash
# Pull latest config from git
git pull

# See what would be recreated, then recreate those by name
docker compose --dry-run up -d
docker compose up -d --no-deps <service> ...
# Gluetun always together with qBittorrent, which lives in its network:
docker compose up -d --force-recreate gluetun qbittorrent

# If you changed caddy/Caddyfile (not caddy.yaml), reload Caddy separately:
docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
```

### Update container images
```bash
# Since images are pinned to specific versions in the compose files,
# update the version tags in stacks/*.yaml first, then, one app at a time:
docker compose pull <service>
docker compose up -d --no-deps <service>
# Copy the app's volume first if the new version migrates its database
# (docs/upgrade-2026-12.md shows how, and how to go back).
```

### Stop everything
```bash
docker compose down
```

### Recreate all containers (keeps data)
```bash
docker compose down
docker compose up -d --force-recreate
```

**WARNING:** Never run `docker compose down -v` — the `-v` flag destroys all
persistent data (AdGuard config, Uptime Kuma monitors, Caddy certificates).

## Alerting

Uptime Kuma watches the HTTP services but needs a notification channel to be
useful: Settings > Notifications > add Telegram or Discord, then enable it on
every monitor. Both are outbound webhooks and work from a LAN-only server.

Disk space (root and the media drive), a missing media drive, crash loops, pending patches and suspicious files in `downloads/` are watched by `scripts/alert-check.py`, which runs
from cron on the host and does not depend on Prometheus (Prometheus is the
first thing a full disk kills). Set `ALERT_DISCORD_WEBHOOK` and/or the
`ALERT_TELEGRAM_*` values in `.env`, then:
```bash
python3 scripts/alert-check.py --test     # confirm delivery
python3 scripts/alert-check.py --print    # see what it would report right now
crontab -e                                 # add:
# */10 * * * * /usr/bin/python3 /home/wachacha/home-server/scripts/alert-check.py >> /var/tmp/alert-check.log 2>&1
```
It alerts once per new problem, reminds every 24 h while it persists, and
sends a resolved message when it clears.

## Backups

**Vaultwarden (automated):** The `vaultwarden-backup` container runs daily
at 2:00 AM, creating compressed SQLite backups in the `vaultwarden_backup`
volume and keeping the last 30 days. Check backup status:
```bash
docker compose logs vaultwarden-backup
```
Prove that the newest one restores (reads only; run it every few months):
```bash
sudo python3 scripts/vault-restore-test.py
```

**Everything else (automated): Backrest → Backblaze B2 and the media drive.**
Two encrypted daily snapshots of all Docker volumes, the repo + `.env`,
Syncthing data and the book library (not comics). `alert-check.py` sends a
Telegram message if either one stops running. Setup, excludes and restore
steps: `docs/backups.md`.

**Manual fallback** (e.g. before a risky upgrade):
- This Git repo (it's your entire server config)
- The `.env` file (not in git — copy it somewhere safe)
- `vaultwarden_data` and `vaultwarden_backup` first; then every other volume
  `docker volume ls` shows, except `prometheus_data` and `backrest_cache`
- Bind mount directories: `MEDIA_PATH` (media library), `SYNCTHING_DATA_PATH` (synced files)

To dump a volume to a tarball:
```bash
docker run --rm -v adguard_conf:/data -v $(pwd):/backup busybox \
  tar czf /backup/adguard_conf_backup.tar.gz -C /data .
```

## Diagnosing from a laptop (MCP server)

The `mcp` container exposes read-only tools at `http://SERVER_IP:8105/mcp`
for Claude Code or any MCP client, so most of what the runbooks below do by
hand can be read remotely first:

| Question | Tool |
|---|---|
| Is anything down, looping, full, hot, or complaining? | `health_summary` |
| What is in this container's log matching X since Y? | `service_logs_grep` |
| Is a container restart-looping? | `restart_events` |
| What is eating the disk, and is it hardlinked? | `media_usage`, `download_orphans` |
| What do Sonarr/Radarr/Prowlarr report (health, queue, missing)? | `arr_status` |
| Which torrents are errored/stalled; what are the seeding limits? | `qbittorrent_status` |
| Did Jellyfin's last scan work; are there phantom entries? | `jellyfin_status` |
| Is container DNS broken / did Tailscale take over host DNS? | `dns_check` |
| What do Docker images/volumes occupy? | `docker_disk_usage` |

A second container, `mcp-admin` (`http://SERVER_IP:8106/mcp`, its own
`MCP_ADMIN_TOKEN`), lets Claude Code change Sonarr/Radarr/Jellyfin settings:
custom-format scores, quality profiles, import-list settings, series/movie
monitoring, searches, list syncs, stuck queue entries, import settings, and
Jellyfin library monitoring, scans, transcoding and playback permissions.
It can't delete files or torrents, reach Docker or touch the disk. Dropping a
queue entry leaves the torrent in qBittorrent. Every change appears
as `CHANGE ...` in `docker logs mcp-admin` and on Telegram. Only the laptop
gets this token; Odysseus stays on the read-only server. See
`stacks/mcp-admin.yaml`.

After changing `mcp/*.py`: `docker compose build mcp mcp-admin && docker compose up -d --no-deps mcp mcp-admin`.
Run `python3 mcp/selftest.py` locally first; it exercises the pure helpers
without needing the server.

## Runbooks

### Disk full / Sonarr, Radarr, Prowlarr, Bazarr crash-looping

Signature: those four return 502 and sit in `health: starting` forever while
everything read-mostly stays up; Prometheus logs `write to WAL ... no space
left on device`; Grafana logs `database or disk is full`. `df` can read 97%
and still mean zero: ext4 reserves ~5% for root, and the containers run
unprivileged. Running SQLite apps survive a full disk and die at their NEXT
restart, so a deploy days later can look like the deploy broke them.

1. Find the space. Deleting in Sonarr/Radarr only removes the library hardlink;
   the qBittorrent copy keeps the bytes. Files with a single link under
   `downloads/complete` exist nowhere else:
   ```bash
   sudo find /srv/media/downloads/complete -type f -links 1 -size +100M -printf '%s\t%p\n' \
     | awk -F'\t' '{s+=$1; n++} END {printf "%d files, %.1f GB reclaimable\n", n, s/1e9}'
   ```
2. Reclaim it: delete those files, restart qBittorrent so it notices, then in
   its web UI filter **Errored**, select all, Remove.
   ```bash
   sudo find /srv/media/downloads/complete -type f -links 1 -size +100M -delete
   sudo find /srv/media/downloads/complete -mindepth 1 -type d -empty -delete
   docker compose restart qbittorrent
   ```
3. autoheal brings the four *arr containers back within ~2 minutes. Prometheus
   resumes on its own; restart it only if Grafana stays blank.

To stop this recurring: Cleanuparr removes downloads whose show or movie is no
longer in the library (`scripts/setup-apps.py`, then `--live`).

### Jellyfin: deleted shows linger, new shows never appear

Only on Jellyfin 10.11; fixed in 12.0, and this server runs 12.4. Removing an item can fail with
`UNIQUE constraint failed: UserData.ItemId, UserData.UserId, UserData.CustomDataKey`
and every library refresh aborts at that point. Check:
```bash
docker logs jellyfin --since 1h 2>&1 | grep -c 'UNIQUE constraint'
```
Fix with the bundled script (dry run first, then `--delete`):
```bash
docker compose stop jellyfin
sudo python3 scripts/jellyfin-prune-stale-userdata.py
sudo python3 scripts/jellyfin-prune-stale-userdata.py --delete
docker compose start jellyfin
# Jellyfin > Dashboard > Libraries > Scan All Libraries
```

### Containers can't resolve DNS (SERVFAIL from 127.0.0.11)

Signature: Syncthing logs `lookup relays.syncthing.net on 127.0.0.11:53: server
misbehaving`; Jellyfin and the *arrs log `Resource temporarily unavailable
(host:443)` (that is errno EAGAIN from getaddrinfo, a DNS failure, not a
connection failure). Cause so far has always been Tailscale putting
100.100.100.100 into the host's resolv.conf:
```bash
resolvectl status | head -5          # Global "Current DNS Server: 100.100.100.100" = regressed
sudo tailscale set --accept-dns=false
docker compose up -d                 # containers read DNS config at (re)create time
```
The outbound-calling stacks pin `dns:` to `CONTAINER_DNS` + 1.1.1.1 so this
can no longer reach them; the commands above are for the host itself.

