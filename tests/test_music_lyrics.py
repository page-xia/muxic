import unittest
from types import SimpleNamespace

from app import music


class MusicLyricNormalizationTests(unittest.TestCase):
    def test_normalized_song_keeps_valid_synced_lyrics(self):
        info = SimpleNamespace(
            download_url="https://example.invalid/song.mp3",
            download_url_status={"ok": True},
            song_name="Night Dancer",
            singers="imase",
            album="Night Dancer",
            ext="mp3",
            duration_s=210,
            cover_url="https://example.invalid/cover.jpg",
            lyric="[00:01.20]夜を越え\n[00:01.20]越过夜晚",
        )
        rec = music._normalize("migu", info)
        self.assertEqual(rec["lyric"], info.lyric)
        self.assertEqual(music.public(rec).get("has_lyric"), True)
        self.assertEqual(music.public(rec, include_lyric=True)["lyric"], info.lyric)

    def test_null_lyric_is_normalized_to_empty(self):
        info = SimpleNamespace(download_url="https://example.invalid/a.mp3", download_url_status={"ok": True},
                               song_name="A", singers="B", album="C", ext="mp3", lyric="NULL")
        self.assertEqual(music._normalize("migu", info)["lyric"], "")


if __name__ == "__main__":
    unittest.main()
