"""批量「加入歌单」：从歌单复制到另一个歌单时必须带上原始 sid/歌词。

线上 bug（2026-12-11）：前端把歌单行号当 sid 传进 /add，复制出来的行 sid 变成
"3564" 这种行 id，播放端每次都要重新解析，缓存/预热也认不出这首歌。
现在改走 /api/playlists/{dest}/copy，服务端按行 id 取原始记录。
"""
import time
import unittest
import uuid

from fastapi.testclient import TestClient

from app import db, main

SONG = {"sid": "0123456789abcdef", "name": "复制测试曲", "singers": "测试歌手",
        "album": "测试专辑", "cover": "http://x/c.jpg", "duration": 233,
        "lyric": "[00:01.00]第一句", "ext": "flac"}


class PlaylistCopyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()
        cls.uid = db.create_user(f"test{uuid.uuid4().hex[:8]}", "pw")
        cls.client = TestClient(main.app)
        cls.cookie = {"mw_auth": db.sign(cls.uid, int(time.time()) + 600)}

    def _fresh(self):
        src = db.create_playlist(self.uid, f"src{uuid.uuid4().hex[:6]}")
        dst = db.create_playlist(self.uid, f"dst{uuid.uuid4().hex[:6]}")
        self.assertEqual(db.add_songs(src, [dict(SONG)]), 1)
        row_id = db.playlist_songs(src)[0]["id"]
        return src, dst, row_id

    def test_copy_keeps_original_sid_and_lyric(self):
        src, dst, row_id = self._fresh()
        r = self.client.post(f"/api/playlists/{dst}/copy", cookies=self.cookie,
                             json={"from": src, "rows": [row_id]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["added"], 1)
        copied = db.playlist_songs(dst)[0]
        self.assertEqual(copied["sid"], SONG["sid"], "sid 不能变成行号")
        self.assertEqual(copied["lyric"], SONG["lyric"])
        self.assertEqual(copied["duration"], SONG["duration"])
        self.assertEqual(copied["name"], SONG["name"])

    def test_copy_is_idempotent(self):
        src, dst, row_id = self._fresh()
        body = {"from": src, "rows": [row_id]}
        self.client.post(f"/api/playlists/{dst}/copy", cookies=self.cookie, json=body)
        r = self.client.post(f"/api/playlists/{dst}/copy", cookies=self.cookie, json=body)
        self.assertEqual(r.json()["added"], 0, "重复复制应被唯一约束挡掉")
        self.assertEqual(len(db.playlist_songs(dst)), 1)

    def test_copy_rejects_foreign_or_missing_source(self):
        _, dst, _ = self._fresh()
        r = self.client.post(f"/api/playlists/{dst}/copy", cookies=self.cookie,
                             json={"from": 999999, "rows": [1]})
        self.assertEqual(r.status_code, 404)
        r = self.client.post("/api/playlists/999999/copy", cookies=self.cookie,
                             json={"from": dst, "rows": [1]})
        self.assertEqual(r.status_code, 404)

    def test_copy_ignores_junk_rows(self):
        src, dst, row_id = self._fresh()
        r = self.client.post(f"/api/playlists/{dst}/copy", cookies=self.cookie,
                             json={"from": src, "rows": ["abc", None, "0", row_id]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["added"], 1)


if __name__ == "__main__":
    unittest.main()
