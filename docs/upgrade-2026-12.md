# December 2026 upgrade

New versions for the apps below, plus this month's config changes. Run it on
the server from `~/home-server`. Don't run a bare `docker compose up -d`.

| App | From → to | Can it go back? | Why |
|---|---|---|---|
| Home Assistant | 2026.11.0 → 2026.12.3 | with the copy | fixes a hole reachable before login |
| Prowlarr | 2.7.0 → 3.1.0 | with the copy | |
| Radarr | 6.4.4 → 7.0.3 | only with the copy | |
| Kavita | 0.9.1 → 0.9.2 | only with the copy | more than 30 security fixes |
| Bazarr | 1.6.2 → 1.6.3 | only with the copy | |
| Cleanuparr | 2.10.12 → 2.11.3 | only with the copy | needed for its dry run |
| Seerr | 3.5.1 → 3.5.2 | with the copy | three security fixes |
| Uptime Kuma, Storyteller, vault backup | small updates | yes | security fixes |
| Grafana, Prometheus, Node Exporter, cAdvisor, Homepage | small updates | yes | |
| Backrest | 1.14.1 → 1.15.1 | only with the copy | |
| qBittorrent | 5.3.0 → 5.3.1 | with the copy | memory-safety fixes in the part strangers can reach |
| AdGuard | 0.107.80 → 1.0.3 | only with the copy | one DNS query can crash the old version |
| Diun | 4.33.1 → 4.34.0 | yes | last: it scans every image when it starts |

Vaultwarden stays on 1.37.5: 1.38.0 was one day old and rewrites its login code.
Look again around 2026-12-28, or sooner if a Bitwarden app stops syncing.

## 1. Prepare

**[ RUN ON ]  [ home server ]  [ docker ]  [ WRITES ]**
```bash
cd ~/home-server && git pull
docker compose config --quiet && docker compose pull --ignore-buildable && docker compose build mcp mcp-admin
```
Downloads the new config and images, and builds the two MCP servers. Nothing
restarts yet.

## 2. Upgrade

Each app is stopped, its data copied to
`/srv/pre-upgrade-2026-12-21`, and started on the new version. It stops at the
first app that doesn't become healthy. Don't run it between 02:00 and 06:00,
when the nightly backup runs.

**[ RUN ON ]  [ home server ]  [ docker ]  [ WRITES ]**
```bash
bash scripts/upgrade-2026-12.sh
```
Upgrades the apps in the table and applies the changed limits and settings of
the others. Each app is down for a minute or so, and DNS for about 20 seconds.
Alerts are muted meanwhile and come back at the end, even after a failure.

If it stops half way, fix or roll back that app, then run the same
command again. Finished apps restart once more, and the first copies are kept.
The same goes for a dropped connection.

Backrest and AdGuard first check their current settings against the new version.
If one says no, it stays on the old version and the rest goes on.

All torrents are stopped before qBittorrent's upgrade, because of an open report
of files deleted by it. Afterwards the script compares them and starts the ones
that were running. If any lost data, all stay stopped and it lists them: roll
back, or accept it with `python3 scripts/qbit-hold.py resume --anyway`.

An app that is still converting its database gets up to 45 minutes. If the
script gives up on one after that, it leaves autoheal off so nothing restarts
it, and tells you how to turn autoheal back on.

## 3. Check

**[ RUN ON ]  [ home server ]  [ vaultwarden-backup ]  [ WRITES ]**
```bash
docker exec vaultwarden-backup bash /app/backup.sh
```
Makes one extra vault backup with the new version, so the test below checks that one.

**[ RUN ON ]  [ home server ]  [ docker ]  [ READ-ONLY ]**
```bash
docker compose --dry-run up -d 2>&1 | grep -iE 'recreate|create' || echo "nothing left to recreate"
docker compose ps --format 'table {{.Name}}\t{{.Status}}'
nslookup example.com "$(grep ^SERVER_IP= .env | cut -d= -f2)" | tail -2
sudo python3 scripts/vault-restore-test.py
```

Then, in the apps:

- **Radarr** refreshes every movie and downloads logos once; that's normal.
- **Bazarr**: check *Settings → Providers*; two were renamed and two removed.
  Leave "translation fallback" off: in this version it can delete subtitles.
- **Kavita**: leave it running for ten minutes; it converts covers in the
  background. Then 4 comic series and 2 book series, as before.
- **Storyteller**: covers show, and the phone app can still log in.
- **Backrest**: look at the next two nightly runs yourself. The "backups
  stopped" alert needs 30 hours after a restart before it can warn.
- **Cleanuparr**: leave the orphaned-files purge off in this version.
- **Home Assistant**: history still records. If the Homepage tile shows an
  error, see docs/security-hardening.md §7.

## 4. Set up Seerr and Cleanuparr

**[ RUN ON ]  [ home server ]  [ seerr · cleanuparr ]  [ WRITES ]**
```bash
python3 scripts/setup-apps.py
docker compose restart seerr && docker compose up -d --no-deps command-center
```
Asks for your Jellyfin admin login and your Cleanuparr login, connects both apps
to the rest, and saves their API keys in `.env`. Cleanuparr starts in dry run:
it removes nothing yet. The rules are at the top of the script.

A day later, `python3 scripts/setup-apps.py --report` lists what it would have
removed, and `--live` lets it act.

## Rolling one app back

Set its old version in `stacks/<app>.yaml`. If the table says "with the copy",
restore that too. The volume is emptied first: a newer database's leftover
`-wal` file would otherwise corrupt the older one.

**[ RUN ON ]  [ home server ]  [ docker ]  [ WRITES ]**
```bash
app=radarr volume=radarr_config
docker compose stop $app
docker run --rm -v $volume:/v -v /srv/pre-upgrade-2026-12-21:/b:ro alpine sh -c \
  "tar tzf /b/$volume.tgz >/dev/null && find /v -mindepth 1 -delete && tar xzf /b/$volume.tgz -C /v"
docker compose up -d --no-deps $app
```
Puts the app's data back to just before the upgrade; anything it did since is
lost. Before upgrading that app again later, rename its `.tgz` in
`/srv/pre-upgrade-2026-12-21`; the script never replaces a copy, so it would
keep the old one. AdGuard and Backrest have two volumes, so run the `docker run`
line for each. For qBittorrent use the version `5.3.0_v2.1.2-ls486`; plain
`5.3.0` is a newer build now. Setting
AdGuard's version back without its copy doesn't work. Diun also needs
`watchMode: all` changed back to `watchRepo: true` in `diun/diun.yml`, or the
old version won't start.

## A week later

Once `scripts/vault-restore-test.py` passes and the apps have run cleanly:

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
sudo rm -rf /srv/pre-upgrade-2026-11 /srv/pre-upgrade-2026-12 /srv/pre-upgrade-2026-12-21
```
Deletes the three folders of pre-upgrade copies. They hold passwords and keys.
