"""歌单导入的纯函数单测：渠道识别、id 提取、文本解析。"""
import unittest

from app import importer


class ChannelTest(unittest.TestCase):
    def test_detect(self):
        cases = {
            "https://music.163.com/playlist?id=123": "netease",
            "https://music.163.com/#/playlist?id=123": "netease",
            "http://163cn.tv/abc": "netease",
            "https://www.kuwo.cn/playlist_detail/3170369961": "kuwo",
            "https://m.kuwo.cn/h5/playlist?pid=123": "kuwo",
            "https://y.qq.com/n/ryqq/playlist/9813088999": "qq",
            "https://y.qq.com/n/ryqq_v2/playlist/7577745244": "qq",
            "https://www.kugou.com/yy/special/single/5469792.html": "kugou",
            "晴天 - 周杰伦": "text",
            "稻香\t周杰伦": "text",
        }
        for value, want in cases.items():
            self.assertEqual(importer.channel_of(value), want, value)

    def test_unknown(self):
        self.assertEqual(importer.channel_of(""), "")
        self.assertEqual(importer.channel_of("   "), "")
        self.assertEqual(importer.channel_of("https://example.com/playlist?id=1"), "")


class IdTest(unittest.TestCase):
    def test_netease(self):
        self.assertEqual(importer._id("https://music.163.com/playlist?id=5304877342", (r"[?&#]id=(\d+)",)),
                         "5304877342")
        self.assertEqual(importer._id("https://music.163.com/#/playlist?id=99", (r"[?&#]id=(\d+)",)), "99")

    def test_kuwo(self):
        pat = (r"/playlist_detail/(\d+)", r"[?&](?:pid|id)=(\d+)")
        self.assertEqual(importer._id("https://www.kuwo.cn/playlist_detail/3170369961", pat), "3170369961")
        self.assertEqual(importer._id("https://m.kuwo.cn/h5/playlist?pid=42", pat), "42")

    def test_qq(self):
        pat = (r"/playlist/(\d+)", r"[?&](?:disstid|id)=(\d+)")
        self.assertEqual(importer._id("https://y.qq.com/n/ryqq/playlist/9813088999", pat), "9813088999")

    def test_kugou(self):
        pat = (r"/single/(\d+)\.html?", r"[?&]specialid=(\d+)")
        self.assertEqual(importer._id("https://www.kugou.com/yy/special/single/5469792.html", pat), "5469792")

    def test_missing(self):
        with self.assertRaises(importer.PlaylistError):
            importer._id("https://music.163.com/", (r"[?&#]id=(\d+)",))


class TextTest(unittest.TestCase):
    def test_dash(self):
        songs = importer.text_to_songs("晴天 - 周杰伦\n稻香 — 周杰伦\n夜曲 – 周杰伦")
        self.assertEqual([(s["name"], s["singers"]) for s in songs],
                         [("晴天", "周杰伦"), ("稻香", "周杰伦"), ("夜曲", "周杰伦")])

    def test_csv_with_header(self):
        songs = importer.text_to_songs("歌名,歌手\n晴天,周杰伦\n稻香,周杰伦")
        self.assertEqual(len(songs), 2)
        self.assertEqual(songs[0], {"name": "晴天", "singers": "周杰伦", "album": "",
                                    "cover": "", "duration": 0})

    def test_tab_and_pipe(self):
        songs = importer.text_to_songs("晴天\t周杰伦\n稻香|周杰伦")
        self.assertEqual([s["singers"] for s in songs], ["周杰伦", "周杰伦"])

    def test_m3u(self):
        text = "#EXTM3U\n#EXTINF:210,周杰伦 - 晴天\n#EXTINF:200,周杰伦 - 稻香\n"
        songs = importer.text_to_songs(text)
        self.assertEqual([(s["name"], s["singers"]) for s in songs],
                         [("周杰伦", "晴天"), ("周杰伦", "稻香")])

    def test_dedup_and_blank(self):
        songs = importer.text_to_songs("\n\n晴天 - 周杰伦\n\n晴天 - 周杰伦\n")
        self.assertEqual(len(songs), 1)

    def test_quoted(self):
        songs = importer.text_to_songs('"晴天" - "周杰伦"')
        self.assertEqual((songs[0]["name"], songs[0]["singers"]), ("晴天", "周杰伦"))

    def test_name_without_singer(self):
        songs = importer.text_to_songs("晴天")
        self.assertEqual((songs[0]["name"], songs[0]["singers"]), ("晴天", ""))

    def test_bom(self):
        songs = importer.text_to_songs("\ufeff晴天 - 周杰伦")
        self.assertEqual(songs[0]["name"], "晴天")


class OpenPlaylistTest(unittest.TestCase):
    def test_empty_text(self):
        with self.assertRaises(importer.PlaylistError):
            importer.open_playlist("   ")

    def test_unknown_link(self):
        with self.assertRaises(importer.PlaylistError):
            importer.open_playlist("https://example.com/foo")


if __name__ == "__main__":
    unittest.main()
