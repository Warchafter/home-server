"""In-memory state shared by the pollers and the SSE stream.

One set of pollers feeds this no matter how many browsers are open; each
browser gets a full snapshot on connect, then `state` ticks and live `event`s.
"""

import asyncio
import time
from collections import deque

WF_STEP_S = 5          # one waterfall row per 5 s
WF_KEEP = 720          # 1 h of rows in memory
WF_SEND = 480          # 40 min sent to a new browser


class State:
    def __init__(self) -> None:
        self.boot = int(time.time())
        self.containers: dict[str, dict] = {}   # name -> docker view
        self.metrics: dict[str, dict] = {}      # name -> {rx, tx, cpu, mem, lim}
        self.host: dict = {}
        self.vpn: dict = {}
        self.qbit: dict = {"torrents": {}, "dl": 0, "up": 0, "connection": None}
        self.queue: dict[str, list] = {"sonarr": [], "radarr": []}
        self.history: dict[str, list] = {"sonarr": [], "radarr": []}
        self.requests: list[dict] = []          # Seerr
        self.seerr_titles: dict[tuple, dict] = {}
        self.sources: dict[str, dict] = {}
        self.events: deque = deque(maxlen=300)
        self.wf: deque = deque(maxlen=WF_KEEP)   # {"ts", "v": {name: bytes/s rx+tx}}
        self._subs: set[asyncio.Queue] = set()
        self._seq = 0

    # -- source health -------------------------------------------------------
    def source(self, name: str, ok: bool, error: object = None, note: str | None = None) -> None:
        self.sources[name] = {
            "ok": ok,
            "at": time.time(),
            "error": None if ok else str(error)[:160],
            "note": note,
        }

    # -- events --------------------------------------------------------------
    def emit(self, src: str, level: str, text: str, ts: float | None = None, publish: bool = True) -> dict:
        self._seq += 1
        ev = {"id": self._seq, "ts": ts or time.time(), "src": src, "level": level, "text": text}
        self.events.append(ev)
        if publish:
            self.broadcast("event", ev)
        return ev

    # -- waterfall -----------------------------------------------------------
    def wf_sample(self) -> dict:
        """One row of per-container traffic (rx+tx bytes/s) for the waterfall."""
        v = {}
        for name in self.containers:
            m = self.metrics.get(name, {})
            v[name] = round((m.get("rx") or 0) + (m.get("tx") or 0))
        # qBittorrent shares Gluetun's netns; its own 5 s counters are finer
        # than cAdvisor's 60 s scrape, so let them drive both columns.
        q = round((self.qbit.get("dl") or 0) + (self.qbit.get("up") or 0))
        for name in ("qbittorrent", "gluetun"):
            if name in v:
                v[name] = max(v[name], q)
        row = {"ts": round(time.time(), 2), "v": v}
        self.wf.append(row)
        return row

    def wf_seed(self, rows: list[dict]) -> None:
        """Prepend history (e.g. from Prometheus) older than anything sampled live."""
        if not rows:
            return
        live = list(self.wf)
        cutoff = live[0]["ts"] if live else float("inf")
        merged = [r for r in rows if r["ts"] < cutoff] + live
        self.wf = deque(merged[-WF_KEEP:], maxlen=WF_KEEP)

    def wf_compact(self, n: int = WF_SEND) -> dict:
        rows = list(self.wf)[-n:]
        names = sorted({k for r in rows for k in r["v"]})
        return {"step": WF_STEP_S, "names": names, "rows": [[r["ts"], *(r["v"].get(k, 0) for k in names)] for r in rows]}

    # -- pub/sub -------------------------------------------------------------
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def broadcast(self, kind: str, payload: dict) -> None:
        for q in list(self._subs):
            try:
                q.put_nowait((kind, payload))
            except asyncio.QueueFull:
                # Slow client: drop its oldest message rather than block everyone.
                try:
                    q.get_nowait()
                    q.put_nowait((kind, payload))
                except Exception:  # noqa: BLE001
                    pass

    # -- snapshot ------------------------------------------------------------
    def snapshot(self, events: int = 0) -> dict:
        from journeys import build_journeys

        containers = []
        for name, c in sorted(self.containers.items()):
            m = self.metrics.get(name, {})
            containers.append({**c, **{k: m.get(k) for k in ("rx", "tx", "cpu", "mem", "lim")}})
        torrents = self.qbit.get("torrents", {}).values()
        snap = {
            "ts": time.time(),
            "boot": self.boot,
            "containers": containers,
            "host": self.host,
            "vpn": self.vpn,
            "qbit": {
                "dl": self.qbit.get("dl", 0),
                "up": self.qbit.get("up", 0),
                "connection": self.qbit.get("connection"),
                "downloading": sum(1 for t in torrents if (t.get("progress") or 0) < 1 and t.get("dlspeed")),
            },
            "journeys": build_journeys(self),
            "sources": self.sources,
        }
        if events:
            snap["events"] = sorted(self.events, key=lambda e: e["ts"])[-events:]
            snap["wf"] = self.wf_compact()
        return snap
