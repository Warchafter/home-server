# Home Server

Config-as-code for a personal home server running Docker Compose on an HP EliteDesk 705 G4 DM.

## Architecture

```
HP Desktop (Linux) — AMD Ryzen 5 PRO 2400G, Radeon Vega 11 iGPU
├── Tailscale (host-level VPN — not a container)
├── Docker Engine + Compose v2 (34 containers)
│   ├── Caddy            ─ reverse proxy (ports 80, 8090-8111 except 8092/8106)
│   ├── Docker Proxy     ─ read-only Docker API proxy (Homepage, MCP, Diun, Command Center)
│   ├── Autoheal         ─ restarts unhealthy containers (via restart-only proxy)
│   ├── Diun             ─ notifies on new image versions (never auto-updates)
│   ├── Backrest         ─ encrypted restic backups to Backblaze B2 (loopback + Tailscale Serve)
│   ├── AdGuard Home     ─ DNS + ad blocking (port 53)
│   ├── Uptime Kuma      ─ uptime monitoring (via Caddy :8090)
│   ├── Homepage         ─ dashboard (via Caddy :80)
│   ├── Command Center   ─ live topology / requests / event log (via Caddy :8110)
│   ├── Anime Recs       ─ seasonal anime picks from MyAnimeList, add to Sonarr (via Caddy :8111)
│   ├── Vaultwarden      ─ password manager (self-signed TLS :8092)
│   ├── Vaultwarden Bkup ─ automated encrypted backups
│   ├── Jellyfin         ─ media server (via Caddy :8093, VAAPI transcoding)
│   ├── Sonarr           ─ TV show management (via Caddy :8094)
│   ├── Radarr           ─ movie management (via Caddy :8095)
│   ├── Prowlarr         ─ indexer manager (via Caddy :8096)
│   ├── Bazarr           ─ subtitles (via Caddy :8104)
│   ├── FlareSolverr     ─ Cloudflare challenge solver for Prowlarr (internal)
│   ├── Seerr            ─ media request portal (via Caddy :8108)
│   ├── Cleanuparr       ─ stalled-download / seeding cleanup (via Caddy :8107)
│   ├── Storyteller      ─ read-along ebooks, EPUB + audiobook sync (via Caddy :8109)
│   ├── Gluetun          ─ VPN tunnel (ProtonVPN, for qBittorrent)
│   ├── qBittorrent      ─ download client (via Caddy :8097, VPN-routed)
│   ├── Home Assistant   ─ smart home automation (via Caddy :8098)
│   ├── Syncthing        ─ file sync (disabled)
│   ├── Grafana          ─ metrics dashboards (via Caddy :8100)
│   ├── Prometheus       ─ metrics collection (internal)
│   ├── Node Exporter    ─ host metrics (internal)
│   ├── cAdvisor         ─ container metrics (internal)
│   ├── Kavita           ─ comics/manga reader (via Caddy :8101)
│   ├── Calibre-Web      ─ ebook server (via Caddy :8102)
│   ├── Profilarr        ─ TRaSH profile sync (via Caddy :8103)
│   ├── MCP              ─ read-only AI tool server, bearer token (via Caddy :8105)
│   └── MCP admin        ─ scoped Sonarr/Radarr/Jellyfin writes, own token (via Caddy :8106)
```

## Quick Start

```bash
# 1. On the HP server, clone the repo:
git clone https://github.com/Warchafter/home-server.git
cd home-server

# 2. Run the bootstrap script (installs Docker, Tailscale, fixes DNS):
bash scripts/setup.sh

# 3. Log out and back in (or run: newgrp docker)

# 4. Review your config:
nano .env

# 5. Start everything:
# (setup.sh creates the shared networks; by hand:
#  docker network create proxy; docker network create monitoring
#  docker network create --internal dockerapi; docker network create scrapers
#  docker network create vault; docker network create backups)
docker compose up -d

# 6. FIRST RUN: Complete AdGuard setup wizard at http://SERVER_IP:3000
#    (Set admin password, pick an encrypted upstream: docs/security-hardening.md §5)
```

Then open `http://<SERVER_IP>` for the dashboard.

## Services

| Service | Access | Purpose |
|---------|--------|---------|
| Homepage | `http://SERVER_IP` | Dashboard — your landing page |
| Uptime Kuma | `http://SERVER_IP:8090` | Monitors uptime of all services |
| AdGuard Home | `http://SERVER_IP:8091` | DNS admin panel + ad blocking stats |
| AdGuard Setup | `http://SERVER_IP:3000` | One-time setup wizard (first run only) |
| AdGuard DNS | `SERVER_IP:53` | Network-wide ad blocking (point router here) |
| Vaultwarden | `https://<machine>.<tailnet>.ts.net` (Tailscale Serve); LAN fallback `https://SERVER_IP:8092`, self-signed | Password manager (use the first address in the Bitwarden apps) |
| Jellyfin | `http://SERVER_IP:8093` | Media server (movies, TV, music) |
| Sonarr | `http://SERVER_IP:8094` | TV show management & automation |
| Radarr | `http://SERVER_IP:8095` | Movie management & automation |
| Prowlarr | `http://SERVER_IP:8096` | Indexer manager for Sonarr/Radarr |
| qBittorrent | `http://SERVER_IP:8097` | Download client (VPN-routed via Gluetun) |
| Home Assistant | `http://SERVER_IP:8098` | Smart home automation |
| Syncthing | `http://SERVER_IP:8099` | File sync across devices (**disabled**; see stacks/syncthing.yaml) |
| Grafana | `http://SERVER_IP:8100` | Metrics dashboards (Prometheus + Grafana) |
| Kavita | `http://SERVER_IP:8101` | Comics, manga & book reader |
| Calibre-Web | `http://SERVER_IP:8102` | Ebook library server |
| Profilarr | `http://SERVER_IP:8103` | TRaSH profile sync for Sonarr/Radarr |
| Bazarr | `http://SERVER_IP:8104` | Automatic subtitle management |
| MCP | `http://SERVER_IP:8105/mcp` | Read-only AI tool server (Claude Code / Odysseus), bearer token |
| MCP admin | `http://SERVER_IP:8106/mcp` | Scoped Sonarr/Radarr/Jellyfin settings changes, Claude Code only; deletes no files or torrents; changes announced on Telegram |
| Backrest | `https://<machine>.<tailnet>.ts.net:8443` (Tailscale Serve) | Encrypted offsite backups (restic → Backblaze B2); UI is loopback-only |
| Cleanuparr | `http://SERVER_IP:8107` | Cleans stalled downloads, enforces seeding limits |
| Seerr | `http://SERVER_IP:8108` | Request movies/shows (Jellyfin login) |
| Storyteller | `http://SERVER_IP:8109` | Read-along ebooks: syncs EPUBs with audiobooks (CPU Whisper) |
| Command Center | `http://SERVER_IP:8110` | Live dashboard: traffic map, request tracker (`?view=requests` for phones), event log |
| Anime Recs | `http://SERVER_IP:8111` | Each season's anime ranked against your MyAnimeList; one-click add to Sonarr |
| Diun | — (notifications only) | New image version alerts to Discord/Telegram |
| Tailscale | Host-level | Secure remote access from anywhere via VPN |

## Project Structure

```
├── compose.yaml               # Root — includes all stacks
├── .env.example               # Environment variable template
├── stacks/                    # Per-service Docker Compose files
│   ├── caddy.yaml             # Phase 1
│   ├── dockerproxy.yaml
│   ├── adguard.yaml
│   ├── uptime-kuma.yaml
│   ├── homepage.yaml
│   ├── vaultwarden.yaml       # Phase 2
│   ├── vaultwarden-backup.yaml
│   ├── jellyfin.yaml
│   ├── sonarr.yaml
│   ├── radarr.yaml
│   ├── prowlarr.yaml
│   ├── gluetun.yaml
│   ├── qbittorrent.yaml
│   ├── homeassistant.yaml
│   ├── syncthing.yaml
│   ├── prometheus.yaml        # Phase 3
│   ├── grafana.yaml
│   ├── node-exporter.yaml
│   ├── cadvisor.yaml
│   ├── kavita.yaml
│   ├── calibre-web.yaml
│   ├── profilarr.yaml
│   ├── bazarr.yaml, flaresolverr.yaml, mcp.yaml
│   ├── autoheal.yaml          # + restart-only socket proxy
│   ├── diun.yaml              # Phase 4
│   ├── backrest.yaml
│   ├── seerr.yaml
│   ├── cleanuparr.yaml
│   ├── command-center.yaml
│   └── anime-recs.yaml
├── autoheal/haproxy.cfg       # Docker API allowlist for autoheal
├── diun/diun.yml              # Image update notifier config
├── host/                      # Host-level config (sshd drop-in, unattended-upgrades)
├── mcp/                       # Read-only MCP server source
├── command-center/            # Live dashboard source (DEMO=1 python app.py for UI work)
├── anime-recs/                # Seasonal anime recommender source (DEMO=1 python app.py)
├── caddy/
│   └── Caddyfile              # Reverse proxy rules
├── prometheus/
│   └── prometheus.yml         # Scrape targets configuration
├── grafana/provisioning/      # Auto-configured data sources
├── homepage/config/           # Dashboard configuration
├── scripts/
│   ├── setup.sh               # Bootstrap script for fresh server
│   ├── alert-check.py         # Host cron watchdog: disk, crash loops, backups, patches
│   ├── harden-host.py         # Host checks and fixes: updates, SSH, USB power, SSD alerts
│   ├── setup-apps.py          # Sets up Seerr and Cleanuparr through their APIs
│   ├── upgrade-2026-12.sh     # One app at a time, data copied first
│   ├── vault-restore-test.py  # Proves the newest Vaultwarden backup restores
│   ├── media-drive-format.sh
│   ├── smartd-alert.sh        # Drive warnings to Telegram
│   ├── health-report.py
│   └── jellyfin-prune-stale-userdata.py
└── docs/                      # Guides and reference
```

## Roadmap

- **Phase 1** (complete): Foundation — Caddy, AdGuard, Tailscale, Uptime Kuma, Homepage
- **Phase 2** (complete): Core services — Vaultwarden, Jellyfin, *arr stack, Home Assistant, Syncthing
- **Phase 3** (complete): Monitoring & reading — Prometheus/Grafana, Kavita, Calibre-Web, Profilarr
- **Phase 4** (in progress, Nov 2026): Resilience, security & privacy — see `docs/upgrade-2026-11.md`
  - Encrypted offsite backups (Backrest → B2) — `docs/backups.md`
  - Image update notifications (Diun; Watchtower was archived Dec 2025)
  - Download hygiene (Cleanuparr) and requests (Seerr, the Overseerr/Jellyseerr merger)
  - Autoheal behind a restart-only Docker API proxy; MCP bearer-token auth
  - Host & tailnet hardening — `docs/security-hardening.md`: key-only SSH,
    unattended security updates, Tailscale ACLs / device approval / key expiry,
    Vaultwarden on a real cert via Tailscale Serve, encrypted DNS upstreams,
    Syncthing without public discovery/relays, telemetry off
  - Tailscale exit node (replaces the WireGuard/wg-easy plan)
  - 10 TB media drive with a second, local backup copy — `docs/media-drive.md`
- **Next**
  - Immich (photos)
  - Pocket ID + Tinyauth (passkey SSO) once there is a domain with HTTPS
  - Public domain + Caddy TLS (`docs/adding-a-domain.md`), then ntfy if Discord/Telegram stop being enough
- **Only if needed:** Navidrome + Lidarr (music), Mosquitto + Zigbee2MQTT (after buying a coordinator),
  SearXNG, Bookshelf/LazyLibrarian (Readarr is retired), OpenCloud (file sharing beyond Syncthing)
- **Dropped:** Headscale (Tailnet Lock covers the trust concern), self-hosted Syncthing discovery/relays
  (Tailscale addresses instead), Forgejo TRaSH mirror, registry pull-through cache, Unbound
  (encrypted upstream DNS is the better privacy trade), WireGuard (exit node)
