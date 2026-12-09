"""各平台公开歌单 -> 元数据列表。

只取「歌名 / 歌手 / 专辑 / 封面 / 时长」，**不解析下载地址**：播放时
`/api/resolve` 会按歌名+歌手去四个音源实时匹配，所以导入只是建索引，
快、也不占带宽（musicdl 自带的 parseplaylist 会逐首解析并落盘，别用）。

支持：网易云、酷我、QQ 音乐、酷狗，以及「歌名 - 歌手」纯文本 / CSV / M3U。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

TIMEOUT = 25
UA = getattr(config, "UA", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)")

# 各平台域名 -> 渠道名
_HOSTS = (
    ("netease", ("music.163.com", "163cn.tv")),
    ("kuwo", ("kuwo.cn",)),
    ("qq", ("y.qq.com", "qq.com")),
    ("kugou", ("kugou.com",)),
)


class PlaylistError(Exception):
    """导入失败；消息直接回给前端。"""


# ---------------------------------------------------------------- 网络

def _get(url: str, headers: dict | None = None, data: bytes | None = None) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})}, data=data)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        raise PlaylistError(f"接口返回 HTTP {err.code}") from err
    except Exception as err:  # 超时、DNS、连接重置
        raise PlaylistError(f"请求失败：{type(err).__name__} {err}") from err


def _json(url: str, headers: dict | None = None, data: bytes | None = None):
    text = _get(url, headers, data)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        if start < 0:
            raise PlaylistError("接口返回的不是 JSON")
        # 前后可能带 jsonp 包装，从第一个 { 开始按结构解析
        return json.JSONDecoder().raw_decode(text, start)[0]


def _id(value: str, patterns) -> str:
    for pat in patterns:
        m = re.search(pat, value)
        if m:
            return m.group(1)
    raise PlaylistError("链接里找不到歌单 id，确认一下是不是歌单分享页")


# ---------------------------------------------------------------- 渠道识别

def channel_of(value: str) -> str:
    """返回 netease / kuwo / qq / kugou / text，空字符串表示认不出。"""
    text = (value or "").strip()
    if not text:
        return ""
    low = text.lower()
    for name, hosts in _HOSTS:
        if any(h in low for h in hosts):
            return name
    if low.startswith(("http://", "https://")):
        return ""
    return "text"


# ---------------------------------------------------------------- 纯文本

_SPLIT = re.compile(r"\t+|\s+[-–—]\s+|\s*[|｜]\s*|\s*[,，]\s*")
_HEADER = re.compile(r"^(歌名|歌曲|曲名|title|name)\s*[,，\t| -]\s*(歌手|艺人|artist)", re.I)
_EXTINF = re.compile(r"^#EXTINF:[^,]*,(.*)$", re.I)


def text_to_songs(text: str) -> list[dict]:
    """一行一首：「歌名 - 歌手」，也吃 CSV（取前两列）和 M3U 的 #EXTINF。"""
    songs: list[dict] = []
    for raw in (text or "").lstrip("\ufeff").splitlines():
        line = raw.strip().strip('"').strip()
        if not line:
            continue
        if line.startswith("#"):
            m = _EXTINF.match(line)          # M3U: #EXTINF:210,Artist - Title
            if not m:
                continue
            line = m.group(1).strip()
        elif _HEADER.match(line):            # CSV 表头
            continue
        parts = [p for p in _SPLIT.split(line, maxsplit=1)]
        name = parts[0].strip().strip('"')
        singers = parts[1].strip().strip('"') if len(parts) > 1 else ""
        if not name:
            continue
        songs.append({"name": name, "singers": singers, "album": "", "cover": "", "duration": 0})
    # 同名同歌手去重（保留第一次出现）
    seen, out = set(), []
    for song in songs:
        key = (song["name"].lower(), song["singers"].lower())
        if key in seen:
            continue
        seen.add(key)
        out.append(song)
    return out


# ---------------------------------------------------------------- 各平台

class Playlist:
    channel = ""
    name = ""
    total = 0

    def batches(self):
        raise NotImplementedError


class Netease(Playlist):
    channel = "netease"

    def __init__(self, pid: str):
        self.pid = pid
        d = _json(f"https://music.163.com/api/v6/playlist/detail?id={pid}&n=1000",
                  {"Referer": "https://music.163.com/"})
        pl = d.get("playlist") or {}
        self.name = pl.get("name") or ""
        self._ids = [t["id"] for t in pl.get("trackIds") or []]
        self.total = len(self._ids)

    def batches(self):
        for i in range(0, len(self._ids), 100):
            chunk = self._ids[i:i + 100]
            q = urllib.parse.quote(json.dumps(chunk, separators=(",", ":")))
            d = _json(f"https://music.163.com/api/song/detail?ids={q}",
                      {"Referer": "https://music.163.com/"})
            batch = []
            for x in d.get("songs") or []:
                album = x.get("album") or {}
                batch.append({
                    "name": x.get("name", ""),
                    "singers": " / ".join(a.get("name", "") for a in x.get("artists") or []),
                    "album": album.get("name", ""),
                    "cover": album.get("picUrl", ""),
                    "duration": int((x.get("duration") or 0) / 1000),
                })
            yield batch


class Kuwo(Playlist):
    channel = "kuwo"
    PAGE = 100

    def __init__(self, pid: str):
        self.pid = pid
        data = self._page(1)
        self.name = data.get("name") or ""
        self.total = int(data.get("total") or 0)

    def _page(self, page: int) -> dict:
        d = _json("https://m.kuwo.cn/newh5app/wapi/api/www/playlist/playListInfo"
                  f"?pid={self.pid}&pn={page}&rn={self.PAGE}",
                  {"Referer": "https://m.kuwo.cn/"})
        return d.get("data") or {}

    def batches(self):
        page, seen = 1, 0
        while page <= 100:
            songs = self._page(page).get("musicList") or []
            if not songs:
                break
            batch = []
            for x in songs:
                batch.append({
                    "name": x.get("name", ""),
                    "singers": " / ".join(p for p in (x.get("artist") or "").replace("&", " / ").split(" / ") if p),
                    "album": x.get("album", "") or "",
                    "cover": x.get("pic", "") or "",
                    "duration": int(x.get("duration") or 0),
                })
            yield batch
            seen += len(songs)
            if seen >= self.total:
                break
            page += 1


class QQ(Playlist):
    channel = "qq"
    PAGE = 500

    def __init__(self, disstid: str):
        self.disstid = disstid
        data = self._page(0)
        self.name = (data.get("dirinfo") or {}).get("title") or ""
        self._songs = list(data.get("songlist") or [])
        self.total = int(data.get("total_song_num") or len(self._songs))
        while len(self._songs) < self.total:
            more = self._page(len(self._songs))
            chunk = more.get("songlist") or []
            if not chunk:
                break
            self._songs.extend(chunk)

    def _page(self, begin: int) -> dict:
        payload = {
            "comm": {"ct": 11, "cv": "1003006", "uin": "0"},
            "req_0": {"module": "music.srfDissInfo.DissInfo", "method": "CgiGetDiss",
                      "param": {"disstid": int(self.disstid), "dirid": 0, "tag": 1,
                                "song_begin": begin, "song_num": self.PAGE, "userinfo": 1}},
        }
        url = ("https://u.y.qq.com/cgi-bin/musicu.fcg?data="
               + urllib.parse.quote(json.dumps(payload, ensure_ascii=False)))
        d = _json(url, {"Referer": f"https://y.qq.com/n/ryqq/playlist/{self.disstid}"})
        r0 = d.get("req_0") or {}
        if r0.get("code") != 0:
            raise PlaylistError(f"QQ 音乐返回 {r0.get('code')}（歌单可能已删除或非公开）")
        return r0.get("data") or {}

    def batches(self):
        batch = []
        for x in self._songs:
            song = x.get("songInfo") or x
            album = song.get("album") or {}
            mid = album.get("mid") or song.get("albummid") or ""
            batch.append({
                "name": song.get("name") or song.get("title") or "",
                "singers": " / ".join(s.get("name", "") for s in song.get("singer") or []),
                "album": album.get("name") or song.get("albumname") or "",
                "cover": f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{mid}.jpg" if mid else "",
                "duration": int(song.get("interval") or 0),
            })
        if batch:
            yield batch


class Kugou(Playlist):
    channel = "kugou"
    PAGE = 300

    def __init__(self, sid: str):
        self.sid = sid
        # 酷狗这几个接口都不回歌单名（页面是 SSR 且标题写死），用 id 兜底
        self.name = f"酷狗歌单 {sid}"
        self._first = self._page(1)
        self.total = int(self._first.get("count") or 0)

    def _page(self, page: int) -> dict:
        api = ("http://gatewayretry.kugou.com/v2/get_other_list_file"
               f"?specialid={self.sid}&need_sort=1&module=CloudMusic&clientver=11239"
               f"&pagesize={self.PAGE}&specalidpgc={self.sid}&userid=0&page={page}"
               "&type=0&area_code=1&appid=1005")
        query = api.split("?", 1)[1].split("&")
        # 酷狗网关要求的签名：固定盐 + 排序后的查询串 + 固定盐
        sign = hashlib.md5(("OIlwieks28dk2k092lksi2UIkp" + "".join(sorted(query))
                            + "OIlwieks28dk2k092lksi2UIkp").encode()).hexdigest()
        headers = {"User-Agent": "Android9-AndroidPhone-11239-18-0-playlist-wifi",
                   "x-router": "pubsongscdn.kugou.com",
                   "mid": "239526275778893399526700786998289824956",
                   "dfid": "-", "clienttime": str(time.time()).split(".")[0]}
        d = _json(api + "&signature=" + sign, headers)
        return d.get("data") or {}

    def batches(self):
        seen, page, data = 0, 1, self._first
        while page <= 100:
            songs = data.get("info") or []
            if not songs:
                break
            batch = []
            for x in songs:
                raw = (x.get("name") or x.get("filename") or "").strip()
                # 酷狗返回的是「歌手 - 歌名」，拆开
                if " - " in raw:
                    singers, name = raw.split(" - ", 1)
                else:
                    singers, name = "", raw
                batch.append({
                    "name": name.strip(),
                    "singers": singers.strip(),
                    "album": x.get("album_name") or "",
                    "cover": "",
                    "duration": int((x.get("timelen") or 0) / 1000),
                })
            yield [b for b in batch if b["name"]]
            seen += len(songs)
            if seen >= self.total:
                break
            page += 1
            data = self._page(page)


class Text(Playlist):
    channel = "text"

    def __init__(self, text: str):
        self._songs = text_to_songs(text)
        self.total = len(self._songs)
        self.name = time.strftime("文本导入 %m-%d %H:%M")

    def batches(self):
        if self._songs:
            yield self._songs


# ---------------------------------------------------------------- 入口

def open_playlist(value: str) -> Playlist:
    """按链接/文本识别渠道并拉第一页；拿到名字和总数才算成功。"""
    channel = channel_of(value)
    if channel == "netease":
        pl = Netease(_id(value, (r"[?&#]id=(\d+)",)))
    elif channel == "kuwo":
        pl = Kuwo(_id(value, (r"/playlist_detail/(\d+)", r"[?&](?:pid|id)=(\d+)")))
    elif channel == "qq":
        pl = QQ(_id(value, (r"/playlist/(\d+)", r"[?&](?:disstid|id)=(\d+)")))
    elif channel == "kugou":
        pl = Kugou(_id(value, (r"/single/(\d+)\.html?", r"[?&]specialid=(\d+)")))
    elif channel == "text":
        pl = Text(value)
    else:
        raise PlaylistError("认不出这个链接：支持网易云 / 酷我 / QQ 音乐 / 酷狗，"
                            "或者直接粘贴「歌名 - 歌手」列表")
    if pl.total <= 0:
        raise PlaylistError("歌单是空的，或者对方设成了私密")
    return pl
