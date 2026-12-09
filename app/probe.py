"""纯 Python 读音频时长：FLAC 读 STREAMINFO，MP3 读 Xing/Info，读不出来返回 None。

用途：判断解析到的文件是不是试听片段（<30 秒），避免把片段写进缓存和 CDN。
不依赖 ffmpeg，只读文件头几十个字节。
"""
import io
import os
import struct


def _flac_seconds(f) -> float | None:
    if f.read(4) != b"fLaC":
        return None
    head = f.read(4)                 # 第一个 metadata block header
    if len(head) < 4:
        return None
    btype = head[0] & 0x7F
    blen = int.from_bytes(head[1:4], "big")
    if btype != 0 or blen < 34:      # 0 = STREAMINFO
        return None
    info = f.read(34)
    if len(info) < 18:
        return None
    rate = (info[10] << 12) | (info[11] << 4) | (info[12] >> 4)
    total = ((info[13] & 0x0F) << 32) | (info[14] << 24) | (info[15] << 16) | (info[16] << 8) | info[17]
    if not rate or not total:
        return None
    return total / float(rate)


_MP3_BITRATES = {  # kbps, index 1..14
    1: (32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32, 32),
}
# (version_is_mpeg1, layer) -> kbps 表，只处理 layer III（常见 mp3）
_BR_V1_L3 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
_BR_V2_L3 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]
_SR_V1 = [44100, 48000, 32000]
_SR_V2 = [22050, 24000, 16000]
_SR_V25 = [11025, 12000, 8000]


def _mp3_seconds(f, size: int) -> float | None:
    f.seek(0)
    head = f.read(10)
    if head[:3] == b"ID3":
        sz = ((head[6] & 0x7F) << 21) | ((head[7] & 0x7F) << 14) | ((head[8] & 0x7F) << 7) | (head[9] & 0x7F)
        start = 10 + sz
    else:
        start = 0
    f.seek(start)
    buf = f.read(4096)
    i = 0
    while i + 4 <= len(buf) and not (buf[i] == 0xFF and (buf[i + 1] & 0xE0) == 0xE0):
        i += 1
    if i + 4 > len(buf):
        return None
    b1, b2, b3 = buf[i + 1], buf[i + 2], buf[i + 3]
    ver = (b1 >> 3) & 0x03           # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
    layer = (b1 >> 1) & 0x03         # 1=Layer III
    if layer != 1:
        return None
    br_i = (b2 >> 4) & 0x0F
    sr_i = (b2 >> 2) & 0x03
    if br_i in (0, 15) or sr_i == 3:
        return None
    v1 = ver == 3
    br = ((_BR_V1_L3 if v1 else _BR_V2_L3)[br_i]) * 1000
    sr = (_SR_V1 if ver == 3 else _SR_V2 if ver == 2 else _SR_V25)[sr_i]
    # Xing/Info：在帧头后 32~40 字节（V1）或 17~21 字节（V2）附近
    frame = buf[i:i + 200]
    for tag in (b"Xing", b"Info"):
        k = frame.find(tag)
        if k >= 0 and k + 8 <= len(frame):
            flags = int.from_bytes(frame[k + 4:k + 8], "big")
            if flags & 0x01 and k + 12 <= len(frame):
                frames = int.from_bytes(frame[k + 8:k + 12], "big")
                spf = 1152 if v1 else 576
                if frames:
                    return frames * spf / float(sr)
    # 没有 Xing：按 CBR 估
    audio_bytes = max(0, size - start)
    return audio_bytes * 8.0 / br if br else None


def seconds(path) -> float | None:
    """返回音频秒数；不认识的容器或坏文件返回 None。"""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            magic = f.read(4)
            f.seek(0)
            if magic == b"fLaC":
                return _flac_seconds(f)
            if magic[:3] == b"ID3" or (magic[0] == 0xFF and (magic[1] & 0xE0) == 0xE0):
                return _mp3_seconds(f, size)
    except Exception:
        return None
    return None


def seconds_from_bytes(buf: bytes, total_size: int | None = None) -> float | None:
    """只用文件头（前几 KB）估时长：FLAC 极准，MP3 有 Xing 也准，没有就按码率估。"""
    if len(buf) < 4:
        return None
    try:
        f = io.BytesIO(buf)
        if buf[:4] == b"fLaC":
            return _flac_seconds(f)
        if buf[:3] == b"ID3" or (buf[0] == 0xFF and (buf[1] & 0xE0) == 0xE0):
            return _mp3_seconds(f, int(total_size or len(buf)))
    except Exception:
        return None
    return None
