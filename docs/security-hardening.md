# Security & Privacy Hardening (host, Tailscale, apps)

Already handled in the repo (deployed via docs/upgrade-2026-11.md): every image
current; dockerproxy behind a GET-only allowlist on an internal network;
autoheal behind a restart-only proxy instead of the raw socket; FlareSolverr,
Vaultwarden and Backrest on their own networks; Backrest UI loopback-only;
Gluetun control server limited to the public-IP route; qBittorrent limited to
the downloads tree; mandatory MCP bearer token with validated container names;
Homepage host allowlist; IPv4-only port publishing; pids limits everywhere;
Grafana telemetry off; encrypted, delete-resistant offsite backups
(docs/backups.md); password-protected Vaultwarden dumps; patch alerts in
alert-check.py.
This guide covers what can't: host settings, the Tailscale admin console, and
settings that live inside each app's own database. Work top to bottom — the
order matters for SSH (don't lock yourself out) and for Tailscale Serve
(rename the machine *before* a certificate publishes its name).

Threat model this is tuned for: LAN-only, no port forwarding, remote access
only via Tailscale. The realistic risks are (1) one compromised device on the
LAN or tailnet reaching everything, (2) the single NVMe dying with no copy of
the data, (3) unpatched software, and (4) metadata leaking to third parties
(DNS queries to the ISP, telemetry, discovery servers, CT logs).

---

## 1. SSH: keys only

`scripts/harden-host.py` does the server side of sections 1–3. With no option it
only checks and changes nothing:

**[ RUN ON ]  [ home server ]  [ host ]  [ READ-ONLY ]**
```bash
cd ~/home-server && sudo python3 scripts/harden-host.py
```

First give the server your key, from the **laptop** (`100.82.82.78` is the
server's Tailscale IP, `192.168.0.117` also works at home):

**[ RUN ON ]  [ laptop ]  [ home server SSH ]  [ WRITES ]**
```bash
ssh-copy-id -i ~/.ssh/id_ed25519_personal.pub -o GSSAPIAuthentication=no wachacha@100.82.82.78
ssh -i ~/.ssh/id_ed25519_personal -o GSSAPIAuthentication=no -o PasswordAuthentication=no wachacha@100.82.82.78 true && echo KEY OK
```
Adds your key to the server, then tests it.

Once that prints `KEY OK`, turn passwords off **on the server**, and leave that
session open:

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
cd ~/home-server && sudo python3 scripts/harden-host.py --ssh
```
Turns off password logins for 10 minutes.

It refuses if no key login has worked in the last 24 hours. To make it
permanent, log in from a **new** laptop terminal, then run this on the server
before the 10 minutes are up:

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
cd ~/home-server && sudo python3 scripts/harden-host.py --ssh-keep
```
Keeps password logins off for good.

A password login must now be refused:

**[ RUN ON ]  [ laptop ]  [ host ]  [ READ-ONLY ]**
```bash
ssh -o PubkeyAuthentication=no -o GSSAPIAuthentication=no wachacha@100.82.82.78   # expect: Permission denied (publickey)
```

Rollback: `sudo python3 scripts/harden-host.py --ssh-undo`, or at the console
`sudo rm /etc/ssh/sshd_config.d/00-hardening.conf && sudo systemctl try-reload-or-restart ssh`.

## 2. OS patching

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
cd ~/home-server && sudo python3 scripts/harden-host.py --apply
```

It installs every pending update except Docker's, turns on daily automatic
security updates, upgrades Tailscale and keeps it off MagicDNS (section 3),
stops the media drive's USB port from sleeping (docs/media-drive.md step 5), and
closes `.env` and the TLS key to other users. It never reboots; it says when a
reboot is needed.

From then on Ubuntu security updates install daily on their own. Docker is
excluded because upgrading it restarts every container. Do that by hand when
nobody is using the server:

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
sudo apt update && sudo apt full-upgrade
```
Upgrades Docker too, which restarts every container once.

`scripts/alert-check.py` alerts when security updates are pending or a reboot
has been required for 3+ days.

## 3. Tailscale

`harden-host.py --apply` upgrades it and keeps the server off MagicDNS. The
server *is* the DNS server, and `tailscale up` has re-enabled MagicDNS here
twice, so change flags with `tailscale set` only. By hand:

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
sudo apt update && sudo apt install --only-upgrade tailscale
sudo tailscale set --accept-dns=false
resolvectl status | grep -E 'Current DNS|resolv.conf mode'   # must NOT list 100.100.100.100
```
Upgrades Tailscale and turns off its DNS on the server.

**Admin console** (login.tailscale.com/admin):
- *Settings → Device management → Device approval: on.* A stolen auth key or
  login can no longer add a device without you approving it.
- *Access controls:* replace the default allow-all policy with the one below
  **first** (it defines `tag:server`), then *Machines → server → ⋯ → Edit ACL
  tags → add `tag:server`*. Use the console for tagging, not
  `tailscale up --advertise-tags`, because `tailscale up` resets unspecified
  flags and has silently re-enabled `--accept-dns` here twice. Tagging the
  server:
  - takes it out of `autogroup:member`. Without that, the `autogroup:self`
    grant would let the server reach every one of your devices, so a
    compromised server could pivot into your laptop;
  - disables key expiry automatically. Tagged nodes don't expire, which
    fixes the 2026-09-07 outage for good.

  ```jsonc
  {
    "tagOwners": {"tag:server": ["autogroup:admin"]},
    "grants": [
      // your devices <-> each other
      {"src": ["autogroup:member"], "dst": ["autogroup:self"],     "ip": ["*"]},
      // your devices -> the server (nothing grants server -> you)
      {"src": ["autogroup:member"], "dst": ["tag:server"],         "ip": ["*"]},
      // exit node
      {"src": ["autogroup:member"], "dst": ["autogroup:internet"], "ip": ["*"]}
      // Only if the server advertises 192.168.0.0/24 (docs/go-time.md step 10)
      // and you need LAN devices remotely — list hosts, not the whole subnet:
      // {"src": ["autogroup:member"], "dst": ["192.168.0.1/32"], "ip": ["*"]}
    ],
    "ssh": [],
    "tests": [
      {"src": "you@example.com", "accept": ["tag:server:443", "tag:server:8092", "tag:server:80"]},
      {"src": "tag:server",      "deny":   ["<laptop-tailscale-ip>:22", "<phone-tailscale-ip>:22000"]}
    ]
  }
  ```
  Replace `you@example.com` and the IPs. The editor refuses to save if a test
  fails. Syncthing still works with this policy, because your devices dial the
  server (sync is two-way once connected). If you share the tailnet with
  anyone, narrow `autogroup:member` to your own login.
- *Optional — Tailnet Lock* (`tailscale lock init`, see Tailscale docs). This is
  what Headscale was on the roadmap for: with it, Tailscale's coordination
  server can't add a node to your tailnet even if it were compromised. It needs
  two signing devices (laptop + phone) and every new node must be signed.

**Exit node** (replaces the WireGuard/wg-easy plan — routes a device's traffic
through home when on untrusted Wi-Fi, no port forwarding):
```bash
sudo tailscale set --advertise-exit-node
```
Approve it in *Machines → server → Edit route settings → Use as exit node*,
then pick it on the phone/laptop when needed. Traffic leaves via your home
ISP. DNS does **not** automatically go through AdGuard: AdGuard listens only on
the LAN IP, and exit-node clients use the tailnet's DNS settings. To filter on
the road, use Tailscale's *DNS → Nameservers* (or your device's own DNS), then
verify from the phone on the exit node with `nslookup doubleclick.net`. A
blocked domain answers `0.0.0.0` when AdGuard handled it.

## 4. Vaultwarden over real HTTPS (Tailscale Serve)

The Bitwarden mobile apps reject the self-signed cert. Tailscale Serve gives a
Let's Encrypt cert for `<machine>.<tailnet>.ts.net`, no domain needed.

**Privacy first:** issuing that certificate writes the full hostname to the
public Certificate Transparency logs, permanently. The original machine name
`wachacha-server-dev` contained the server login. Rename first, from the server
(`tailscale set` keeps your other flags, unlike `tailscale up`):
```bash
sudo tailscale set --hostname=home
tailscale status --self --json | grep -m1 '"DNSName"'   # must show home.<tailnet>.ts.net.
```
(The console rename only sticks with *Auto-generate from OS hostname* unchecked.)
The Tailscale IP, Linux hostname and SSH are unchanged.

Then enable *HTTPS certificates* (leave **Tailscale Funnel unchecked**: it would
publish to the internet and grant Funnel to all members). If a
`tailscale serve` is still waiting for that page, Ctrl-C it first: it resumes
on its own the moment HTTPS is enabled, under whatever the name is then. The
certificate is issued on the first client connection. On the server:
```bash
sudo tailscale serve --bg --https=443 https+insecure://localhost:8092
tailscale serve status
```

`https+insecure` is fine here: the hop is localhost → container, and
Vaultwarden keeps its own self-signed TLS for LAN clients on :8092. Point the
mobile apps and browser extension at `https://home.<tailnet>.ts.net`
(done 2026-11-08: `https://home.tail454559.ts.net`, Let's Encrypt cert). Once
every client uses that URL, set `VAULTWARDEN_DOMAIN=https://home.<tailnet>.ts.net`
in `.env` and `docker compose up -d vaultwarden` — Vaultwarden needs DOMAIN to
match the URL for passkey/FIDO2 2FA and attachment links.

Serve is only reachable from the tailnet (Funnel stays off — check with
`tailscale funnel status`).

## 5. DNS privacy (AdGuard)

Today AdGuard uses one encrypted upstream, `dns10.quad9.net`. A plain IP such
as 1.1.1.1 would show your ISP every domain every device looks up. Add a second
encrypted one, so an outage at Quad9 doesn't stop DNS for the house. *AdGuard → Settings → DNS settings*:

- **Upstream DNS servers** (encrypted):
  ```
  https://dns.quad9.net/dns-query
  https://cloudflare-dns.com/dns-query
  ```
  Mode: *Load-balancing* or *Parallel requests*.
- **Bootstrap DNS**: `9.9.9.9` and `1.1.1.1` (used only to resolve the DoH hostnames).
- **Enable DNSSEC**: on.
- Leave *Disable resolving of IPv6 addresses* as it is.

**Containers:** set `CONTAINER_DNS=<SERVER_IP>` in `.env`, so the pinned
containers (the *arrs, Jellyfin, Syncthing, FlareSolverr, Seerr, Cleanuparr)
resolve through AdGuard and its encrypted upstreams. Otherwise their
indexer/metadata lookups go to Cloudflare in plaintext. `1.1.1.1` remains as
the second entry for availability; delete it from the stacks if you'd rather
lose DNS than fall back to plaintext.

Self-hosted Unbound (recursive) was on the roadmap; it removes the resolver
operator from the picture but sends every query to authoritative servers in
plaintext, i.e. back in view of the ISP. Encrypted upstream is the better
privacy trade for a home connection.

## 6. Syncthing privacy

*Syncthing is off since 2026-12-14. Do this only if you turn it back on.*

Syncthing announces your device ID and public IP to syncthing.net discovery
servers and may relay traffic through community relays. With Tailscale you
need neither. On **every** device (*Actions → Settings → Connections*):

- *Global Discovery*: off. *Enable Relaying*: off. *Enable NAT traversal*: off.
- Keep *Local Discovery* on (LAN).
- *Actions → Settings → General → Anonymous Usage Reporting*: disabled.

Then for each remote device (*Edit device → Advanced → Addresses*) replace
`dynamic` with its Tailscale address, e.g. `tcp://100.82.82.78:22000, dynamic`
on the phone/laptop entries for the server. Devices must have Tailscale up to
sync when away from home. This also ends the `relays.syncthing.net` retry loop.

**GUI password:** *Actions → Settings → GUI → GUI Authentication User/Password*
must be set — the Syncthing UI (via Caddy :8099) can add shares and read
every synced file.

## 7. App settings checklist (live in each app's database)

Authentication — every UI is reachable by any LAN/tailnet device:

| App | Setting |
|---|---|
| Sonarr / Radarr / Prowlarr | Settings → General → Authentication *Forms*, Authentication Required *Enabled* (not "Disabled for local addresses" — Docker traffic via Caddy counts as local) |
| Bazarr | Settings → General → Security → Authentication *Form* |
| qBittorrent | Web UI → keep *Bypass authentication for clients on localhost* (Gluetun port sync needs it); make sure *Bypass for clients in whitelisted IP subnets* is **off**, and *Enable reverse proxy support* is **off** (with it on, a container could send `X-Forwarded-For: 127.0.0.1` and possibly ride the localhost bypass). Never enable Gluetun's `HTTPPROXY`/`SHADOWSOCKS` while the localhost bypass is on |
| Calibre-Web | Try `admin` / `admin123`. If it logs in, change it now; it's the image default and never expires |
| Grafana | Try `admin` / `admin` and `admin` / `changeme` (old defaults). `GF_SECURITY_ADMIN_PASSWORD` only applies when the DB is first created, so a later `.env` change never rotated it. If either works: `docker compose exec grafana grafana cli admin reset-admin-password '<new>'` |
| Syncthing | GUI user/password (section 6) |
| AdGuard, Grafana, Kavita, Uptime Kuma, Home Assistant, Seerr, Cleanuparr, Backrest | have their own login — use unique passwords stored in Vaultwarden |
| MCP | `MCP_AUTH_TOKEN` in `.env` (stacks/mcp.yaml) — required; register clients with the Tailscale URL (`http://100.82.82.78:8105/mcp`) so the token isn't sent in cleartext over Wi-Fi |
| Backrest | treat its login as root: unique long password, never "Disable authentication"; reachable only via SSH tunnel / Tailscale Serve (stacks/backrest.yaml) |
| Homepage | optional login (`HOMEPAGE_AUTH_*` in `.env`). Recommended once you browse by the MagicDNS name: it also closes the unauthenticated `/api/services/proxy` widget endpoints that serve queue/torrent data |

Widget credentials — Homepage holds these, so give it the least it needs:

| App | Setting |
|---|---|
| Home Assistant | the tile reads `/api/template`, which Home Assistant allows only for administrators; a normal user's token gets 401. Create an admin user `homepage` just for this, log in as it, *Profile → Long-lived access tokens*, and put that token in `HOMEASSISTANT_API_KEY`. A separate user can be deleted without touching yours |
| Kavita | the tile's statistics need an admin too: a separate admin user for `KAVITA_USER`/`KAVITA_PASS` |
| AdGuard, qBittorrent, *arrs | can't scope keys. They're protected by dockerproxy no longer exposing container env to the `proxy` network |

File permissions on the server (setup.sh does this for new installs):
```bash
chmod 600 ~/home-server/.env ~/home-server/vaultwarden/ssl/key.pem
```

Telemetry — turn off where it exists:

| App | Setting |
|---|---|
| Sonarr / Radarr / Prowlarr | done in their stack files (`…__LOG__ANALYTICSENABLED`) |
| Bazarr | Settings → General → Analytics: off |
| Home Assistant | Settings → System → Analytics: everything off |
| Syncthing | Anonymous Usage Reporting: off (section 6) |
| Grafana | done in stacks/grafana.yaml (`GF_ANALYTICS_*`) |
| Kavita | Settings → Server → *Allow anonymous usage collection* (if present): off |

Fake releases. Public trackers serve malware dressed as episodes, e.g. a
`Show S01E10 ... -EZTV` torrent containing an `.exe` (one arrived from Nyaa via
RSS in Oct 2026; Sonarr refused to import it). Defence in layers:

| Where | Setting |
|---|---|
| Prowlarr | Keep only the indexers you use; where a definition offers a *trusted/VIP only* filter (Nyaa), turn it on |
| Sonarr / Radarr | Settings → Profiles → Delay Profiles: torrent delay ~120 min (fakes are often pulled within hours; that one was grabbed 15 min after upload) |
| Sonarr / Radarr | Quality profiles: TRaSH *LQ* and *LQ (Release Title)* formats at −10000, minimum custom format score ≥ 0; no format should reward a release by tens of thousands |
| Sonarr / Radarr | Settings → Media Management → *Import Extra Files*: only `srt,ass,ssa,sub,idx,nfo` |
| qBittorrent | Options → Downloads → *Excluded file names*: `*.exe` `*.scr` `*.bat` `*.cmd` `*.lnk` `*.vbs` `*.js` `*.ps1` `*.msi` `*.zipx` |
| Cleanuparr | Malware Blocker on for Sonarr and Radarr (removes + blocklists) |
| Host | `scripts/alert-check.py` alerts on any executable/script file under `downloads/`; Syncthing mounts only the synced media subfolders, never `downloads/` |

## 8. Verify

**[ RUN ON ]  [ home server ]  [ host ]  [ READ-ONLY ]**
```bash
cd ~/home-server
sudo python3 scripts/harden-host.py              # every line ✓ except what you chose to skip
python3 scripts/alert-check.py --print           # no problems
tailscale serve status                           # serve → :8092 only; no funnel
```
Then run `/security-audit` from the dev machine.
