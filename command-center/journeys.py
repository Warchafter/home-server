"""Request tracker: turn Seerr requests, the Sonarr/Radarr queues, qBittorrent
torrents and recent imports into one card per movie / TV season, each at a
pipeline stage: requested -> searching -> downloading -> importing -> ready.

Works without Seerr (cards then start at the download); Seerr adds who asked
and the requests that haven't reached Sonarr/Radarr yet.
"""

import re
import time
from datetime import datetime

READY_WINDOW_S = 48 * 3600       # imported items stay on the board this long
REQUEST_WINDOW_S = 30 * 86400    # unfinished Seerr requests older than this drop off
MAX_CARDS = 14
STALLED = {"stalledDL", "metaDL", "forcedMetaDL"}
QUEUED = {"queuedDL"}
IMPORTED_EVENTS = {"downloadFolderImported", "movieFolderImported", "seriesFolderImported"}
ORDER = {"downloading": 0, "importing": 1, "failed": 2, "searching": 3, "requested": 4, "ready": 5}


def ts_of(value) -> float:
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


_TIMELEFT = re.compile(r"^(?:(\d+)\.)?(\d+):(\d+):(\d+)")


def _timeleft(value) -> float | None:
    """Sonarr/Radarr `timeleft` ("1.02:03:04" or "00:24:13") -> seconds."""
    m = _TIMELEFT.match(str(value or ""))
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _who(user: dict | None) -> str | None:
    if not user:
        return None
    return user.get("displayName") or user.get("jellyfinUsername") or user.get("username") or user.get("email")


def _new(key: str, kind: str, app: str | None, media_id, title, subtitle) -> dict:
    return {
        "key": key,
        "kind": kind,
        "title": title or "Unknown title",
        "subtitle": subtitle,
        "poster": f"/api/poster/{app}/{int(media_id)}" if app and isinstance(media_id, int) else None,
        "requestedBy": None,
        "stage": None,
        "note": None,
        "detail": None,
        "progress": None,
        "speed": 0.0,
        "eta": None,
        "updated": 0.0,
        "_items": [],
        "_imported": 0,
        "_imported_at": 0.0,
    }


def _queue_item(r: dict, t: dict | None) -> dict:
    tracked = (r.get("trackedDownloadState") or "").lower()
    status = (r.get("status") or "").lower()
    size = float(r.get("size") or 0)
    left = float(r.get("sizeleft") or 0)
    if t:
        size = float(t.get("size") or size)
        left = size * (1 - float(t.get("progress") or 0))
    if tracked in ("importpending", "importing", "importblocked"):
        phase = "importing"
    elif tracked in ("failedpending", "failed") or status == "failed":
        phase = "failed"
    elif tracked == "imported":
        phase = "ready"
    else:
        phase = "downloading"
    msgs = [m for s in (r.get("statusMessages") or []) for m in (s.get("messages") or [])]
    eta = None
    if t and t.get("eta") not in (None, 8640000):
        eta = float(t["eta"])
    elif r.get("timeleft"):
        eta = _timeleft(r.get("timeleft"))
    return {
        "phase": phase,
        "size": size,
        "left": left,
        "speed": float(t.get("dlspeed") or 0) if t else 0.0,
        "eta": eta,
        "qstate": t.get("state") if t else None,
        "blocked": tracked == "importblocked" or (r.get("trackedDownloadStatus") or "").lower() == "warning",
        "msg": msgs[0] if msgs else r.get("errorMessage"),
    }


def _season_label(seasons: list) -> str | None:
    seasons = sorted(s for s in seasons if isinstance(s, int))
    if not seasons:
        return None
    if len(seasons) == 1:
        return f"Season {seasons[0]}"
    if seasons == list(range(seasons[0], seasons[-1] + 1)):
        return f"Seasons {seasons[0]}–{seasons[-1]}"
    return "Seasons " + ", ".join(map(str, seasons))


def build_journeys(st, now: float | None = None) -> list[dict]:
    now = now or time.time()
    torrents = st.qbit.get("torrents", {})
    J: dict[str, dict] = {}

    def card(app: str, rec: dict) -> dict | None:
        if app == "sonarr":
            series = rec.get("series") or {}
            ep = rec.get("episode") or {}
            sid = rec.get("seriesId") or series.get("id")
            season = ep.get("seasonNumber", rec.get("seasonNumber"))
            if sid is None:
                return None
            key = f"tv:{sid}:{season}"
            if key not in J:
                J[key] = _new(key, "tv", "sonarr", sid, series.get("title") or rec.get("sourceTitle") or rec.get("title"),
                              f"Season {season}" if season is not None else None)
            return J[key]
        movie = rec.get("movie") or {}
        mid = rec.get("movieId") or movie.get("id")
        if mid is None:
            return None
        key = f"movie:{mid}"
        if key not in J:
            J[key] = _new(key, "movie", "radarr", mid, movie.get("title") or rec.get("sourceTitle") or rec.get("title"),
                          str(movie.get("year")) if movie.get("year") else None)
        return J[key]

    # 1. What's in the download queues right now
    for app in ("sonarr", "radarr"):
        for r in st.queue.get(app, []):
            j = card(app, r)
            if j is not None:
                j["_items"].append(_queue_item(r, torrents.get((r.get("downloadId") or "").lower())))

    # 2. Recently imported
    for app in ("sonarr", "radarr"):
        for h in st.history.get(app, []):
            if h.get("eventType") not in IMPORTED_EVENTS:
                continue
            ts = ts_of(h.get("date"))
            if now - ts > READY_WINDOW_S:
                continue
            j = card(app, h)
            if j is not None:
                j["_imported"] += 1
                j["_imported_at"] = max(j["_imported_at"], ts)

    # 3. Seerr requests: attach who asked; add the ones not in Sonarr/Radarr yet
    for req in st.requests:
        media = req.get("media") or {}
        kind = "tv" if req.get("type") == "tv" else "movie"
        app = "sonarr" if kind == "tv" else "radarr"
        ext = media.get("externalServiceId")
        who = _who(req.get("requestedBy"))
        created = ts_of(req.get("createdAt"))
        matched = [j for k, j in J.items() if ext is not None and (k == f"movie:{ext}" or k.startswith(f"tv:{ext}:"))]
        if matched:
            for j in matched:
                j["requestedBy"] = j["requestedBy"] or who
            continue
        rs, ms = req.get("status"), media.get("status")
        if rs == 3 or now - created > REQUEST_WINDOW_S and ms != 5:
            continue  # declined, or stale
        if ms == 5 and now - ts_of(req.get("updatedAt") or req.get("createdAt")) > READY_WINDOW_S:
            continue  # available for a while: no longer news
        info = st.seerr_titles.get((kind, media.get("tmdbId")), {})
        sub = _season_label([s.get("seasonNumber") for s in req.get("seasons") or []]) if kind == "tv" else info.get("year")
        key = f"req:{req.get('id')}"
        j = J.setdefault(key, _new(key, kind, app if ext is not None else None, ext, info.get("title"), sub))
        j["requestedBy"] = who
        if rs == 1:
            j["stage"], j["note"] = "requested", "awaiting approval"
        elif ms == 5:
            j["stage"], j["note"] = "ready", "available to watch"
        elif ms == 4:
            j["stage"], j["note"] = "ready", "partially available"
        elif rs == 4:
            j["stage"], j["note"] = "failed", "request failed"
        else:
            j["stage"], j["note"] = "searching", "looking for a release"
        j["updated"] = ts_of(req.get("updatedAt")) or created

    # 4. Decide each card's stage
    out = []
    for j in J.values():
        items = j.pop("_items")
        imported, imported_at = j.pop("_imported"), j.pop("_imported_at")
        if items:
            phases = {i["phase"] for i in items}
            dl = [i for i in items if i["phase"] == "downloading"]
            if dl:
                j["stage"] = "downloading"
                total = sum(i["size"] for i in dl)
                left = sum(i["left"] for i in dl)
                j["progress"] = round(1 - left / total, 4) if total else None
                j["speed"] = sum(i["speed"] for i in dl)
                etas = [i["eta"] for i in dl if i["eta"] is not None]
                j["eta"] = max(etas) if etas else None
                if j["speed"] == 0 and any(i["qstate"] in STALLED for i in dl):
                    j["note"] = "waiting for peers"
                elif all(i["qstate"] in QUEUED for i in dl):
                    j["note"] = "queued in qBittorrent"
            elif "importing" in phases:
                j["stage"] = "importing"
                blocked = [i for i in items if i["blocked"] and i["msg"]]
                j["note"] = blocked[0]["msg"] if blocked else "moving into the library"
            elif "failed" in phases:
                j["stage"] = "failed"
                j["note"] = next((i["msg"] for i in items if i["msg"]), "download failed")
            else:
                j["stage"] = "ready"
            j["updated"] = now
        elif imported:
            j["stage"] = "ready"
            j["note"] = "in the library"
            j["updated"] = imported_at
        elif not j["stage"]:
            continue
        if j["kind"] == "tv" and (items or imported):
            parts = []
            if items:
                parts.append(f"{len(items)} ep{'s' if len(items) != 1 else ''} in queue")
            if imported:
                parts.append(f"{imported} imported")
            j["detail"] = " · ".join(parts)
        out.append(j)

    active = sorted((j for j in out if j["stage"] != "ready"), key=lambda j: (ORDER[j["stage"]], j["title"].lower()))
    ready = sorted((j for j in out if j["stage"] == "ready"), key=lambda j: -j["updated"])
    return (active + ready)[:MAX_CARDS]
