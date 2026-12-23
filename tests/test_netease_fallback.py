"""网易云兜底源：只在三个主源都解析失败后才启用，且不能改变正常解析路径。

线上回归点：兜底若进 `_pick_sources` 轮转，匿名搜索返回的翻唱会顶掉正规音源的
正确版本；若异常没有兜住，会让整次 /api/resolve 变成 500。
"""
import os
import unittest
from unittest import mock

from app import music, netease_direct

INFO = {
    "song_name": "晴天",
    "singers": "周杰伦",
    "album": "叶惠美",
    "duration_s": 269,
    "cover_url": "http://p1.music.126.net/a.jpg",
    "download_url": "http://m801.music.126.net/20261211/abc/晴天.mp3?auth=1",
    "file_size_bytes": 123456,
    "ext": "mp3",
    "bitrate": 320,
    "lyric": "",
    "default_download_headers": {"Referer": "https://music.163.com/"},
    "netease_id": 186016,
}


class NormalizeShapeTests(unittest.TestCase):
    def test_info_becomes_playable_record(self):
        rec = music._normalize("netease", INFO)
        self.assertEqual(rec["source"], "netease")
        self.assertEqual(rec["name"], "晴天")
        self.assertEqual(rec["singers"], "周杰伦")
        self.assertEqual(rec["duration"], 269)
        self.assertEqual(rec["ext"], "mp3")
        self.assertTrue(rec["id"])
        self.assertEqual(rec["headers"], {"Referer": "https://music.163.com/"})

    def test_encrypted_container_rejected(self):
        bad = dict(INFO, download_url="http://x/a.kwm")
        self.assertIsNone(music._normalize("netease", bad))

    def test_ext_falls_back_to_mp3_for_odd_url(self):
        self.assertEqual(netease_direct._ext_of("http://x/a.php?k=1"), "mp3")
        self.assertEqual(netease_direct._ext_of("http://x/a.flac"), "flac")


class ResolveNeteaseFallbackTests(unittest.TestCase):

    def test_candidates_shape_from_api(self):
        songs = [{"id": 1, "name": "晴天", "duration": 269000,
                  "album": {"name": "叶惠美", "picUrl": "http://p/1.jpg"},
                  "artists": [{"name": "周杰伦"}]}]
        rows = {1: {"id": 1, "url": "http://m801.music.126.net/x/晴天.mp3", "br": 320000, "size": 99}}

        def fake_get(path, query=""):
            return {"result": {"songs": songs}} if path == "/search/get" else {"data": list(rows.values())}

        with mock.patch.object(netease_direct, "_get", side_effect=fake_get):
            out = netease_direct.candidates("晴天", "周杰伦")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["ext"], "mp3")
        self.assertEqual(out[0]["bitrate"], 320)
        self.assertEqual(out[0]["netease_id"], 1)
        self.assertEqual(out[0]["duration_s"], 269)

    def test_fallback_used_only_after_primary_misses(self):
        rec = music._normalize("netease", INFO)
        with mock.patch.object(music, "_resolve_once", return_value=None), \
                mock.patch.object(music, "_fallback_queries", return_value=[]), \
                mock.patch.object(netease_direct, "candidates", return_value=[INFO]), \
                mock.patch.object(netease_direct, "lyric", return_value="[00:01.00]歌词"), \
                mock.patch.object(music, "_verify_first", return_value=dict(rec)):
            out = music._resolve_impl("晴天", "周杰伦")
        self.assertIsNotNone(out)
        self.assertEqual(out["source"], "netease")
        self.assertEqual(out["lyric"], "[00:01.00]歌词")

    def test_primary_hit_never_calls_netease(self):
        hit = {"id": "abc", "name": "晴天", "source": "bodian"}
        with mock.patch.object(music, "_resolve_once", return_value=hit), \
                mock.patch.object(netease_direct, "candidates",
                                  side_effect=AssertionError("主源命中时不该调用兜底")):
            self.assertEqual(music._resolve_impl("晴天", "周杰伦"), hit)

    def test_env_switch_disables_fallback(self):
        with mock.patch.dict(os.environ, {"NETEASE_FALLBACK": "0"}), \
                mock.patch.object(music, "_resolve_once", return_value=None), \
                mock.patch.object(music, "_fallback_queries", return_value=[]), \
                mock.patch.object(netease_direct, "candidates",
                                  side_effect=AssertionError("关掉后不该调用兜底")):
            self.assertIsNone(music._resolve_impl("晴天", "周杰伦"))

    def test_unplayable_candidates_return_none(self):
        with mock.patch.object(music, "_resolve_once", return_value=None), \
                mock.patch.object(music, "_fallback_queries", return_value=[]), \
                mock.patch.object(netease_direct, "candidates", return_value=[INFO]), \
                mock.patch.object(music, "_verify_first", return_value=None):
            self.assertIsNone(music._resolve_impl("晴天", "周杰伦"))

    def test_search_error_is_swallowed(self):
        with mock.patch.object(music, "_resolve_once", return_value=None), \
                mock.patch.object(music, "_fallback_queries", return_value=[]), \
                mock.patch.object(netease_direct, "candidates", side_effect=RuntimeError("boom")):
            self.assertIsNone(music._resolve_impl("晴天", "周杰伦"))


if __name__ == "__main__":
    unittest.main()
