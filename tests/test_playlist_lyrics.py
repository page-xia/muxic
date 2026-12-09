import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db


class PlaylistLyricStorageTests(unittest.TestCase):
    def test_init_migrates_existing_songs_table_and_roundtrips_lyric(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.db"
            connection = sqlite3.connect(path)
            connection.execute("""CREATE TABLE songs(
                id INTEGER PRIMARY KEY AUTOINCREMENT, playlist_id INTEGER NOT NULL,
                sid TEXT DEFAULT '', title TEXT NOT NULL, singers TEXT DEFAULT '',
                album TEXT DEFAULT '', cover TEXT DEFAULT '', duration INTEGER DEFAULT 0,
                ext TEXT DEFAULT '', added_at REAL NOT NULL,
                UNIQUE(playlist_id, title, singers))""")
            connection.commit()
            connection.close()

            with patch.object(db, "DB_PATH", str(path)):
                db.init()
                with db.conn() as c:
                    columns = {r["name"] for r in c.execute("PRAGMA table_info(songs)")}
                self.assertIn("lyric", columns)
                with db.conn() as c:
                    c.execute("INSERT INTO playlists(user_id,name,created_at) VALUES(1,'测试',0)")
                    pid = c.execute("SELECT id FROM playlists WHERE name='测试'").fetchone()["id"]
                db.add_songs(pid, [{"sid": "lyric-sid", "name": "歌", "lyric": "[00:01.00]歌词"}])
                self.assertEqual(db.playlist_songs(pid)[0]["lyric"], "[00:01.00]歌词")
                self.assertEqual(db.song_lyric_by_sid(1, "lyric-sid"), "[00:01.00]歌词")
                self.assertEqual(db.song_lyric_by_sid(2, "lyric-sid"), "")


if __name__ == "__main__":
    unittest.main()
