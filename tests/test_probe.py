"""时长探测：用合成文件头验证 FLAC / MP3 的解析，不依赖真实音频。"""
import unittest

from app.probe import seconds_from_bytes


def flac_header(rate=44100, total_samples=441000):
    """fLaC + 一个 STREAMINFO block（34 字节）。"""
    info = bytearray(34)
    info[0:2] = (4096).to_bytes(2, "big")          # min block
    info[2:4] = (4096).to_bytes(2, "big")          # max block
    # 10..17: sample_rate(20) channels(3) bps(5) total_samples(36)
    info[10] = (rate >> 12) & 0xFF
    info[11] = (rate >> 4) & 0xFF
    info[12] = ((rate & 0x0F) << 4) | (1 << 1) | ((16 - 1) >> 4)   # 2ch, 16bit 高 1 位
    info[13] = (((16 - 1) & 0x0F) << 4) | ((total_samples >> 32) & 0x0F)
    info[14] = (total_samples >> 24) & 0xFF
    info[15] = (total_samples >> 16) & 0xFF
    info[16] = (total_samples >> 8) & 0xFF
    info[17] = total_samples & 0xFF
    return b"fLaC" + bytes([0x00]) + (34).to_bytes(3, "big") + bytes(info)


def mp3_header(frames=1000, sr=44100, bitrate_index=9):
    """ID3v2 标签 + 一个带 Xing 的 MPEG1 Layer III 帧头。"""
    frame = bytearray(200)
    frame[0] = 0xFF
    frame[1] = 0xFB                                     # MPEG1, Layer III
    frame[2] = (bitrate_index << 4) | (0 << 2)          # 128kbps, 44100
    frame[3] = 0x00                                     # 单声道
    k = 36                                             # 立体声 MPEG1 的 Xing 偏移
    frame[k:k + 4] = b"Xing"
    frame[k + 4:k + 8] = (0x01).to_bytes(4, "big")      # 有帧数
    frame[k + 8:k + 12] = frames.to_bytes(4, "big")
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + bytes(frame)


class ProbeTests(unittest.TestCase):
    def test_flac_seconds(self):
        self.assertAlmostEqual(seconds_from_bytes(flac_header()), 10.0, places=2)

    def test_flac_long_track(self):
        self.assertAlmostEqual(seconds_from_bytes(flac_header(total_samples=44100 * 210)), 210.0, places=2)

    def test_mp3_xing_seconds(self):
        # 1000 帧 × 1152 采样 / 44100 ≈ 26.1 秒
        self.assertAlmostEqual(seconds_from_bytes(mp3_header(1000)), 26.12, places=1)

    def test_mp3_short_clip_is_detected(self):
        # 12 秒左右的片段：约 460 帧
        got = seconds_from_bytes(mp3_header(460))
        self.assertTrue(0 < got < 30)

    def test_unknown_bytes_return_none(self):
        self.assertIsNone(seconds_from_bytes(b"\x00\x01\x02\x03" * 10))
        self.assertIsNone(seconds_from_bytes(b""))


if __name__ == "__main__":
    unittest.main()
