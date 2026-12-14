#!/usr/bin/env python3
"""
Anime Recs: seasonal anime picks ranked against your MyAnimeList history,
with a one-click add to Sonarr.

  GET  /                     the page (static/)
  GET  /api/state            config, list size, seasons, refresh progress
  GET  /api/season/{key}     ranked picks for "2026-fall" etc., with each
                             pick's Sonarr state
  POST /api/sonarr/{mal_id}  add the pick to Sonarr (or monitor its season)
  POST /api/refresh          re-pull the MAL list and the three seasons now
  GET  /health               container healthcheck

Data flow: every REFRESH_HOURS the app pulls your public MAL list, builds a
taste profile (recommend.py), then pulls the previous, current and next
season charts and each show's related entries (cached in /data so a restart
doesn't refetch them). Results are kept in /data too, so the page has
something to show the moment the container starts.

MAL access is read-only (client ID). The only writes go to Sonarr, and only
from the two POST routes, which require the X-Anime-Recs header: a custom
header makes a cross-site request need a CORS preflight that this app never
grants, so another website open in your browser can't trigger them.

DEMO=1 runs on synthetic data (demo.py) for UI work away from the server.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import time
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import recommend
from mal import Mal, MalError, season_of, shift
from sonarr import Sonarr, SonarrError, load_mapping

STATIC = Path(__file__).parent / "static"
DATA = Path(os.environ.get("DATA_DIR", "/data"))
DEMO = os.environ.get("DEMO") == "1"
USER = os.environ.get("MAL_USERNAME", "").strip()
CLIENT_ID = os.environ.get("MAL_CLIENT_ID", "").strip()
SONARR_KEY = os.environ.get("SONARR_API_KEY", "").strip()
REFRESH_S = float(os.environ.get("REFRESH_HOURS", "6")) * 3600
RELATED_TTL = {"finished_airing": 30 * 86400}   # airing / upcoming: 7 days
WRITE_HEADER = "x-anime-recs"
SERIES_TYPES = {"tv", "ona", "ova", "special", "tv_special"}

if DEMO:
    import demo
    mal = demo.FakeMal()
    sonarr = demo.FakeSonarr()
    USER = USER or "demo"
else:
    mal = Mal(CLIENT_ID) if CLIENT_ID else None
    sonarr = Sonarr(os.environ.get("SONARR_URL", "http://sonarr:8989"), SONARR_KEY,
                    os.environ.get("ANIME_ROOT", "/media/anime"),
                    os.environ.get("ANIME_QUALITY_PROFILE", "")) if SONARR_KEY else None


class Store:
    def __init__(self) -> None:
        self.taste: recommend.Taste | None = None
        self.list_count = 0
        self.list_at = 0.0
        self.seasons: dict[str, dict] = {}       # key -> {year, season, label, items, at}
        self.related: dict[str, dict] = {}       # str(mal id) -> {"t", "status", "rel"}
        self.mapping: dict[int, dict] = {}
        self.errors: dict[str, str] = {}
        self.progress: dict | None = None
        self.refreshed_at = 0.0
        self.lock = asyncio.Lock()

    # --- persistence -------------------------------------------------------
    def _read(self, name: str):
        p = DATA / name
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            return None

    def _write(self, name: str, obj) -> None:
        try:
            DATA.mkdir(parents=True, exist_ok=True)
            tmp = DATA / (name + ".tmp")
            tmp.write_text(json.dumps(obj))
            tmp.replace(DATA / name)
        except OSError as e:
            self.errors["storage"] = f"can't write {DATA}: {e}"

    def load(self) -> None:
        self.related = self._read("related.json") or {}
        lst = self._read("list.json")
        if lst:
            self._set_list(lst["entries"], lst["at"])
        self.seasons = self._read("seasons.json") or {}
        if not DEMO:
            m = self._read("fribb.json")
            if m:
                self.mapping = {int(k): v for k, v in m.items()}

    def _set_list(self, entries: list[dict], at: float) -> None:
        self.taste = recommend.build_taste(entries)
        self.list_count, self.list_at = len(entries), at


STORE = Store()


def season_keys(today: dt.date | None = None) -> list[tuple[int, str]]:
    today = today or dt.date.today()
    cur = (today.year, season_of(today.month))
    return [cur, shift(*cur, 1), shift(*cur, -1)]   # current first: it's the one you want soonest


def label(year: int, season: str) -> str:
    return f"{season.capitalize()} {year}"


async def _related_for(nodes: list[dict], key: str) -> None:
    now = time.time()
    todo = [n for n in nodes
            if now - STORE.related.get(str(n["id"]), {}).get("t", 0) > RELATED_TTL.get(n.get("status"), 7 * 86400)]
    for i, n in enumerate(todo):
        STORE.progress = {"stage": f"Related shows · {key}", "done": i, "total": len(todo)}
        try:
            rel = await mal.related(n["id"])
        except MalError as e:
            STORE.errors["mal"] = str(e)
            continue
        STORE.related[str(n["id"])] = {"t": now, "rel": rel}
        if i % 25 == 24:
            STORE._write("related.json", STORE.related)
    STORE._write("related.json", STORE.related)


def _slim(n: dict) -> dict:
    pic = n.get("main_picture") or {}
    alt = n.get("alternative_titles") or {}
    syn = (n.get("synopsis") or "").strip()
    return {
        "id": n["id"], "title": n.get("title", ""), "title_en": alt.get("en") or "",
        "picture": pic.get("large") or pic.get("medium") or "",
        "media_type": n.get("media_type", ""), "status": n.get("status", ""),
        "start_date": n.get("start_date", ""), "episodes": n.get("num_episodes") or 0,
        "mean": n.get("mean"), "members": n.get("num_list_users") or 0,
        "genres": [g["name"] for g in n.get("genres") or []],
        "studios": [s["name"] for s in n.get("studios") or []],
        "source": n.get("source", ""), "rating": n.get("rating", ""),
        "synopsis": syn[:600] + ("…" if len(syn) > 600 else ""),
    }


async def refresh_season(year: int, season: str) -> None:
    key = f"{year}-{season}"
    STORE.progress = {"stage": f"Season chart · {key}", "done": 0, "total": 0}
    nodes = await mal.season(year, season)
    nodes = [n for n in nodes
             if (n.get("start_season") or {}).get("year") == year
             and (n.get("start_season") or {}).get("season") == season
             and n.get("media_type") in recommend.SHOW_TYPES and n.get("rating") != "rx"]
    await _related_for(nodes, key)
    for n in nodes:
        n["related_anime"] = STORE.related.get(str(n["id"]), {}).get("rel", [])
    ranked = recommend.rank(STORE.taste, nodes)
    STORE.seasons[key] = {
        "year": year, "season": season, "label": label(year, season), "at": time.time(),
        "items": [{**{k: r[k] for k in ("match", "raw", "parts", "reasons", "relation", "on_list")},
                   "anime": _slim(r["anime"])} for r in ranked],
    }
    STORE._write("seasons.json", STORE.seasons)


async def refresh_all() -> None:
    if mal is None or not USER:
        STORE.errors["config"] = "Set MAL_CLIENT_ID and MAL_USERNAME in .env (see docs/anime.md)"
        return
    async with STORE.lock:
        try:
            try:
                STORE.progress = {"stage": "ID mapping", "done": 0, "total": 0}
                STORE.mapping = await load_mapping(DATA / "fribb.json") if not DEMO else demo.MAPPING
                STORE.errors.pop("mapping", None)
            except Exception as e:  # noqa: BLE001
                STORE.errors["mapping"] = f"MAL→TVDB mapping unavailable: {e}"
            STORE.progress = {"stage": "Your MAL list", "done": 0, "total": 0}
            entries = await mal.user_list(USER)
            STORE._set_list(entries, time.time())
            STORE._write("list.json", {"at": STORE.list_at, "entries": entries})
            keys = season_keys()
            for y, s in keys:
                await refresh_season(y, s)
            wanted = {f"{y}-{s}" for y, s in keys}
            STORE.seasons = {k: v for k, v in STORE.seasons.items() if k in wanted}
            STORE._write("seasons.json", STORE.seasons)
            STORE.errors.pop("mal", None)
            STORE.refreshed_at = time.time()
        except MalError as e:
            STORE.errors["mal"] = str(e)
        except Exception as e:  # noqa: BLE001
            STORE.errors["refresh"] = f"{type(e).__name__}: {e}"
        finally:
            STORE.progress = None


async def refresher() -> None:
    while True:
        await refresh_all()
        await asyncio.sleep(REFRESH_S)


# --- Sonarr state per pick --------------------------------------------------

def _target(item: dict, idx: dict) -> dict:
    """What the Sonarr button would do for this pick."""
    a = item["anime"]
    m = STORE.mapping.get(a["id"]) or {}
    if a["media_type"] == "movie":
        return {"kind": "movie", "tmdb": m.get("tmdb_movie")}
    if a["media_type"] not in SERIES_TYPES or not m.get("tvdb"):
        return {"kind": "unmapped"}
    tvdb, season = m["tvdb"], m.get("season")
    rel = item.get("relation") or {}
    continues_seen = rel.get("kind") == "continues" and rel.get("status") in ("completed", "watching")
    if tvdb in idx:
        have = idx[tvdb]
        if season is None or have["seasons"].get(season):
            return {"kind": "in_sonarr", "tvdb": tvdb, "season": season}
        return {"kind": "monitor", "tvdb": tvdb, "season": season}
    return {"kind": "add", "tvdb": tvdb, "season": season if continues_seen else None}


async def _sonarr_index() -> tuple[dict, str | None]:
    if sonarr is None:
        return {}, "SONARR_API_KEY not set"
    try:
        return await sonarr.index(), None
    except SonarrError as e:
        return {}, str(e)


# --- routes -----------------------------------------------------------------

async def page(_: Request):
    return FileResponse(STATIC / "index.html")


async def state(_: Request):
    keys = [f"{y}-{s}" for y, s in season_keys()]
    order = {k: i for i, k in enumerate([keys[2], keys[0], keys[1]])}   # previous, current, next
    seasons = [{"key": k, "label": v["label"], "count": len(v["items"]), "at": v["at"],
                "role": ("current" if k == keys[0] else "next" if k == keys[1] else "previous")}
               for k, v in STORE.seasons.items() if k in order]
    seasons.sort(key=lambda s: order[s["key"]])
    return JSONResponse({
        "user": USER, "demo": DEMO,
        "configured": {"mal": mal is not None and bool(USER), "sonarr": sonarr is not None},
        "list": {"count": STORE.list_count, "at": STORE.list_at},
        "seasons": seasons, "current": keys[0],
        "progress": STORE.progress, "refreshing": STORE.lock.locked(),
        "refreshed_at": STORE.refreshed_at, "errors": STORE.errors,
    })


async def season(request: Request):
    key = request.path_params["key"]
    s = STORE.seasons.get(key)
    if not s:
        return JSONResponse({"error": "unknown season"}, status_code=404)
    idx, err = await _sonarr_index()
    items = [{**it, "sonarr": _target(it, idx)} for it in s["items"]]
    return JSONResponse({"key": key, "label": s["label"], "at": s["at"], "items": items, "sonarr_error": err})


def _guard(request: Request):
    if request.headers.get(WRITE_HEADER) != "1":
        return JSONResponse({"error": "missing X-Anime-Recs header"}, status_code=403)
    return None


async def add_to_sonarr(request: Request):
    if (bad := _guard(request)):
        return bad
    if sonarr is None:
        return JSONResponse({"error": "SONARR_API_KEY not set"}, status_code=503)
    mal_id = request.path_params["mal_id"]
    item = next((it for s in STORE.seasons.values() for it in s["items"] if it["anime"]["id"] == mal_id), None)
    if not item:
        return JSONResponse({"error": "not one of the current picks"}, status_code=404)
    idx, err = await _sonarr_index()
    if err:
        return JSONResponse({"error": err}, status_code=502)
    t = _target(item, idx)
    if t["kind"] not in ("add", "monitor"):
        return JSONResponse({"error": f"nothing to do ({t['kind']})"}, status_code=409)
    try:
        res = await sonarr.add(t["tvdb"], t["season"])
    except SonarrError as e:
        return JSONResponse({"error": str(e)}, status_code=502)
    idx, _ = await _sonarr_index()
    return JSONResponse({**res, "sonarr": _target(item, idx)})


async def refresh_now(request: Request):
    if (bad := _guard(request)):
        return bad
    if STORE.lock.locked():
        return JSONResponse({"error": "a refresh is already running"}, status_code=409)
    asyncio.get_running_loop().create_task(refresh_all())
    return JSONResponse({"ok": True})


async def health(_: Request):
    return PlainTextResponse("ok")


async def lifespan(_app):
    STORE.load()
    task = asyncio.get_running_loop().create_task(refresher())
    yield
    task.cancel()


app = Starlette(
    routes=[
        Route("/", page),
        Route("/api/state", state),
        Route("/api/season/{key}", season),
        Route("/api/sonarr/{mal_id:int}", add_to_sonarr, methods=["POST"]),
        Route("/api/refresh", refresh_now, methods=["POST"]),
        Route("/health", health),
        Mount("/static", StaticFiles(directory=STATIC), name="static"),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), log_level="warning")
