"""音频头校验：ID3v2 头只有 3 字节，不能和 4 字节魔数一起比。

回归的是线上真实故障：带 ID3v2 标签的 MP3 被判成「不是音频」，
resolve 里整条候选作废、/api/stream 直接 502，播放器只能跳下一首。
"""
import unittest

from app.main import _is_audio
from app.music import _looks_audio


class AudioMagicTests(unittest.TestCase):
    HEADERS = {
        "id3v2_mp3": b"ID3\x03\x00\x00\x00\x00\x00\x00",
        "flac": b"fLaC\x00\x00\x00\x22",
        "ogg": b"OggS\x00\x02\x00\x00",
        "wav": b"RIFF\x24\x00\x00\x00WAVE",
        "ape": b"MAC \x96\x0f\x00\x00",
        "m4a_ftyp": b"\x00\x00\x00\x20ftypM4A ",
        "mp3_frame_sync": b"\xff\xfb\x90\x64",
        "aac_adts": b"\xff\xf1\x50\x80",
    }
    NOT_AUDIO = {
        "html_error_page": b"<!DOCTYPE html><html>",
        "json_error": b'{"code":403,"msg":"expired"}',
        "plain_text": b"forbidden",
    }

    def test_accepts_known_audio_headers(self):
        for name, head in self.HEADERS.items():
            with self.subTest(name):
                self.assertTrue(_is_audio(head), f"main._is_audio rejected {name}")
                self.assertTrue(_looks_audio(head), f"music._looks_audio rejected {name}")

    def test_rejects_non_audio_headers(self):
        for name, head in self.NOT_AUDIO.items():
            with self.subTest(name):
                self.assertFalse(_is_audio(head), f"main._is_audio accepted {name}")
                self.assertFalse(_looks_audio(head), f"music._looks_audio accepted {name}")

    def test_short_head_keeps_existing_contract(self):
        # main 太短不判（交给播放器），music 的 4KB 探测则判失败
        self.assertTrue(_is_audio(b"ID"))
        self.assertFalse(_looks_audio(b"ID"))


if __name__ == "__main__":
    unittest.main()
