"""
Taste profile and seasonal ranking.

Every input is a plain dict in MyAnimeList API v2 shape, so this module has no
I/O and is easy to test:

  list entry  {"node": {"id", "title", "genres": [{"name"}], "studios": [{"name"}],
               "media_type", ...}, "list_status": {"status", "score"}}
  candidate   a season node (same "node" fields plus "mean", "num_list_users",
              "rating", ...) with "related_anime": [{"node": {"id", "title"},
              "relation_type"}] merged in from the detail endpoint.

MAL's v2 "genres" list already includes themes and demographics (Isekai,
Shounen, ...), so one feature space covers all of them.

The score is a sum of explainable parts, and each part that moves the score
noticeably becomes a reason shown on the card:

  relation   continues something you completed (big +), something you
             dropped (big -), or something you haven't seen (-)
  studio     your smoothed average for the studio vs. your overall average
  genres     the same, averaged over the show's genres
  community  MAL's mean score once the show has one, plus a small
             popularity nudge
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

SMOOTH_K = 4.0          # pseudo-count pulling small samples toward "no opinion"
DROPPED_DEFAULT = 3.0   # value of an unscored drop
DROPPED_CAP = 4.0       # a scored drop counts as at most this

# relation_type on a candidate describes the RELATED entry relative to the
# candidate: "prequel" means the candidate continues that entry.
CONTINUES = {"prequel", "parent_story", "full_story"}
CLOSE = {"alternative_version", "alternative_setting", "side_story", "spin_off", "sequel"}

SHOW_TYPES = {"tv", "ona", "movie", "ova", "special", "tv_special"}

W_GENRE = 2.0
W_STUDIO = 1.2


def entry_value(status: str, score: int, mean: float) -> float | None:
    """How much the user liked an entry, on the 1-10 scale, or None for no signal."""
    if status == "dropped":
        return min(float(score), DROPPED_CAP) if score else DROPPED_DEFAULT
    if score:
        return float(score)
    if status in ("completed", "watching"):
        return mean
    return None   # plan_to_watch / on_hold say nothing about taste


@dataclass
class Stat:
    n: int = 0
    dev: float = 0.0       # sum of (value - user mean)
    drops: int = 0
    scored: list = field(default_factory=list)

    def affinity(self) -> float:
        return self.dev / (self.n + SMOOTH_K)

    def avg(self) -> float | None:
        return sum(self.scored) / len(self.scored) if self.scored else None


@dataclass
class Taste:
    mean: float             # mean of entry values (drops included): the zero line for affinities
    score_mean: float       # mean of the scores you gave: the yardstick for "you gave it 9"
    entries: dict           # mal id -> {"status", "score", "title"}
    genres: dict            # name -> Stat
    studios: dict           # name -> Stat


def build_taste(user_list: list[dict]) -> Taste:
    scores = [e["list_status"].get("score") or 0 for e in user_list]
    scored = [s for s in scores if s]
    score_mean = sum(scored) / len(scored) if scored else 7.0

    # Deviations are measured from the mean of the same values they're built
    # from (drops count as ~3). Measuring from the plain score mean would put
    # nearly every genre below zero, because drops pull every bucket down.
    values = {}
    for e in user_list:
        ls = e["list_status"]
        v = entry_value(ls.get("status", ""), ls.get("score") or 0, score_mean)
        if v is not None:
            values[e["node"]["id"]] = v
    mean = sum(values.values()) / len(values) if values else score_mean

    entries, genres, studios = {}, {}, {}
    for e in user_list:
        node, ls = e["node"], e["list_status"]
        status, score = ls.get("status", ""), ls.get("score") or 0
        entries[node["id"]] = {"status": status, "score": score, "title": node.get("title", "")}
        v = values.get(node["id"])
        if v is None:
            continue
        for bucket, key in ((genres, "genres"), (studios, "studios")):
            for item in node.get(key) or []:
                st = bucket.setdefault(item["name"], Stat())
                st.n += 1
                st.dev += v - mean
                st.drops += status == "dropped"
                if score and status != "dropped":
                    st.scored.append(score)
    return Taste(mean, score_mean, entries, genres, studios)


def _relation(taste: Taste, related: list[dict]) -> tuple[float, dict | None]:
    """Strongest relation signal and its reason."""
    best, why = 0.0, None
    for rel in related or []:
        rtype = rel.get("relation_type", "")
        rid, rtitle = rel["node"]["id"], rel["node"].get("title", "")
        e = taste.entries.get(rid)
        if rtype in CONTINUES:
            if e is None:
                s, text = -1.5, f"Continues {rtitle}, which isn't on your list"
            elif e["status"] == "dropped":
                s, text = -3.0, f"Continues {rtitle}, which you dropped"
            elif e["status"] in ("completed", "watching"):
                v = e["score"] or taste.score_mean
                s = 2.5 + 0.6 * (v - taste.score_mean)
                text = f"Continues {rtitle}" + (f" (you gave it {e['score']})" if e["score"] else " (completed)")
            else:
                s, text = -0.5, f"Continues {rtitle}, still on your Plan to Watch"
        elif rtype in CLOSE and e is not None:
            if e["status"] == "dropped":
                s, text = -1.5, f"Related to {rtitle}, which you dropped"
            elif e["status"] in ("completed", "watching"):
                v = e["score"] or taste.score_mean
                s = 0.8 + 0.3 * (v - taste.score_mean)
                text = f"Related to {rtitle}" + (f" (you gave it {e['score']})" if e["score"] else "")
            else:
                continue
        else:
            continue
        # a continuation beats a loose relation; otherwise keep the biggest move
        if why is None or (rtype in CONTINUES and why["kind"] != "continues") or (
            (rtype in CONTINUES) == (why["kind"] == "continues") and abs(s) > abs(best)
        ):
            best = s
            why = {"kind": "continues" if rtype in CONTINUES else "related", "text": text,
                   "rid": rid, "status": e["status"] if e else None}
    return best, why


def _fmt_avg(st: Stat) -> str:
    a = st.avg()
    return f"you average {a:.1f} over {len(st.scored)}" if a is not None else f"{st.n} on your list"


def score_candidate(taste: Taste, cand: dict) -> dict:
    reasons: list[tuple[float, str, str]] = []   # (weight, sign, text)

    rel, rel_why = _relation(taste, cand.get("related_anime") or [])
    if rel_why:
        reasons.append((abs(rel), "+" if rel > 0 else "-", rel_why["text"]))

    # studio: average affinity of the show's studios
    st_parts = [(s["name"], taste.studios.get(s["name"])) for s in cand.get("studios") or []]
    known = [(n, st) for n, st in st_parts if st]
    studio = sum(st.affinity() for _, st in known) / len(known) if known else 0.0
    for n, st in known:
        a = st.affinity()
        if a > 0.15 and st.n >= 3:
            reasons.append((W_STUDIO * a, "+", f"{n}: {_fmt_avg(st)}"))
        elif a < -0.15 and st.n >= 3:
            txt = f"{n}: you dropped {st.drops} of {st.n}" if st.drops else f"{n}: {_fmt_avg(st)}"
            reasons.append((W_STUDIO * -a, "-", txt))

    # genres: mean affinity; strongest likes/dislikes become reasons
    g_parts = [(g["name"], taste.genres.get(g["name"])) for g in cand.get("genres") or []]
    g_aff = [(n, st.affinity(), st) for n, st in g_parts if st]
    genre = sum(a for _, a, _ in g_aff) / len(g_parts) if g_parts else 0.0
    likes = sorted([x for x in g_aff if x[1] > 0.12 and x[2].n >= 5], key=lambda x: -x[1])[:2]
    dislikes = sorted([x for x in g_aff if x[1] < -0.12 and x[2].n >= 5], key=lambda x: x[1])[:2]
    if likes:
        reasons.append((W_GENRE * sum(a for _, a, _ in likes) / 2, "+",
                        " · ".join(n for n, _, _ in likes) + ": genres you rate highly"))
    if dislikes:
        reasons.append((W_GENRE * -sum(a for _, a, _ in dislikes) / 2, "-",
                        " · ".join(n for n, _, _ in dislikes) + ": genres you tend to drop or rate low"))

    mean = cand.get("mean")
    community = max(-1.5, min(1.5, (mean - 7.0) * 0.6)) if mean else 0.0
    members = cand.get("num_list_users") or 0
    pop = max(-0.5, min(0.5, (math.log10(members + 1) - 4.5) * 0.3))
    if mean and abs(community) >= 0.4:
        reasons.append((abs(community), "+" if community > 0 else "-", f"MAL score {mean:.2f}"))

    raw = rel + W_GENRE * genre + W_STUDIO * studio + community + pop
    match = round(100 / (1 + math.exp(-(raw - 0.2) * 1.4)))

    reasons.sort(key=lambda r: -r[0])
    return {
        "match": match,
        "raw": round(raw, 3),
        "parts": {"relation": round(rel, 2), "genre": round(W_GENRE * genre, 2),
                  "studio": round(W_STUDIO * studio, 2), "community": round(community + pop, 2)},
        "reasons": [{"sign": s, "text": t} for _, s, t in reasons[:4]],
        "relation": rel_why,
    }


def rank(taste: Taste, candidates: list[dict]) -> list[dict]:
    """Score a season's candidates, skipping ones already completed or dropped."""
    out = []
    for c in candidates:
        if c.get("media_type") not in SHOW_TYPES or c.get("rating") == "rx":
            continue
        mine = taste.entries.get(c["id"])
        if mine and mine["status"] in ("completed", "dropped"):
            continue
        r = score_candidate(taste, c)
        r["on_list"] = mine["status"] if mine else None
        out.append((r, c))
    out.sort(key=lambda rc: -rc[0]["raw"])
    return [{**r, "anime": c} for r, c in out]
