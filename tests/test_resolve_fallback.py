"""歌名清洗与退化搜索关键词：导入歌单里歌手字段常常是脏的（群星/未知/空）。

线上现象（2026-12-10）：/api/resolve 有 404，容器重启又冲掉了日志，查不到具体是哪几首。
这里只测纯函数，保证第一次搜不到时会用「歌名」「去版本说明的歌名」再试。
"""
import unittest

from app import music


class FallbackQueryTests(unittest.TestCase):
    def test_strips_bracket_versions_and_feat(self):
        self.assertEqual(music._clean_title("晴天 (Live)"), "晴天")
        self.assertEqual(music._clean_title("红一叶【现场版】"), "红一叶")
        self.assertEqual(music._clean_title("Song feat. Someone"), "Song")
        self.assertEqual(music._clean_title("Song (Remastered 2011) - Live"), "Song")
        self.assertEqual(music._clean_title(""), "")

    def test_fallback_drops_singers_first(self):
        self.assertEqual(music._fallback_queries("晴天", "周杰伦")[0], ("晴天", ""))

    def test_fallback_strips_version_suffix(self):
        out = music._fallback_queries("晴天 (Live)", "周杰伦")
        self.assertIn(("晴天", "周杰伦"), out)
        self.assertIn(("晴天", ""), out)

    def test_no_duplicate_when_title_is_clean(self):
        out = music._fallback_queries("晴天", "")
        self.assertEqual(out, [], "干净标题且没有歌手时不需要退化重试")


class VersionFilterTests(unittest.TestCase):
    """伴奏/翻唱/串烧不该被当成「这首歌」；只是标题包含时歌手必须对上。"""

    def setUp(self):
        # resolve() 有按 (歌名, 歌手, 时长) 的进程内缓存，测试之间要清掉
        music._resolve_cache.clear()

    def test_suspicious_marks(self):
        self.assertTrue(music._suspicious({"name": "晴天(伴奏)"}, "晴天"))
        self.assertTrue(music._suspicious({"name": "晴天", "album": "纯音乐钢琴版"}, "晴天"))
        self.assertTrue(music._suspicious({"name": "偏爱 + 此生不换 + 生生世世爱"}, "此生不换"))
        self.assertTrue(music._suspicious({"name": "Off Vocal 晴天"}, "晴天"))
        self.assertFalse(music._suspicious({"name": "晴天"}, "晴天"))
        self.assertFalse(music._suspicious({"name": "晴天(伴奏)"}, "晴天(伴奏)"),
                         "用户收藏的就是伴奏时不能过滤")

    def test_resolve_prefers_real_track_over_accompaniment(self):
        from unittest import mock
        def rec(sid, name, dur, album=""):
            return {"id": sid, "name": name, "singers": "青鸟飞鱼", "album": album,
                    "ext": "flac", "size": 1, "size_text": "1MB", "duration": dur,
                    "cover": "", "source": "bodian", "source_label": "波点",
                    "bitrate": 900, "lyric": "", "url": "http://x", "headers": {}, "ts": 0}
        cands = [rec("bad", "此生不换(伴奏)", 265), rec("medley", "偏爱 + 此生不换", 376),
                 rec("good", "此生不换", 265)]
        with mock.patch.object(music, "_fast_search", lambda src, kw: list(cands)),              mock.patch.object(music, "_audio_ok", lambda r: True),              mock.patch.object(music, "_remember", lambda r: None),              mock.patch.object(music, "public", lambda r, include_lyric=False: {"id": r["id"], "name": r["name"]}):
            out = music.resolve("此生不换", "青鸟飞鱼", want=265)
        self.assertEqual(out["id"], "good")

    def test_contains_match_requires_artist(self):
        from unittest import mock
        def rec(sid, name, singers):
            return {"id": sid, "name": name, "singers": singers, "album": "", "ext": "mp3",
                    "size": 1, "size_text": "", "duration": 200, "cover": "", "source": "bodian",
                    "source_label": "波点", "bitrate": 320, "lyric": "", "url": "http://x",
                    "headers": {}, "ts": 0}
        cands = [rec("cover", "此生不换 (翻唱版) 完整", "某翻唱"),
                 rec("partial", "此生不换 电视剧片尾", "别的歌手")]
        with mock.patch.object(music, "_fast_search", lambda src, kw: list(cands)),              mock.patch.object(music, "_audio_ok", lambda r: True),              mock.patch.object(music, "_remember", lambda r: None),              mock.patch.object(music, "public", lambda r, include_lyric=False: {"id": r["id"]}),              mock.patch.object(music, "_resolve_netease", lambda *a, **k: None):
            self.assertIsNone(music.resolve("此生不换", "青鸟飞鱼", want=265))


class DurationGateTests(unittest.TestCase):
    """时长差太远就不是同一轨：先等更像的版本，实在没有才兜底。"""

    def setUp(self):
        music._resolve_cache.clear()

    def test_close_enough_boundaries(self):
        self.assertTrue(music._close_enough({"duration": 265}, 265))
        self.assertTrue(music._close_enough({"duration": 273}, 265))
        self.assertFalse(music._close_enough({"duration": 359}, 265))
        self.assertTrue(music._close_enough({"duration": 0}, 0), "没有 want 时不设门")
        self.assertFalse(music._close_enough({"duration": 0}, 265), "候选没时长不算对得上")

    def test_waits_for_matching_duration_instead_of_first_reply(self):
        import time
        from unittest import mock

        def rec(sid, name, singers, dur):
            return {"id": sid, "name": name, "singers": singers, "album": "", "ext": "mp3",
                    "size": 1, "size_text": "", "duration": dur, "cover": "", "source": "bodian",
                    "source_label": "", "bitrate": 320, "lyric": "", "url": "http://x",
                    "headers": {}, "ts": 0}
        wrong = rec("wrong", "海底", "一支榴莲&攀娘", 167)
        good = rec("good", "海底", "一支榴莲", 256)

        def fake_search(src, kw):
            if src == "kuwo":
                time.sleep(0.35)
                return [good]
            return [wrong]

        with mock.patch.object(music, "_pick_sources", lambda all_sources, warm=False: ["bodian", "kuwo"]),              mock.patch.object(music, "_fast_search", fake_search),              mock.patch.object(music, "_audio_ok", lambda r: True),              mock.patch.object(music, "_remember", lambda r: None),              mock.patch.object(music, "public", lambda r, include_lyric=False: {"id": r["id"]}):
            out = music.resolve("海底", "一支榴莲", want=256)
        self.assertEqual(out["id"], "good")

    def test_falls_back_when_nothing_matches_duration(self):
        from unittest import mock

        def rec(sid, name, dur):
            return {"id": sid, "name": name, "singers": "某人", "album": "", "ext": "mp3",
                    "size": 1, "size_text": "", "duration": dur, "cover": "", "source": "bodian",
                    "source_label": "", "bitrate": 320, "lyric": "", "url": "http://x",
                    "headers": {}, "ts": 0}
        only = rec("far", "冷门歌", 322)
        with mock.patch.object(music, "_pick_sources", lambda all_sources, warm=False: ["bodian"]),              mock.patch.object(music, "_fast_search", lambda src, kw: [only] if src == "bodian" else []),              mock.patch.object(music, "_audio_ok", lambda r: True),              mock.patch.object(music, "_remember", lambda r: None),              mock.patch.object(music, "public", lambda r, include_lyric=False: {"id": r["id"]}):
            out = music.resolve("冷门歌", "", want=240)
        self.assertEqual(out["id"], "far", "长度差得远但仍是完整版时，兜底还要能播")


class AccompanimentDetectionTests(unittest.TestCase):
    """伴奏常常标题干净、只是没词：用「这首歌本应有词」反过来识别它。"""

    def setUp(self):
        music._resolve_cache.clear()
        music._lyric_probe.clear()

    def test_switches_to_vocal_version_when_candidate_has_no_lyric(self):
        from unittest import mock
        rec = {"id": "inst", "name": "棉花糖", "singers": "至上励合", "lyric": "", "duration": 238}
        with mock.patch.object(music, "_song_has_lyrics", lambda n, s, w=0: True),              mock.patch.object(music, "_resolve_netease",
                               mock.MagicMock(return_value={"id": "ne", "name": "棉花糖", "singers": "至上励合",
                                                            "duration": 228, "lyric": "词" * 100})) as m:
            out = music._try_vocal(rec, "棉花糖", "至上励合", 228, ())
        self.assertEqual(out["id"], "ne")
        self.assertIn("inst", m.call_args.kwargs.get("exclude_sids", ()), "要排除掉伴奏那个候选")

    def test_keeps_candidate_when_song_really_has_no_lyrics(self):
        from unittest import mock
        rec = {"id": "ost", "name": "雨空", "singers": "某乐团", "lyric": "", "duration": 200}
        with mock.patch.object(music, "_song_has_lyrics", lambda n, s, w=0: False),              mock.patch.object(music, "_resolve_netease",
                               mock.MagicMock(return_value={"id": "ne", "lyric": "x" * 99})) as m:
            self.assertIsNone(music._try_vocal(rec, "雨空", "某乐团", 200, ()))
        m.assert_not_called()

    def test_switches_when_main_source_only_has_cover(self):
        from unittest import mock
        rec = {"id": "cover", "name": "再度重相逢", "singers": "孙露", "lyric": "词" * 60, "duration": 210}
        alt = {"id": "ne", "name": "再度重相逢", "singers": "伍佰 & China Blue",
               "duration": 209, "lyric": "词" * 200}
        with mock.patch.object(music, "_resolve_netease", mock.MagicMock(return_value=alt)):
            out = music._try_vocal(rec, "再度重相逢", "伍佰", 209, ())
        self.assertEqual(out["id"], "ne", "歌手不对时应该改用网易云那条正版")

    def test_keeps_candidate_when_it_has_lyrics(self):
        rec = {"id": "ok", "name": "晴天", "singers": "周杰伦", "lyric": "故事的小黄花" * 10, "duration": 269}
        self.assertIsNone(music._try_vocal(rec, "晴天", "周杰伦", 269, ()))

    def test_does_nothing_without_want(self):
        rec = {"id": "x", "name": "棉花糖", "singers": "至上励合", "lyric": "", "duration": 238}
        self.assertIsNone(music._try_vocal(rec, "棉花糖", "至上励合", 0, ()),
                          "没有标称时长时不做这个判断，避免无谓的网易云请求")


class ArtistAndClipTests(unittest.TestCase):
    """歌手要按人比、翻唱不能顶掉原唱、40 秒片段不许当结果。"""

    def setUp(self):
        music._resolve_cache.clear()
        music._lyric_probe.clear()

    def test_artist_tokens_split(self):
        self.assertEqual(music._artist_tokens("励阳 / 徐君"), {"励阳", "徐君"})
        self.assertEqual(music._artist_tokens("伍佰 & China Blue"), {"伍佰", "chinablue"})
        self.assertTrue(music._artist_hit("励阳 / 徐君", "励阳&徐君"))
        self.assertFalse(music._artist_hit("伍佰", "孙露"))

    def _rec(self, sid, name, singers, dur, lyric=""):
        return {"id": sid, "name": name, "singers": singers, "album": "", "ext": "mp3",
                "size": 1, "size_text": "", "duration": dur, "cover": "", "source": "bodian",
                "source_label": "", "bitrate": 320, "lyric": lyric, "url": "http://x",
                "headers": {}, "ts": 0}

    def _resolve(self, cands, name, singers, want):
        from unittest import mock
        with mock.patch.object(music, "_pick_sources", lambda all_sources, warm=False: ["bodian"]),              mock.patch.object(music, "_fast_search", lambda src, kw: list(cands)),              mock.patch.object(music, "_audio_ok", lambda r: True),              mock.patch.object(music, "_remember", lambda r: None),              mock.patch.object(music, "_song_has_lyrics", lambda n, s, w=0: False),              mock.patch.object(music, "_resolve_netease", lambda *a, **k: None),              mock.patch.object(music, "public", lambda r, include_lyric=False: {"id": r["id"]}):
            return music.resolve(name, singers, want=want)

    def test_prefers_right_artist_live_over_wrong_artist_cover(self):
        cands = [self._rec("cover", "再度重相逢", "孙露", 209),
                 self._rec("real", "再度重相逢 (Live)", "伍佰", 210)]
        out = self._resolve(cands, "再度重相逢", "伍佰", 209)
        self.assertEqual(out["id"], "real")

    def test_drops_short_clip(self):
        cands = [self._rec("clip", "一个深爱的女孩", "本兮", 43),
                 self._rec("full", "一个深爱的女孩", "本兮", 230)]
        out = self._resolve(cands, "一个深爱的女孩", "本兮", 230)
        self.assertEqual(out["id"], "full")

    def test_clip_only_returns_nothing_instead_of_playing_43s(self):
        cands = [self._rec("clip", "一个深爱的女孩", "本兮", 43)]
        self.assertIsNone(self._resolve(cands, "一个深爱的女孩", "本兮", 230),
                          "只有片段时宁可 404 让客户端换源")


class MatchScoreTests(unittest.TestCase):
    def _rec(self, name, singers, dur=200):
        return {"name": name, "singers": singers, "duration": dur, "album": "", "lyric": ""}

    def test_scores(self):
        self.assertEqual(music._match_score("晴天", "周杰伦", self._rec("晴天", "周杰伦"), 269), 4)
        self.assertEqual(music._match_score("晴天", "周杰伦", self._rec("晴天", "孙露"), 269), 0,
                         "标题精确但歌手不对：0 分，不能压过正版")
        self.assertEqual(music._match_score("晴天", "", self._rec("晴天", "谁"), 269), 2,
                         "没有歌手信息时标题精确仍可用")
        self.assertEqual(music._match_score("再度重相逢", "伍佰", self._rec("再度重相逢 (Live)", "伍佰", 210), 209), 2)
        self.assertIsNone(music._match_score("再度重相逢", "伍佰", self._rec("再度重相逢", "孙露"), 209) if False else
                          music._match_score("再度重相逢", "伍佰", self._rec("别的歌", "孙露"), 209))

    def test_clip_and_marker_rejected(self):
        self.assertIsNone(music._match_score("一个深爱的女孩", "本兮", self._rec("一个深爱的女孩", "本兮", 43), 230))
        self.assertIsNone(music._match_score("晴天", "周杰伦", self._rec("晴天(伴奏)", "周杰伦", 269), 269))


class WrongArtistTests(unittest.TestCase):
    def test_refuses_other_artists_track(self):
        """源头只有别人的同名歌时，宁可 404 也不放错的。"""
        from unittest import mock
        bad = {"id": "other", "name": "The Space We Left", "singers": "AlphaRu", "album": "",
               "ext": "mp3", "size": 1, "size_text": "", "duration": 333, "cover": "",
               "source": "kuwo", "source_label": "", "bitrate": 320, "lyric": "", "url": "http://x",
               "headers": {}, "ts": 0}
        music._resolve_cache.clear()
        music._lyric_probe.clear()
        with mock.patch.object(music, "_pick_sources", lambda a, warm=False: ["kuwo"]),              mock.patch.object(music, "_fast_search", lambda s, k: [bad]),              mock.patch.object(music, "_audio_ok", lambda r: True),              mock.patch.object(music, "_remember", lambda r: None),              mock.patch.object(music, "_song_has_lyrics", lambda n, s, w=0: False),              mock.patch.object(music, "_resolve_netease", lambda *a, **k: None),              mock.patch.object(music, "public", lambda r, include_lyric=False: {"id": r["id"]}):
            self.assertIsNone(music.resolve("The Space We Left", "Aing1 / 音乐合伙人", want=199))


class WarmBestMatchTests(unittest.TestCase):
    """预热时间宽裕：等齐并发探测的几个源，挑匹配度最高的，而不是先到的那个。"""

    def setUp(self):
        music._resolve_cache.clear()
        music._lyric_probe.clear()

    def test_warm_waits_for_all_sources_and_picks_best(self):
        import time
        from unittest import mock
        def rec(sid, name, singers, dur):
            return {"id": sid, "name": name, "singers": singers, "album": "", "ext": "mp3",
                    "size": 1, "size_text": "", "duration": dur, "cover": "", "source": "bodian",
                    "source_label": "", "bitrate": 320, "lyric": "", "url": "http://x",
                    "headers": {}, "ts": 0}
        weak = rec("weak", "晴天 (Live)", "周杰伦", 269)   # 包含匹配，2 分
        best = rec("best", "晴天", "周杰伦", 269)          # 精确+歌手，4 分
        def fake_search(src, kw):
            if src == "kuwo":
                time.sleep(0.5)
                return [best]
            return [weak]
        with mock.patch.object(music, "_pick_sources", lambda all_sources, warm=False: ["bodian", "kuwo"]),              mock.patch.object(music, "_fast_search", fake_search),              mock.patch.object(music, "_audio_ok", lambda r: True),              mock.patch.object(music, "_remember", lambda r: None),              mock.patch.object(music, "_song_has_lyrics", lambda n, s, w=0: False),              mock.patch.object(music, "_resolve_netease", lambda *a, **k: None),              mock.patch.object(music, "public", lambda r, include_lyric=False: {"id": r["id"]}):
            out = music.resolve("晴天", "周杰伦", want=269, warm=True)
        self.assertEqual(out["id"], "best")

    def test_warm_uses_all_three_sources(self):
        picked = music._pick_sources(["bodian", "kuwo", "migu"], warm=True)
        self.assertEqual(sorted(picked), ["bodian", "kuwo", "migu"])


class PreferCacheTests(unittest.TestCase):
    """重匹配时不能偏向已缓存的候选，否则刷数据会选回旧的错版本。"""

    def setUp(self):
        music._resolve_cache.clear()
        music._lyric_probe.clear()

    def test_prefer_cache_false_ignores_cached_candidate(self):
        from unittest import mock
        def rec(sid, name, singers, dur):
            return {"id": sid, "name": name, "singers": singers, "album": "", "ext": "mp3",
                    "size": 1, "size_text": "", "duration": dur, "cover": "", "source": "bodian",
                    "source_label": "", "bitrate": 320, "lyric": "词" * 60, "url": "http://x",
                    "headers": {}, "ts": 0}
        cached = rec("cached_old", "晴天", "周杰伦", 269)
        fresh = rec("fresh", "晴天", "周杰伦", 269)
        with mock.patch.object(music, "_pick_sources", lambda a, warm=False: ["bodian"]),              mock.patch.object(music, "_fast_search", lambda s, k: [fresh, cached]),              mock.patch.object(music, "_audio_ok", lambda r: True),              mock.patch.object(music, "_remember", lambda r: None),              mock.patch.object(music, "_song_has_lyrics", lambda n, s, w=0: False),              mock.patch.object(music, "_resolve_netease", lambda *a, **k: None),              mock.patch.object(music.cache, "find_local", lambda sid: ("/tmp/x", "mp3") if sid == "cached_old" else None),              mock.patch.object(music, "public", lambda r, include_lyric=False: {"id": r["id"]}):
            default_out = music.resolve("晴天", "周杰伦", want=269)
            music._resolve_cache.clear()
            fresh_out = music.resolve("晴天", "周杰伦", want=269, prefer_cache=False)
        self.assertEqual(default_out["id"], "cached_old", "默认还会优先本机已缓存的")
        self.assertNotEqual(fresh_out["id"], "cached_old", "重匹配时不该被缓存偏好左右")


if __name__ == "__main__":
    unittest.main()
