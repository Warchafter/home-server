"""Pollers: each loop reads one backend, updates State, emits events on change.

All read-only. Docker goes through dockerproxy's GET-only allowlist; the app
clients only GET (qBittorrent needs one POST to log in, and backs off for 5
minutes after a failed login so a wrong password can't trip its IP ban).
"""

import asyncio
import json
import os
import time
from collections import deque
from datetime import datetime, timezone

import httpx

DOCKER = os.environ.get("DOCKER_PROXY_URL", "http://dockerproxy:2375")
PROM = os.environ.get("PROMETHEUS_URL", "http://prometheus:9090")
GLUETUN = os.environ.get("GLUETUN_URL", "http://gluetun:8000")
QB_URL = os.environ.get("QBITTORRENT_URL", "http://gluetun:8080")
QB_USER = os.environ.get("QBITTORRENT_USER", "admin")
QB_PASS = os.environ.get("QBITTORRENT_PASS", "")
SEERR_URL = os.environ.get("SEERR_URL", "http://seerr:5055")
SEERR_KEY = os.environ.get("SEERR_API_KEY", "")
ARR = {
    "sonarr": {"url": os.environ.get("SONARR_URL", "http://sonarr:8989"), "key": os.environ.get("SONARR_API_KEY", "")},
    "radarr": {"url": os.environ.get("RADARR_URL", "http://radarr:7878"), "key": os.environ.get("RADARR_API_KEY", "")},
}

BACKFILL_S = 12 * 3600       # events shown on first load
HISTORY_KEEP_S = 48 * 3600   # imports kept for the request tracker
TIMEOUT = httpx.Timeout(10.0)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts(value) -> float:
    from journeys import ts_of
    return ts_of(value)


async def _loop(st, name: str, every: float, fn) -> None:
    """Run fn() forever; record success/failure as source health."""
    while True:
        try:
            note = await fn()
            st.source(name, True, note=note)
        except Exception as e:  # noqa: BLE001
            st.source(name, False, e)
        await asyncio.sleep(every)


# ---------------------------------------------------------------------------
# Docker: container list (health transitions) + event stream (start/die/oom)
# ---------------------------------------------------------------------------

_HEALTH = {"(healthy)": "healthy", "(unhealthy)": "unhealthy", "(health: starting)": "starting"}


def _health(status: str) -> str | None:
    for marker, value in _HEALTH.items():
        if marker in (status or ""):
            return value
    return None


class Docker:
    def __init__(self, st) -> None:
        self.st = st
        self.first = True

    async def poll(self) -> str:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(f"{DOCKER}/containers/json", params={"all": "true"})
            r.raise_for_status()
        new = {}
        for c in r.json():
            name = c["Names"][0].lstrip("/")
            new[name] = {
                "name": name,
                "state": c.get("State"),
                "status": c.get("Status"),
                "health": _health(c.get("Status")),
                "image": c.get("Image"),
            }
        if not self.first:
            for name, c in new.items():
                old = self.st.containers.get(name)
                if not old or old["health"] == c["health"]:
                    continue
                if c["health"] == "unhealthy":
                    self.st.emit("docker", "err", f"{name} is UNHEALTHY")
                elif old["health"] == "unhealthy" and c["health"] == "healthy":
                    self.st.emit("docker", "ok", f"{name} recovered: healthy again")
        self.st.containers = new
        self.first = False
        return f"{sum(1 for c in new.values() if c['state'] == 'running')}/{len(new)} running"

    def _handle(self, ev: dict, publish: bool) -> None:
        action = ev.get("Action") or ev.get("status") or ""
        attrs = (ev.get("Actor") or {}).get("Attributes") or {}
        name = attrs.get("name") or (ev.get("id") or "")[:12]
        ts = (ev.get("timeNano") or 0) / 1e9 or float(ev.get("time") or time.time())
        if action == "start":
            self.st.emit("docker", "ok", f"{name} started", ts, publish)
        elif action == "die":
            code = attrs.get("exitCode", "?")
            level = "warn" if str(code) in ("0", "143") else "err"
            why = {"137": " (killed)", "143": " (stopped)", "0": ""}.get(str(code), "")
            self.st.emit("docker", level, f"{name} exited, code {code}{why}", ts, publish)
        elif action == "oom":
            self.st.emit("docker", "err", f"{name} ran out of memory (OOM)", ts, publish)

    async def events(self) -> None:
        filters = json.dumps({"type": ["container"], "event": ["start", "die", "oom"]})
        seen: deque = deque(maxlen=64)
        now = int(time.time())
        try:  # replay the recent past so the log isn't empty on first load
            async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as c:
                r = await c.get(f"{DOCKER}/events", params={"since": str(now - BACKFILL_S), "until": str(now), "filters": filters})
                r.raise_for_status()
                for line in r.text.splitlines():
                    if line.strip():
                        ev = json.loads(line)
                        seen.append((ev.get("timeNano"), ev.get("id"), ev.get("Action")))
                        self._handle(ev, publish=False)
        except Exception as e:  # noqa: BLE001
            self.st.source("events", False, e)
        since = now
        while True:
            try:
                # dockerproxy (HAProxy) drops idle streams after 10 min; reconnect from `since`.
                async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None)) as c:
                    async with c.stream("GET", f"{DOCKER}/events", params={"since": str(since), "filters": filters}) as r:
                        r.raise_for_status()
                        self.st.source("events", True)
                        async for line in r.aiter_lines():
                            if not line.strip():
                                continue
                            ev = json.loads(line)
                            key = (ev.get("timeNano"), ev.get("id"), ev.get("Action"))
                            if key in seen:
                                continue
                            seen.append(key)
                            since = int(ev.get("time") or since)
                            self._handle(ev, publish=True)
            except Exception as e:  # noqa: BLE001
                self.st.source("events", False, e)
            await asyncio.sleep(3)


# ---------------------------------------------------------------------------
# Prometheus: per-container traffic/CPU/memory, host vitals
# ---------------------------------------------------------------------------

# cAdvisor is scraped every 60s, so rates need a window of a few scrapes.
CONTAINER_Q = {
    "rx": 'sum by (name) (rate(container_network_receive_bytes_total{name!=""}[3m]))',
    "tx": 'sum by (name) (rate(container_network_transmit_bytes_total{name!=""}[3m]))',
    "cpu": 'sum by (name) (rate(container_cpu_usage_seconds_total{name!=""}[3m]))',
    "mem": 'max by (name) (container_memory_working_set_bytes{name!=""})',
    "lim": 'max by (name) (container_spec_memory_limit_bytes{name!=""})',
}
HOST_Q = {
    "cpu": '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[2m])))',
    "mem": "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
    "load": "node_load1",
    "nvme": 'max(node_hwmon_temp_celsius{chip=~"nvme.*", sensor="temp3"})',
    "boot": "node_boot_time_seconds",
}
NVME_WARN_C, NVME_CLEAR_C = 70, 60


class Prom:
    def __init__(self, st) -> None:
        self.st = st
        self.hot = False
        self.seeded = False

    async def seed_waterfall(self, c: httpx.AsyncClient) -> None:
        """Backfill the waterfall from Prometheus so a restart doesn't blank it."""
        from state import WF_SEND, WF_STEP_S
        end = time.time()
        q = f"{CONTAINER_Q['rx']} + {CONTAINER_Q['tx']}"
        r = await c.get(f"{PROM}/api/v1/query_range",
                        params={"query": q, "start": end - WF_SEND * WF_STEP_S, "end": end, "step": WF_STEP_S})
        r.raise_for_status()
        rows: dict[float, dict] = {}
        for item in r.json()["data"]["result"]:
            name = item["metric"].get("name")
            if not name:
                continue
            for ts, val in item["values"]:
                rows.setdefault(float(ts), {})[name] = round(float(val))
        self.st.wf_seed([{"ts": ts, "v": v} for ts, v in sorted(rows.items())])

    async def _q(self, c: httpx.AsyncClient, q: str) -> list:
        r = await c.get(f"{PROM}/api/v1/query", params={"query": q})
        r.raise_for_status()
        data = r.json()
        if data.get("status") != "success":
            raise RuntimeError(data.get("error", "prometheus error"))
        return data["data"]["result"]

    async def poll(self) -> None:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            keys = list(CONTAINER_Q) + [f"host:{k}" for k in HOST_Q]
            queries = list(CONTAINER_Q.values()) + list(HOST_Q.values())
            results = await asyncio.gather(*(self._q(c, q) for q in queries))
            if not self.seeded:
                self.seeded = True  # one attempt; the live sampler fills in regardless
                try:
                    await self.seed_waterfall(c)
                except Exception:  # noqa: BLE001
                    pass
        metrics: dict[str, dict] = {}
        host: dict = {}
        for key, res in zip(keys, results):
            if key.startswith("host:"):
                host[key[5:]] = float(res[0]["value"][1]) if res else None
                continue
            for item in res:
                name = item["metric"].get("name")
                if name:
                    metrics.setdefault(name, {})[key] = float(item["value"][1])
        self.st.metrics = metrics
        self.st.host = host
        t = host.get("nvme")
        if t is not None:
            if not self.hot and t >= NVME_WARN_C:
                self.hot = True
                self.st.emit("system", "warn", f"NVMe hotspot at {t:.0f} °C")
            elif self.hot and t <= NVME_CLEAR_C:
                self.hot = False
                self.st.emit("system", "ok", f"NVMe cooled down to {t:.0f} °C")


# ---------------------------------------------------------------------------
# Gluetun: VPN exit
# ---------------------------------------------------------------------------

class Vpn:
    def __init__(self, st) -> None:
        self.st = st

    async def poll(self) -> str:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(f"{GLUETUN}/v1/publicip/ip")
            r.raise_for_status()
            d = r.json()
        vpn = {"ip": d.get("public_ip"), "country": d.get("country"), "region": d.get("region"), "city": d.get("city")}
        old = self.st.vpn
        if old.get("ip") and vpn["ip"] and old["ip"] != vpn["ip"]:
            self.st.emit("vpn", "info", f"VPN exit moved to {vpn['country'] or '?'}, {vpn['region'] or vpn['city'] or '?'}")
        self.st.vpn = vpn
        return vpn.get("country")


# ---------------------------------------------------------------------------
# qBittorrent
# ---------------------------------------------------------------------------

class Qbit:
    def __init__(self, st) -> None:
        self.st = st
        self.client: httpx.AsyncClient | None = None
        self.backoff_until = 0.0
        self.first = True

    async def _login(self) -> httpx.AsyncClient:
        if self.client:
            return self.client
        if not QB_PASS:
            raise RuntimeError("QBITTORRENT_PASS not set")
        if time.time() < self.backoff_until:
            raise RuntimeError("login failed recently; retrying in a few minutes")
        c = httpx.AsyncClient(base_url=QB_URL, timeout=TIMEOUT, headers={"Referer": QB_URL, "Origin": QB_URL})
        r = await c.post("/api/v2/auth/login", data={"username": QB_USER, "password": QB_PASS})
        # qBittorrent < 5.2 answers 200 "Ok."; newer versions 204.
        if not (r.status_code == 204 or r.text.strip() == "Ok."):
            await c.aclose()
            self.backoff_until = time.time() + 300
            raise RuntimeError(f"login failed: HTTP {r.status_code}")
        self.client = c
        return c

    async def _get(self, path: str):
        c = await self._login()
        r = await c.get(path)
        if r.status_code == 403:  # session expired
            await c.aclose()
            self.client = None
            c = await self._login()
            r = await c.get(path)
        r.raise_for_status()
        return r.json()

    async def poll(self) -> str:
        transfer, torrents = await asyncio.gather(self._get("/api/v2/transfer/info"), self._get("/api/v2/torrents/info"))
        new = {
            t["hash"].lower(): {
                "name": t.get("name"),
                "state": t.get("state"),
                "progress": t.get("progress") or 0,
                "size": t.get("size") or 0,
                "dlspeed": t.get("dlspeed") or 0,
                "upspeed": t.get("upspeed") or 0,
                "eta": t.get("eta"),
            }
            for t in torrents
            if t.get("hash")
        }
        if not self.first:
            old = self.st.qbit.get("torrents", {})
            for h, t in new.items():
                o = old.get(h)
                if o and o["progress"] < 1 <= t["progress"]:
                    self.st.emit("qbit", "ok", f"finished downloading {t['name']}")
        self.st.qbit = {
            "torrents": new,
            "dl": transfer.get("dl_info_speed") or 0,
            "up": transfer.get("up_info_speed") or 0,
            "connection": transfer.get("connection_status"),
        }
        self.first = False
        return f"{len(new)} torrents"


# ---------------------------------------------------------------------------
# Sonarr / Radarr: queue + history
# ---------------------------------------------------------------------------

def _label(app: str, rec: dict) -> str:
    if app == "sonarr":
        s = (rec.get("series") or {}).get("title") or "?"
        ep = rec.get("episode") or {}
        if ep.get("seasonNumber") is not None and ep.get("episodeNumber") is not None:
            return f"{s} S{ep['seasonNumber']:02d}E{ep['episodeNumber']:02d}"
        return rec.get("sourceTitle") or s
    m = rec.get("movie") or {}
    return f"{m.get('title') or rec.get('sourceTitle') or '?'}" + (f" ({m['year']})" if m.get("year") else "")


class Arr:
    def __init__(self, st, app: str) -> None:
        self.st = st
        self.app = app
        self.cfg = ARR[app]
        self.seen: set[int] = set()
        self.since = time.time() - HISTORY_KEEP_S
        self.first = True

    async def _get(self, path: str, params: dict):
        if not self.cfg["key"]:
            raise RuntimeError(f"{self.app.upper()}_API_KEY not set")
        async with httpx.AsyncClient(timeout=TIMEOUT, headers={"X-Api-Key": self.cfg["key"]}) as c:
            r = await c.get(f"{self.cfg['url']}/api/v3/{path}", params=params)
            r.raise_for_status()
            return r.json()

    async def poll_queue(self) -> str:
        include = {"includeSeries": "true", "includeEpisode": "true"} if self.app == "sonarr" else {"includeMovie": "true"}
        q = await self._get("queue", {"page": 1, "pageSize": 200, **include})
        self.st.queue[self.app] = q.get("records", []) if isinstance(q, dict) else []
        return f"{len(self.st.queue[self.app])} queued"

    def _event(self, rec: dict, publish: bool) -> None:
        kind = rec.get("eventType")
        label = _label(self.app, rec)
        data = rec.get("data") or {}
        ts = _ts(rec.get("date"))
        if kind == "grabbed":
            quality = ((rec.get("quality") or {}).get("quality") or {}).get("name")
            via = data.get("indexer")
            extra = " · ".join(x for x in (quality, f"via {via}" if via else None) if x)
            self.st.emit(self.app, "info", f"grabbed {label}" + (f" · {extra}" if extra else ""), ts, publish)
        elif kind in ("downloadFolderImported", "movieFolderImported"):
            self.st.emit(self.app, "ok", f"imported {label} into the library", ts, publish)
        elif kind == "downloadFailed":
            self.st.emit(self.app, "err", f"download failed: {label}" + (f" ({data['message']})" if data.get("message") else ""), ts, publish)
        elif kind in ("episodeFileDeleted", "movieFileDeleted"):
            self.st.emit(self.app, "warn", f"deleted file for {label}" + (f" ({data['reason']})" if data.get("reason") else ""), ts, publish)

    async def poll_history(self) -> None:
        include = {"includeSeries": "true", "includeEpisode": "true"} if self.app == "sonarr" else {"includeMovie": "true"}
        recs = await self._get("history/since", {"date": _iso(self.since), **include})
        now = time.time()
        fresh = [r for r in recs if r.get("id") not in self.seen]
        for r in sorted(fresh, key=lambda r: _ts(r.get("date"))):
            self.seen.add(r.get("id"))
            ts = _ts(r.get("date"))
            if self.first:
                if now - ts <= BACKFILL_S:
                    self._event(r, publish=False)
            else:
                self._event(r, publish=True)
        keep = [r for r in self.st.history[self.app] + fresh if now - _ts(r.get("date")) <= HISTORY_KEEP_S]
        self.st.history[self.app] = keep
        if fresh:
            # Overlap by a minute: `since` compares on the server's clock.
            self.since = max(_ts(r.get("date")) for r in fresh) - 60
        self.first = False


# ---------------------------------------------------------------------------
# Seerr
# ---------------------------------------------------------------------------

class Seerr:
    def __init__(self, st) -> None:
        self.st = st
        self.known: dict[int, tuple] = {}
        self.first = True

    async def poll(self) -> str:
        if not SEERR_KEY:
            raise RuntimeError("SEERR_API_KEY not set")
        h = {"X-Api-Key": SEERR_KEY}
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=h) as c:
            r = await c.get(f"{SEERR_URL}/api/v1/request", params={"take": 30, "skip": 0, "sort": "added", "filter": "all"})
            r.raise_for_status()
            results = r.json().get("results", [])
            for req in results:
                media = req.get("media") or {}
                kind = "tv" if req.get("type") == "tv" else "movie"
                key = (kind, media.get("tmdbId"))
                if key[1] is None or key in self.st.seerr_titles:
                    continue
                d = (await c.get(f"{SEERR_URL}/api/v1/{kind}/{int(key[1])}")).json()
                date = d.get("releaseDate") or d.get("firstAirDate") or ""
                self.st.seerr_titles[key] = {"title": d.get("title") or d.get("name"), "year": date[:4] or None}
        for req in results:
            rid = req.get("id")
            media = req.get("media") or {}
            kind = "tv" if req.get("type") == "tv" else "movie"
            title = self.st.seerr_titles.get((kind, media.get("tmdbId")), {}).get("title") or "something"
            who = (req.get("requestedBy") or {}).get("displayName") or "someone"
            cur = (req.get("status"), media.get("status"))
            old = self.known.get(rid)
            if not self.first:
                if old is None:
                    self.st.emit("seerr", "info", f"{who} requested {title}")
                elif old[0] == 1 and cur[0] == 2:
                    self.st.emit("seerr", "ok", f"request approved: {title}")
                elif old[1] != 5 and cur[1] == 5:
                    self.st.emit("seerr", "ok", f"{title} is ready to watch")
            self.known[rid] = cur
        self.st.requests = results
        self.first = False
        return f"{len(results)} requests"


# ---------------------------------------------------------------------------

def start(st) -> list[asyncio.Task]:
    docker, prom, vpn, qbit, seerr = Docker(st), Prom(st), Vpn(st), Qbit(st), Seerr(st)
    sonarr, radarr = Arr(st, "sonarr"), Arr(st, "radarr")
    jobs = [
        _loop(st, "docker", 10, docker.poll),
        docker.events(),
        _loop(st, "prometheus", 15, prom.poll),
        _loop(st, "vpn", 60, vpn.poll),
        _loop(st, "qbittorrent", 5, qbit.poll),
        _loop(st, "sonarr", 10, sonarr.poll_queue),
        _loop(st, "sonarr-history", 30, sonarr.poll_history),
        _loop(st, "radarr", 10, radarr.poll_queue),
        _loop(st, "radarr-history", 30, radarr.poll_history),
        _loop(st, "seerr", 30, seerr.poll),
    ]
    return [asyncio.create_task(j) for j in jobs]


async def poster(app: str, media_id: int) -> bytes | None:
    cfg = ARR.get(app)
    if not cfg or not cfg["key"]:
        return None
    async with httpx.AsyncClient(timeout=TIMEOUT, headers={"X-Api-Key": cfg["key"]}) as c:
        r = await c.get(f"{cfg['url']}/api/v3/mediacover/{media_id}/poster-250.jpg")
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/"):
            return None
        return r.content
