"""
MyAnimeList API v2, read-only, authenticated with a client ID only
(X-MAL-CLIENT-ID). That's enough for public lists, seasonal charts and
anime details; nothing here can change the MAL account.

Requests go out one at a time at least MIN_INTERVAL apart. MAL doesn't
publish a rate limit, so this stays polite and backs off on 429/5xx.
"""

from __future__ import annotations

import asyncio
import time

import httpx

API = "https://api.myanimelist.net/v2"
SEASONS = ("winter", "spring", "summer", "fall")
NODE_FIELDS = ("id,title,alternative_titles,main_picture,start_date,start_season,media_type,"
               "status,num_episodes,mean,num_list_users,genres,studios,synopsis,source,rating")
LIST_FIELDS = "list_status,genres,studios,media_type,start_season"
MIN_INTERVAL = 1.0


class MalError(Exception):
    pass


class Mal:
    def __init__(self, client_id: str):
        self._http = httpx.AsyncClient(timeout=25, headers={"X-MAL-CLIENT-ID": client_id})
        self._lock = asyncio.Lock()
        self._last = 0.0
        self.calls = 0

    async def _get(self, url: str, params: dict | None = None) -> dict:
        err: Exception | None = None
        for attempt in range(4):
            async with self._lock:
                wait = self._last + MIN_INTERVAL - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last = time.monotonic()
            self.calls += 1
            try:
                r = await self._http.get(url, params=params)
            except httpx.HTTPError as e:
                err = e
            else:
                if r.status_code == 200:
                    return r.json()
                if r.status_code in (400, 401, 403):
                    raise MalError(f"MAL refused the request (HTTP {r.status_code}); check MAL_CLIENT_ID and that the list is public")
                if r.status_code == 404:
                    raise MalError(f"MAL has no such resource: {url}")
                err = MalError(f"HTTP {r.status_code}")
            await asyncio.sleep(2 * 2 ** attempt)
        raise MalError(f"MAL unreachable after retries: {err}")

    async def _paged(self, url: str, params: dict) -> list[dict]:
        out: list[dict] = []
        data = await self._get(url, params)
        while True:
            out.extend(data.get("data") or [])
            nxt = (data.get("paging") or {}).get("next")
            if not nxt:
                return out
            data = await self._get(nxt)   # MAL's next link carries the full query

    async def user_list(self, user: str) -> list[dict]:
        return await self._paged(f"{API}/users/{user}/animelist",
                                 {"fields": LIST_FIELDS, "limit": 1000, "nsfw": "true"})

    async def season(self, year: int, season: str) -> list[dict]:
        rows = await self._paged(f"{API}/anime/season/{year}/{season}",
                                 {"fields": NODE_FIELDS, "limit": 500, "nsfw": "true"})
        return [r["node"] for r in rows]

    async def related(self, mal_id: int) -> list[dict]:
        d = await self._get(f"{API}/anime/{mal_id}", {"fields": "related_anime"})
        return [{"node": {"id": r["node"]["id"], "title": r["node"].get("title", "")},
                 "relation_type": r.get("relation_type", "")}
                for r in d.get("related_anime") or []]


def season_of(month: int) -> str:
    return SEASONS[(month - 1) // 3]


def shift(year: int, season: str, n: int) -> tuple[int, str]:
    i = year * 4 + SEASONS.index(season) + n
    return i // 4, SEASONS[i % 4]
