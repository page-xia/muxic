"""网易云直连兜底源。

不进 `MUSIC_SOURCES` 轮转：只有 bodian/kuwo/migu 全都解析不出东西时才调用，
所以不会拖慢正常播放，也不会用翻唱版本抢走正规音源的匹配。

只用两个公开接口：搜索 + 批量取播放地址，歌词按需再取一次；返回的结构和
musicdl 的 info 一致，交给 `music._normalize` / `_verify_first` 复用，不重复实现校验。
"""
import urllib.parse

import httpx

from . import config

API = "https://music.163.com/api"
HEADERS = {"User-Agent": config.UA, "Referer": "https://music.163.com/",
           "Cookie": "os=pc; appver=2.9.7"}
TIMEOUT = 6.0
AUDIO_EXTS = ("mp3", "flac", "m4a", "aac", "wav", "ogg")


def _get(path, query=""):
    url = f"{API}{path}{query}"
    with httpx.Client(timeout=TIMEOUT, follow_redirects=True, headers=HEADERS) as c:
        r = c.get(url)
        r.raise_for_status()
        return r.json()


def search_songs(keyword, limit=6):
    """搜索：命中不到就用纯歌名再搜一次（歌手字段脏时常见）。"""
    keyword = (keyword or "").strip()
    if not keyword:
        return []
    q = "?s=" + urllib.parse.quote(keyword) + f"&type=1&limit={limit}&offset=0"
    d = _get("/search/get", q)
    songs = ((d.get("result") or {}).get("songs") or [])[:limit]
    return songs


def play_urls(ids, br=320000):
    """批量取播放地址，一次请求拿全部候选。"""
    if not ids:
        return {}
    q = "?ids=[" + ",".join(str(int(i)) for i in ids) + f"]&br={int(br)}"
    try:
        d = _get("/song/enhance/player/url", q)
    except Exception:
        return {}
    out = {}
    for row in d.get("data") or []:
        if row.get("url"):
            out[row.get("id")] = row
    return out


def lyric(song_id):
    if not song_id:
        return ""
    try:
        d = _get("/song/lyric", f"?id={int(song_id)}&lv=-1&kv=-1&tv=-1")
    except Exception:
        return ""
    return (d.get("lrc") or {}).get("lyric") or ""


def _ext_of(url, fallback="mp3"):
    tail = (url or "").split("?")[0].rsplit(".", 1)
    ext = tail[-1].lower() if len(tail) == 2 else ""
    return ext if ext in AUDIO_EXTS else fallback


def to_info(song, row):
    """把网易云搜索结果 + 播放地址拼成 musicdl 的 info 形状。"""
    album = song.get("album") or {}
    artists = song.get("artists") or []
    url = row.get("url") or ""
    br = int(row.get("br") or 0)
    return {
        "song_name": song.get("name") or "",
        "singers": " / ".join((a.get("name") or "") for a in artists),
        "album": album.get("name") or "",
        "duration_s": round((song.get("duration") or 0) / 1000),
        "cover_url": album.get("picUrl") or "",
        "download_url": url,
        "file_size_bytes": int(row.get("size") or 0),
        "ext": _ext_of(url),
        "bitrate": br // 1000 if br else 0,
        "lyric": "",
        "default_download_headers": {"Referer": "https://music.163.com/"},
        "netease_id": song.get("id"),
    }


def candidates(name, singers, limit=6):
    """给 music._resolve_netease 用的候选列表；取不到可播地址的直接丢掉。"""
    kw = f"{name or ''} {singers or ''}".strip()
    songs = search_songs(kw, limit)
    if not songs and singers:
        songs = search_songs(name, limit)
    if not songs:
        return []
    rows = play_urls([s["id"] for s in songs])
    return [to_info(s, rows[s["id"]]) for s in songs if s.get("id") in rows]
