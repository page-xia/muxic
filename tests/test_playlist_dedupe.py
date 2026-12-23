"""批量「加入歌单」判重：重复的歌直接忽略，并在响应里报跳过了几首。

各音源同一首歌的 title/singers 常差全角半角、空格、大小写，只靠
UNIQUE(playlist_id, title, singers) 挡不住，所以 add_songs 先按归一化后的
(标题, 歌手) 判重，再插库。
"""
import time
import unittest
import uuid

from fastapi.testclient import TestClient

from app import db, main


def song(name, singers="歌手"):
    return {"sid": f"sid-{uuid.uuid4().hex[:8]}", "name": name, "singers": singers,
            "album": "专辑", "cover": "", "duration": 200, "lyric": "", "ext": ""}


class PlaylistDedupeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()
        cls.uid = db.create_user(f"test{uuid.uuid4().hex[:8]}", "pw")
        cls.client = TestClient(main.app)
        cls.cookie = {"mw_auth": db.sign(cls.uid, int(time.time()) + 600)}

    def _fresh(self):
        return db.create_playlist(self.uid, f"pl{uuid.uuid4().hex[:6]}")

    def test_exact_duplicate_skipped(self):
        pid = self._fresh()
        self.assertEqual(db.add_songs(pid, [song("晴天", "周杰伦")]), 1)
        self.assertEqual(db.add_songs(pid, [song("晴天", "周杰伦")]), 0)
        self.assertEqual(len(db.playlist_songs(pid)), 1)

    def test_variant_spelling_skipped(self):
        pid = self._fresh()
        db.add_songs(pid, [song("Hello", "Adele")])
        # 半角/全角、大小写、首尾空格都不算新歌
        self.assertEqual(db.add_songs(pid, [song("Ｈｅｌｌｏ", "adele")]), 0)
        self.assertEqual(db.add_songs(pid, [song(" Hello ", "ADELE")]), 0)
        self.assertEqual(db.add_songs(pid, [song("hello", " Adele ")]), 0)
        self.assertEqual(len(db.playlist_songs(pid)), 1)

    def test_duplicate_inside_one_batch_skipped(self):
        pid = self._fresh()
        added = db.add_songs(pid, [song("后来"), song("后来"), song("起风了")])
        self.assertEqual(added, 2)
        self.assertEqual([s["name"] for s in db.playlist_songs(pid)], ["后来", "起风了"])

    def test_same_title_different_singer_kept(self):
        pid = self._fresh()
        self.assertEqual(db.add_songs(pid, [song("晴天", "周杰伦")]), 1)
        self.assertEqual(db.add_songs(pid, [song("晴天", "翻唱歌手")]), 1)
        self.assertEqual(len(db.playlist_songs(pid)), 2)

    def test_api_reports_skipped(self):
        pid = self._fresh()
        self.client.post(f"/api/playlists/{pid}/add", cookies=self.cookie,
                         json={"items": [song("重复曲"), song("新曲")]})
        r = self.client.post(f"/api/playlists/{pid}/add", cookies=self.cookie,
                             json={"items": [song("重复曲"), song("彻底新曲")]})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual((body["added"], body["skipped"]), (1, 1))
        self.assertEqual(len(db.playlist_songs(pid)), 3)


if __name__ == "__main__":
    unittest.main()
