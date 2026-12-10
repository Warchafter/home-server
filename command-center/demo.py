"""Synthetic data for working on the UI away from the server: `DEMO=1 python app.py`.

Fills State with the same shapes the real pollers produce (Docker list,
Prometheus rates, qBittorrent torrents, Sonarr/Radarr queue + history, Seerr
requests) and moves them over time, so journeys.py and the frontend run
exactly as in production. Not copied into the image.
"""

import asyncio
import math
import random
import time
from datetime import datetime, timezone

NAMES = [
    "adguard", "autoheal", "autoheal-proxy", "backrest", "bazarr", "caddy", "cadvisor", "calibre-web", "cleanuparr",
    "command-center", "diun", "dockerproxy", "flaresolverr", "gluetun", "grafana", "homeassistant", "homepage", "jellyfin",
    "kavita", "mcp", "node-exporter", "profilarr", "prometheus", "prowlarr", "qbittorrent", "radarr", "seerr", "sonarr",
    "storyteller", "syncthing", "uptime-kuma", "vaultwarden", "vaultwarden-backup",
]
NO_HEALTHCHECK = {"vaultwarden-backup"}
BASE = {  # typical bytes/s rx, tx
    "caddy": (4e3, 2e4), "adguard": (3e3, 3e3), "jellyfin": (2e3, 1e3), "sonarr": (6e3, 2e3), "radarr": (3e3, 1e3),
    "prowlarr": (8e3, 2e3), "flaresolverr": (2e3, 1e3), "prometheus": (2.5e4, 2e3), "cadvisor": (1e3, 2e4),
    "node-exporter": (500, 8e3), "grafana": (2e3, 1e3), "homepage": (3e3, 2e3), "dockerproxy": (1e3, 4e3),
    "mcp": (500, 300), "command-center": (6e3, 4e3), "seerr": (1e3, 500), "syncthing": (2e3, 2e3), "homeassistant": (4e3, 3e3),
    "uptime-kuma": (2e3, 2e3), "bazarr": (1e3, 500), "cleanuparr": (800, 400), "diun": (100, 50), "autoheal": (300, 100),
}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _series(sid, title, year=None):
    return {"id": sid, "title": title, "year": year}


def _queue_tv(qid, sid, title, season, ep, size, left, dl_id, state="downloading"):
    return {"id": qid, "seriesId": sid, "series": _series(sid, title), "episode": {"seasonNumber": season, "episodeNumber": ep},
            "size": size, "sizeleft": left, "status": "downloading", "trackedDownloadStatus": "ok",
            "trackedDownloadState": state, "downloadId": dl_id}


def _queue_movie(qid, mid, title, year, size, left, dl_id, state="downloading"):
    return {"id": qid, "movieId": mid, "movie": {"id": mid, "title": title, "year": year}, "size": size, "sizeleft": left,
            "status": "downloading", "trackedDownloadStatus": "ok", "trackedDownloadState": state, "downloadId": dl_id}


class Demo:
    def __init__(self, st) -> None:
        self.st = st
        self.t0 = time.time()
        GB = 1024 ** 3
        self.torrents = {
            "aa01": {"name": "Peaky.Blinders.S06E04.1080p.WEB-DL", "size": 2.8 * GB, "progress": 0.62, "rate": 3.6e6, "state": "downloading"},
            "aa02": {"name": "Peaky.Blinders.S06E05.1080p.WEB-DL", "size": 2.6 * GB, "progress": 0.31, "rate": 2.1e6, "state": "downloading"},
            "bb01": {"name": "Better.Call.Saul.S03E10.1080p.NF.WEB-DL", "size": 1.3 * GB, "progress": 0.0, "rate": 0, "state": "stalledDL"},
            "cc01": {"name": "Dune.Part.Two.2024.2160p.WEB-DL", "size": 18 * GB, "progress": 0.12, "rate": 9.5e6, "state": "downloading"},
            "dd01": {"name": "Arcane.S02E03.1080p.WEB", "size": 1.9 * GB, "progress": 1.0, "rate": 0, "state": "uploading"},
        }
        now = time.time()
        self.history = {
            "sonarr": [
                {"id": 1, "eventType": "downloadFolderImported", "date": iso(now - 3 * 3600), "seriesId": 7, "series": _series(7, "Arcane"), "episode": {"seasonNumber": 2, "episodeNumber": e}}
                for e in (1, 2)
            ] + [
                {"id": 3, "eventType": "downloadFolderImported", "date": iso(now - 20 * 3600), "seriesId": 9, "series": _series(9, "Shōgun"), "episode": {"seasonNumber": 1, "episodeNumber": e}}
                for e in range(1, 11)
            ],
            "radarr": [
                {"id": 2, "eventType": "downloadFolderImported", "date": iso(now - 7 * 3600), "movieId": 31, "movie": {"id": 31, "title": "Past Lives", "year": 2023}},
            ],
        }
        self.requests = [
            {"id": 41, "type": "tv", "status": 1, "createdAt": iso(now - 1800), "requestedBy": {"displayName": "Maria"},
             "media": {"tmdbId": 95396, "status": 2, "externalServiceId": None}, "seasons": [{"seasonNumber": 1}, {"seasonNumber": 2}]},
            {"id": 40, "type": "movie", "status": 2, "createdAt": iso(now - 5400), "requestedBy": {"displayName": "Maria"},
             "media": {"tmdbId": 872585, "status": 3, "externalServiceId": None}},
            {"id": 39, "type": "tv", "status": 2, "createdAt": iso(now - 86400), "requestedBy": {"displayName": "Maria"},
             "media": {"tmdbId": 60574, "status": 3, "externalServiceId": 3}, "seasons": [{"seasonNumber": 6}]},
        ]
        st.seerr_titles = {("tv", 95396): {"title": "Severance", "year": "2022"}, ("movie", 872585): {"title": "Oppenheimer", "year": "2023"}}
        self.unhealthy_until = 0.0
        self.sick = None

    def tick(self, dt: float) -> None:
        st, now = self.st, time.time()
        phase = (now - self.t0)
        # torrents progress
        for h, t in self.torrents.items():
            if t["state"] == "downloading":
                wobble = 0.6 + 0.4 * math.sin(phase / 7 + hash(h) % 10)
                t["dl"] = t["rate"] * wobble
                t["progress"] = min(1.0, t["progress"] + t["dl"] * dt / t["size"])
                if t["progress"] >= 1:
                    t["state"] = "uploading"
                    st.emit("qbit", "ok", f"finished downloading {t['name']}")
            else:
                t["dl"] = 0
        st.qbit = {
            "torrents": {h: {"name": t["name"], "state": t["state"], "progress": t["progress"], "size": t["size"], "dlspeed": t["dl"],
                             "upspeed": 0, "eta": int((1 - t["progress"]) * t["size"] / t["dl"]) if t["dl"] else 8640000}
                         for h, t in self.torrents.items()},
            "dl": sum(t["dl"] for t in self.torrents.values()),
            "up": 2.3e4,
            "connection": "connected",
        }
        tdl = self.torrents
        st.queue = {
            "sonarr": [
                _queue_tv(1, 3, "Peaky Blinders", 6, 4, tdl["aa01"]["size"], 0, "AA01"),
                _queue_tv(2, 3, "Peaky Blinders", 6, 5, tdl["aa02"]["size"], 0, "AA02"),
                _queue_tv(3, 5, "Better Call Saul", 3, 10, tdl["bb01"]["size"], 0, "BB01"),
                _queue_tv(4, 7, "Arcane", 2, 3, tdl["dd01"]["size"], 0, "DD01", state="importPending"),
            ],
            "radarr": [_queue_movie(5, 12, "Dune: Part Two", 2024, tdl["cc01"]["size"], 0, "CC01")],
        }
        st.history = self.history
        st.requests = self.requests

        # containers + metrics
        if self.sick and now > self.unhealthy_until:
            st.emit("docker", "ok", f"{self.sick} recovered: healthy again")
            self.sick = None
        st.containers = {
            n: {"name": n, "state": "running", "image": f"demo/{n}:1.0",
                "health": None if n in NO_HEALTHCHECK else ("unhealthy" if n == self.sick else "healthy"),
                "status": "Up 2 days" + ("" if n in NO_HEALTHCHECK else f" ({'unhealthy' if n == self.sick else 'healthy'})")}
            for n in NAMES
        }
        vpn = st.qbit["dl"] * 1.04 + 4e4 * random.random()
        burst = 1 + (8 if math.sin(phase / 23) > 0.93 else 0)
        stream = 2.2e6 if math.sin(phase / 31) > 0 else 0   # someone watching Jellyfin
        metrics = {}
        for n in NAMES:
            rx, tx = BASE.get(n, (200, 200))
            j = lambda v: v * (0.6 + 0.8 * random.random())  # noqa: E731
            metrics[n] = {"rx": j(rx), "tx": j(tx), "cpu": random.random() * 0.03, "mem": random.uniform(4e7, 3e8), "lim": 512 * 1024 ** 2}
        metrics["gluetun"].update(rx=vpn * burst, tx=vpn * 0.08, cpu=0.12)
        metrics["qbittorrent"].update(rx=vpn * burst, tx=vpn * 0.08, cpu=0.35)
        metrics["jellyfin"].update(tx=stream + 3e3, rx=4e3 + stream * 0.01, cpu=0.6 if stream else 0.01)
        metrics["caddy"].update(tx=stream * 1.01 + 2e4, rx=stream * 0.02 + 4e3)
        metrics["backrest"].update(tx=1.2e6 if (phase % 90) < 12 else 0, rx=2e3)
        st.metrics = metrics
        st.host = {"cpu": 6 + 10 * random.random() + (25 if stream else 0), "mem": 34.0, "load": 0.5 + random.random() * 0.4,
                   "nvme": 44 + (8 if stream else 0) + random.random() * 2, "boot": self.t0 - 3 * 86400 - 7 * 3600}
        st.vpn = {"ip": "203.0.113.42", "country": "Netherlands", "region": "Noord-Holland", "city": "Amsterdam"}
        for s in ("docker", "events", "prometheus", "vpn", "qbittorrent", "sonarr", "sonarr-history", "radarr", "radarr-history"):
            st.source(s, True)
        st.source("seerr", True, note="3 requests")

    async def run(self) -> None:
        now = time.time()
        backfill = [
            ("docker", "ok", "caddy started", 5.2), ("sonarr", "info", "grabbed Peaky Blinders S06E04 · WEBDL-1080p · via TorrentGalaxy", 2.1),
            ("sonarr", "ok", "imported Arcane S02E02 into the library", 3.0), ("radarr", "ok", "imported Past Lives (2023) into the library", 7.0),
            ("docker", "warn", "kavita exited, code 143 (stopped)", 5.3), ("docker", "ok", "kavita started", 5.29),
            ("seerr", "info", "Maria requested Severance", 0.5), ("radarr", "info", "grabbed Dune: Part Two (2024) · WEBDL-2160p · via YTS", 1.1),
            ("sonarr", "err", "download failed: Better Call Saul S03E08 (no seeds)", 4.4), ("system", "warn", "NVMe hotspot at 71 °C", 9.0),
            ("system", "ok", "NVMe cooled down to 58 °C", 8.6), ("vpn", "info", "VPN exit moved to Netherlands, Noord-Holland", 11.0),
        ]
        for src, lvl, text, h in sorted(backfill, key=lambda x: -x[3]):
            self.st.emit(src, lvl, text, now - h * 3600, publish=False)
        live = [
            ("sonarr", "info", "grabbed Peaky Blinders S06E06 · WEBDL-1080p · via 1337x"),
            ("docker", "ok", "diun started"),
            ("radarr", "ok", "imported Oppenheimer (2023) into the library"),
            ("seerr", "ok", "request approved: Severance"),
            ("sonarr", "ok", "imported Arcane S02E03 into the library"),
        ]
        last = time.time()
        i = 0
        while True:
            now = time.time()
            self.tick(now - last)
            last = now
            if random.random() < 0.06:
                src, lvl, text = live[i % len(live)]
                self.st.emit(src, lvl, text)
                i += 1
            if not self.sick and random.random() < 0.01:
                self.sick = random.choice(["bazarr", "kavita", "flaresolverr"])
                self.unhealthy_until = now + 25
                self.st.emit("docker", "err", f"{self.sick} is UNHEALTHY")
            await asyncio.sleep(1)


def seed_waterfall(st) -> None:
    """40 min of plausible history: idle chatter, a download, a stream, backups."""
    from state import WF_SEND, WF_STEP_S
    now = time.time()
    rows = []
    for i in range(WF_SEND, 0, -1):
        ts = now - i * WF_STEP_S
        v = {}
        for n in NAMES:
            rx, tx = BASE.get(n, (200, 200))
            v[n] = round((rx + tx) * (0.6 + 0.8 * random.random()))
        m = i * WF_STEP_S / 60  # minutes ago
        if 6 < m < 31:
            dl = 6e6 * (0.7 + 0.3 * math.sin(m)) * (0.8 + 0.4 * random.random())
            v["gluetun"] = v["qbittorrent"] = round(dl)
        if 14 < m < 26:
            v["jellyfin"] = round(2.3e6 * (0.9 + 0.2 * random.random()))
            v["caddy"] = round(2.4e6 * (0.9 + 0.2 * random.random()))
        if int(m) % 15 == 3:
            v["backrest"] = round(1.2e6)
        if 20 < m < 21.5:
            v["prowlarr"] = round(9e4)
            v["flaresolverr"] = round(6e4)
        rows.append({"ts": ts, "v": v})
    st.wf_seed(rows)


def start(st) -> list:
    d = Demo(st)
    d.tick(0)
    seed_waterfall(st)
    return [asyncio.create_task(d.run())]
