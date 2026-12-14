"""
MAL -> TVDB mapping (Fribb/anime-lists) and the one Sonarr write this app does:
add a series as type Anime, or start monitoring one season of a series that's
already there.

  add       GET series/lookup?term=tvdb:N, then POST series with the anime
            quality profile and root folder. A continuation of something you
            completed adds just that TVDB season; anything else adds every
            season. Either way Sonarr searches right away.
  monitor   series already in Sonarr: mark the season monitored (PUT series)
            and start a SeasonSearch.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx

FRIBB_URL = "https://raw.githubusercontent.com/Fribb/anime-lists/master/anime-list-full.json"
FRIBB_MAX_AGE = 86400


class SonarrError(Exception):
    pass


def _compact(raw: list[dict]) -> dict[int, dict]:
    out = {}
    for x in raw:
        mal = x.get("mal_id")
        if not isinstance(mal, int):
            continue
        tmdb = x.get("themoviedb_id") or {}
        out[mal] = {
            "tvdb": x.get("tvdb_id") if isinstance(x.get("tvdb_id"), int) else None,
            "season": (x.get("season") or {}).get("tvdb"),
            "tmdb_movie": tmdb.get("movie") if isinstance(tmdb, dict) else None,
        }
    return out


async def load_mapping(cache: Path) -> dict[int, dict]:
    """MAL id -> {tvdb, season, tmdb_movie}; re-downloaded once a day."""
    if cache.exists() and time.time() - cache.stat().st_mtime < FRIBB_MAX_AGE:
        return {int(k): v for k, v in json.loads(cache.read_text()).items()}
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
            r = await c.get(FRIBB_URL)
            r.raise_for_status()
            mapping = _compact(r.json())
    except Exception:
        if cache.exists():   # stale beats nothing
            return {int(k): v for k, v in json.loads(cache.read_text()).items()}
        raise
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(mapping))
    tmp.replace(cache)
    return mapping


class Sonarr:
    def __init__(self, url: str, api_key: str, root: str, profile: str):
        self.root, self.profile = root, profile
        self._http = httpx.AsyncClient(base_url=url.rstrip("/") + "/api/v3", timeout=30,
                                       headers={"X-Api-Key": api_key})
        self._index: dict[int, dict] = {}
        self._index_at = 0.0

    async def _req(self, method: str, path: str, **kw):
        try:
            r = await self._http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise SonarrError(f"Sonarr unreachable: {e}") from e
        if r.status_code >= 400:
            detail = r.text[:300]
            try:
                body = r.json()
                if isinstance(body, list) and body and isinstance(body[0], dict):
                    detail = "; ".join(str(x.get("errorMessage", x)) for x in body)
                elif isinstance(body, dict):
                    detail = str(body.get("message") or body)
            except ValueError:
                pass
            raise SonarrError(f"Sonarr {method} {path}: HTTP {r.status_code}: {detail}")
        return r.json() if r.content else None

    async def index(self, max_age: float = 60) -> dict[int, dict]:
        """tvdbId -> {"id", "title", "seasons": {n: monitored}}."""
        if time.monotonic() - self._index_at > max_age:
            series = await self._req("GET", "/series")
            self._index = {s["tvdbId"]: {"id": s["id"], "title": s["title"],
                                         "seasons": {x["seasonNumber"]: x["monitored"] for x in s.get("seasons", [])}}
                           for s in series}
            self._index_at = time.monotonic()
        return self._index

    async def _profile_id(self) -> int:
        profiles = await self._req("GET", "/qualityprofile")
        want = self.profile.strip().lower()
        for p in profiles:
            if (want and p["name"].lower() == want) or (not want and "anime" in p["name"].lower()):
                return p["id"]
        names = ", ".join(p["name"] for p in profiles)
        raise SonarrError(f"No Sonarr quality profile {'named ' + repr(self.profile) if want else 'with anime in its name'} "
                          f"(have: {names}). Set ANIME_QUALITY_PROFILE or sync one with Profilarr.")

    async def _check_root(self) -> None:
        roots = [r["path"].rstrip("/") for r in await self._req("GET", "/rootfolder")]
        if self.root.rstrip("/") not in roots:
            raise SonarrError(f"{self.root} isn't a Sonarr root folder yet (have: {', '.join(roots) or 'none'}). "
                              "Add it under Settings > Media Management > Root Folders.")

    async def _monitor_season(self, series_id: int, season: int) -> None:
        s = await self._req("GET", f"/series/{series_id}")
        found = False
        for x in s.get("seasons", []):
            if x["seasonNumber"] == season:
                x["monitored"] = found = True
        if not found:
            raise SonarrError(f"TVDB has no season {season} for {s['title']} yet; try again once it's listed")
        s["monitored"] = True
        await self._req("PUT", f"/series/{series_id}", json=s)
        await self._req("POST", "/command", json={"name": "SeasonSearch", "seriesId": series_id, "seasonNumber": season})

    async def add(self, tvdb_id: int, season: int | None) -> dict:
        """season=None adds every season; a number adds/monitors just that one."""
        idx = await self.index(max_age=0)
        if tvdb_id in idx:
            have = idx[tvdb_id]
            if season is None or have["seasons"].get(season):
                return {"result": "exists", "title": have["title"]}
            await self._monitor_season(have["id"], season)
            self._index_at = 0
            return {"result": "monitored", "title": have["title"], "season": season}

        found = await self._req("GET", "/series/lookup", params={"term": f"tvdb:{tvdb_id}"})
        item = next((s for s in found or [] if s.get("tvdbId") == tvdb_id), None)
        if not item:
            raise SonarrError(f"Sonarr can't find TVDB id {tvdb_id}")
        await self._check_root()
        if season is not None:
            # "skip" = keep the season flags sent here; Sonarr's own search then
            # runs after it has fetched the episode list (no race with a manual
            # SeasonSearch on a series that has no episodes yet)
            seasons = item.get("seasons") or []
            if not any(x["seasonNumber"] == season for x in seasons):
                raise SonarrError(f"TVDB has no season {season} for {item.get('title')} yet; try again once it's listed")
            for x in seasons:
                x["monitored"] = x["seasonNumber"] == season
        item.update({
            "qualityProfileId": await self._profile_id(),
            "rootFolderPath": self.root,
            "seriesType": "anime",
            "monitored": True,
            "seasonFolder": True,
            "monitorNewItems": "all",
            "addOptions": {"monitor": "all" if season is None else "skip",
                           "searchForMissingEpisodes": True,
                           "searchForCutoffUnmetEpisodes": False},
        })
        added = await self._req("POST", "/series", json=item)
        self._index_at = 0
        return {"result": "added", "title": added["title"], "season": season}
