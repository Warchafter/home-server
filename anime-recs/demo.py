"""
Synthetic MAL + Sonarr for working on the UI away from the server (DEMO=1).
Not copied into the image.

DEMO_LIST may point at a JSON file holding a real list in MAL's
/users/{name}/animelist shape ({"node", "list_status"} rows) so the taste
profile and relation reasons look realistic. Without it a small made-up
list is used. Season charts are always made up, and a few shows are wired
as sequels of entries on the list.
"""

from __future__ import annotations

import asyncio
import json
import os
import random

GENRES = ["Action", "Adventure", "Comedy", "Drama", "Fantasy", "Sci-Fi", "Suspense", "Mystery",
          "Romance", "Supernatural", "Slice of Life", "Horror", "Sports", "Isekai", "Shounen",
          "Seinen", "Psychological", "School", "Mecha", "Ecchi", "Gore", "Military", "Idols (Female)"]
STUDIOS = ["MAPPA", "Madhouse", "Bones", "ufotable", "A-1 Pictures", "J.C.Staff", "8bit", "Shaft",
           "Wit Studio", "CloverWorks", "Kyoto Animation", "Trigger", "Production I.G", "Lerche"]
WORDS = ["Crimson", "Hollow", "Starfall", "Iron", "Paper", "Midnight", "Glass", "Wandering", "Silent",
         "Ember", "Azure", "Last", "Clockwork", "Moonlit", "Broken", "Frost", "Neon", "Gilded"]
NOUNS = ["Blade", "Garden", "Saga", "Requiem", "Frontier", "Academy", "Witch", "Detective", "Kingdom",
         "Circuit", "Pilgrim", "Signal", "Covenant", "Harbor", "Atlas", "Dungeon", "Orchestra"]

MAPPING: dict[int, dict] = {}


def _small_list() -> list[dict]:
    rng = random.Random(1)
    out = []
    for i in range(120):
        status = rng.choices(["completed", "dropped", "plan_to_watch"], [70, 20, 10])[0]
        score = 0 if status == "plan_to_watch" else rng.choice([0, 5, 6, 7, 8, 8, 9, 9, 10])
        out.append({"node": {"id": 900000 + i, "title": f"{rng.choice(WORDS)} {rng.choice(NOUNS)}",
                             "genres": [{"name": g} for g in rng.sample(GENRES, 3)],
                             "studios": [{"name": rng.choice(STUDIOS)}], "media_type": "tv"},
                    "list_status": {"status": status, "score": score}})
    return out


def _load_list() -> list[dict]:
    path = os.environ.get("DEMO_LIST")
    if path:
        with open(path) as f:
            return json.load(f)
    return _small_list()


class FakeMal:
    def __init__(self) -> None:
        self._list = _load_list()
        self._related: dict[int, list] = {}

    async def user_list(self, user: str) -> list[dict]:
        await asyncio.sleep(0.2)
        return self._list

    async def season(self, year: int, season: str) -> list[dict]:
        rng = random.Random(f"{year}{season}")
        done = [e for e in self._list if e["list_status"]["status"] == "completed" and e["list_status"]["score"] >= 8]
        dropped = [e for e in self._list if e["list_status"]["status"] == "dropped"]
        upcoming = (year, season) > (2026, "fall") if season != "fall" else year > 2026
        nodes = []
        for i in range(36):
            mid = hash((year, season, i)) % 10_000_000 + 60_000_000
            title = f"{rng.choice(WORDS)} {rng.choice(NOUNS)}"
            rel = []
            if i < 4 and done:
                base = rng.choice(done)["node"]
                title = f"{base['title']} Season {rng.randint(2, 4)}"
                rel = [{"node": {"id": base["id"], "title": base["title"]}, "relation_type": "prequel"}]
            elif i == 4 and dropped:
                base = rng.choice(dropped)["node"]
                title = f"{base['title']}: The Movie"
                rel = [{"node": {"id": base["id"], "title": base["title"]}, "relation_type": "parent_story"}]
            elif i == 5:
                rel = [{"node": {"id": 999_999_999, "title": "Some Older Show"}, "relation_type": "prequel"}]
            mtype = "movie" if i in (4, 17) else rng.choices(["tv", "ona", "ova"], [80, 15, 5])[0]
            nodes.append({
                "id": mid, "title": title, "alternative_titles": {"en": ""},
                "main_picture": {}, "start_date": f"{year}-{['01', '04', '07', '10'][['winter', 'spring', 'summer', 'fall'].index(season)]}-{rng.randint(1, 28):02d}",
                "start_season": {"year": year, "season": season}, "media_type": mtype,
                "status": "not_yet_aired" if upcoming else "currently_airing",
                "num_episodes": 0 if upcoming else rng.choice([12, 13, 24, 25]),
                "mean": None if upcoming else round(rng.uniform(6.2, 8.9), 2),
                "num_list_users": rng.randint(3_000, 900_000),
                "genres": [{"name": g} for g in rng.sample(GENRES, rng.randint(2, 4))],
                "studios": [{"name": rng.choice(STUDIOS)}],
                "synopsis": "A made-up show for demo mode. " * rng.randint(2, 6),
                "source": rng.choice(["manga", "light_novel", "original", "web_manga"]), "rating": "pg_13",
            })
            self._related[mid] = rel
            MAPPING[mid] = {"tvdb": 400000 + i if i % 7 else None,
                            "season": int(title.rsplit(" ", 1)[-1]) if " Season " in title else 1,
                            "tmdb_movie": 700000 + i if mtype == "movie" else None}
        return nodes

    async def related(self, mal_id: int) -> list[dict]:
        await asyncio.sleep(0.01)
        return self._related.get(mal_id, [])


class FakeSonarr:
    def __init__(self) -> None:
        self._series: dict[int, dict] = {400002: {"id": 1, "title": "Already Here", "seasons": {1: True}}}

    async def index(self, max_age: float = 60) -> dict[int, dict]:
        return self._series

    async def add(self, tvdb_id: int, season: int | None) -> dict:
        await asyncio.sleep(0.6)
        s = self._series.setdefault(tvdb_id, {"id": len(self._series) + 1, "title": f"tvdb {tvdb_id}", "seasons": {}})
        for n in ([season] if season is not None else [1, 2, 3, 4]):
            s["seasons"][n] = True
        return {"result": "added", "title": s["title"], "season": season}
