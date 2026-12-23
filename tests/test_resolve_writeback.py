"""解析音源后必须把 sid/歌词/封面写回歌单行。

随机播放的「后台补 sid」依赖这条：只有写回 DB，下次（包括换设备/重启后）
跳到同一首才不用再现场 `/api/resolve` 等 3–4 秒。
"""
import time
import unittest
import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main


class ResolveWritebackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()
        cls.uid = db.create_user(f"test{uuid.uuid4().hex[:8]}", "pw")
        cls.client = TestClient(main.app)
        cls.cookie = {"mw_auth": db.sign(cls.uid, int(time.time()) + 600)}

    def test_resolve_writes_sid_lyric_cover_back(self):
        pid = db.create_playlist(self.uid, "wb")
        db.add_songs(pid, [{"name": "写回测试", "singers": "某人"}])
        self.assertEqual(db.playlist_songs(pid)[0]["sid"], "")
        row = db.playlist_songs(pid)[0]
        fake = {"id": "sid-wb-1", "name": "写回测试", "singers": "某人", "album": "",
                "cover": "http://x/c.jpg", "duration": 200, "ext": "flac",
                "lyric": "[00:01.00]hi", "source": "kuwo", "source_label": "酷我"}
        with patch.object(main.music, "resolve", return_value=fake):
            r = self.client.post("/api/resolve", cookies=self.cookie,
                                 json={"row": row["id"], "name": "写回测试", "singers": "某人"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["id"], "sid-wb-1")
        again = db.playlist_songs(pid)[0]
        self.assertEqual(again["sid"], "sid-wb-1")
        self.assertEqual(again["lyric"], fake["lyric"])
        self.assertEqual(again["cover"], fake["cover"])

    def test_resolve_without_row_does_not_touch_playlist(self):
        """搜索结果（row=0）不该写任何歌单行。"""
        pid = db.create_playlist(self.uid, "wb2")
        db.add_songs(pid, [{"name": "不该被写", "singers": "某人"}])
        fake = {"id": "sid-wb-2", "name": "不该被写", "singers": "某人", "album": "",
                "cover": "", "duration": 100, "ext": "mp3", "lyric": ""}
        with patch.object(main.music, "resolve", return_value=fake):
            r = self.client.post("/api/resolve", cookies=self.cookie,
                                 json={"row": 0, "name": "不该被写", "singers": "某人"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(db.playlist_songs(pid)[0]["sid"], "")


if __name__ == "__main__":
    unittest.main()
