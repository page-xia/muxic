"""选源排序：时长接近度 / 已缓存 / 音质 的优先级。"""
import unittest

from app.music import rank_candidates


def rec(sid, dur, ext="mp3", bitrate=128):
    return {"id": sid, "duration": dur, "ext": ext, "bitrate": bitrate, "size": 1}


class RankCandidatesTests(unittest.TestCase):
    def test_closer_duration_wins_over_lower_score(self):
        far = (3, rec("far", 301))       # 同名同歌手，但其实是另一个版本
        near = (2, rec("near", 130))
        out = rank_candidates([far, near], want=134)
        self.assertEqual([r["id"] for _, r in out], ["near", "far"])

    def test_same_score_prefers_closest_duration(self):
        a = (3, rec("a", 260))
        b = (3, rec("b", 134))
        out = rank_candidates([a, b], want=134)
        self.assertEqual([r["id"] for _, r in out], ["b", "a"])

    def test_cached_beats_better_quality(self):
        flac = (3, rec("flac", 134, "flac", 900))
        mp3 = (3, rec("mp3", 134, "mp3", 128))
        out = rank_candidates([flac, mp3], want=134, cached_ids={"mp3"})
        self.assertEqual([r["id"] for _, r in out], ["mp3", "flac"])

    def test_lossless_preferred_when_nothing_cached(self):
        flac = (3, rec("flac", 134, "flac", 900))
        mp3 = (3, rec("mp3", 134, "mp3", 320))
        out = rank_candidates([mp3, flac], want=134)
        self.assertEqual([r["id"] for _, r in out], ["flac", "mp3"])

    def test_unknown_duration_sorts_after_known(self):
        known = (3, rec("known", 134))
        unknown = (3, rec("unknown", 0))
        out = rank_candidates([unknown, known], want=134)
        self.assertEqual([r["id"] for _, r in out], ["known", "unknown"])

    def test_far_candidate_is_kept_as_fallback(self):
        far = (3, rec("far", 600))
        out = rank_candidates([far], want=134)
        self.assertEqual([r["id"] for _, r in out], ["far"], "差得远也不能丢，只能排后面")

    def test_without_expected_duration_keeps_score_order(self):
        a = (3, rec("a", 10))
        b = (2, rec("b", 300))
        out = rank_candidates([b, a], want=0)
        self.assertEqual([r["id"] for _, r in out], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
