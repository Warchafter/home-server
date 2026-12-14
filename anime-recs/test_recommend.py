"""python -m unittest test_recommend  (no network, no server)"""

import unittest

import recommend as R
from mal import season_of, shift


def entry(i, status, score=0, genres=(), studios=()):
    return {"node": {"id": i, "title": f"Show {i}", "genres": [{"name": g} for g in genres],
                     "studios": [{"name": s} for s in studios], "media_type": "tv"},
            "list_status": {"status": status, "score": score}}


def cand(i, genres=(), studios=(), related=(), mean=None, media_type="tv"):
    return {"id": i, "title": f"New {i}", "genres": [{"name": g} for g in genres],
            "studios": [{"name": s} for s in studios], "media_type": media_type, "mean": mean,
            "num_list_users": 50_000,
            "related_anime": [{"node": {"id": rid, "title": f"Show {rid}"}, "relation_type": t} for rid, t in related]}


LIST = (
    [entry(i, "completed", 9, ["Suspense"], ["Good Studio"]) for i in range(1, 9)]
    + [entry(i, "dropped", 0, ["Ecchi"], ["Bad Studio"]) for i in range(9, 17)]
    + [entry(i, "completed", 7, ["Action"], ["Mid Studio"]) for i in range(17, 25)]
    + [entry(30, "plan_to_watch", 0, ["Suspense"])]
)


class TasteTests(unittest.TestCase):
    def setUp(self):
        self.t = R.build_taste(LIST)

    def test_entry_value(self):
        self.assertEqual(R.entry_value("dropped", 0, 7.5), R.DROPPED_DEFAULT)
        self.assertEqual(R.entry_value("dropped", 8, 7.5), R.DROPPED_CAP)
        self.assertEqual(R.entry_value("completed", 0, 7.5), 7.5)
        self.assertIsNone(R.entry_value("plan_to_watch", 0, 7.5))

    def test_affinity_signs(self):
        self.assertGreater(self.t.genres["Suspense"].affinity(), 0)
        self.assertLess(self.t.genres["Ecchi"].affinity(), 0)
        self.assertGreater(self.t.studios["Good Studio"].affinity(), self.t.studios["Mid Studio"].affinity())
        self.assertNotIn("Suspense", {k for k, v in self.t.genres.items() if v.n > 8})  # PTW adds no signal

    def test_liked_beats_disliked(self):
        good = R.score_candidate(self.t, cand(100, ["Suspense"], ["Good Studio"]))
        bad = R.score_candidate(self.t, cand(101, ["Ecchi"], ["Bad Studio"]))
        self.assertGreater(good["raw"], bad["raw"])
        self.assertEqual(good["reasons"][0]["sign"], "+")
        self.assertEqual(bad["reasons"][0]["sign"], "-")

    def test_continuations(self):
        seen = R.score_candidate(self.t, cand(102, related=[(1, "prequel")]))
        dropped = R.score_candidate(self.t, cand(103, related=[(9, "prequel")]))
        unseen = R.score_candidate(self.t, cand(104, related=[(999, "prequel")]))
        self.assertEqual(seen["relation"]["kind"], "continues")
        self.assertEqual(seen["relation"]["status"], "completed")
        self.assertGreater(seen["raw"], unseen["raw"])
        self.assertGreater(unseen["raw"], dropped["raw"])
        self.assertIn("you gave it 9", seen["reasons"][0]["text"])

    def test_continuation_beats_loose_relation(self):
        r = R.score_candidate(self.t, cand(105, related=[(2, "side_story"), (9, "prequel")]))
        self.assertEqual(r["relation"]["rid"], 9)   # the drop it continues, not the side story

    def test_rank_skips_seen_and_rx(self):
        cands = [cand(1), cand(9), cand(200), {**cand(201), "rating": "rx"}, cand(202, media_type="music"), cand(30)]
        ids = [r["anime"]["id"] for r in R.rank(self.t, cands)]
        self.assertEqual(sorted(ids), [30, 200])
        self.assertEqual(next(r for r in R.rank(self.t, cands) if r["anime"]["id"] == 30)["on_list"], "plan_to_watch")


class SeasonTests(unittest.TestCase):
    def test_season_math(self):
        self.assertEqual(season_of(1), "winter")
        self.assertEqual(season_of(12), "fall")
        self.assertEqual(shift(2026, "fall", 1), (2027, "winter"))
        self.assertEqual(shift(2027, "winter", -1), (2026, "fall"))


if __name__ == "__main__":
    unittest.main()
