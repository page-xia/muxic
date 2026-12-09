"""拉取网易云歌单全量歌曲 -> 去重 -> 按语种拆分，输出 data/playlists.json。

用法：python tools/netease_import.py
说明：/api/v6/playlist/detail 只回前 10 首，所以用 trackIds + /api/song/detail 批量补全。
"""
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

PL = [
    (578391963, "Moe丶凑喜欢的音乐"),
    (5304877342, "华语青春 | 90后校园岁月的流行歌曲"),
    (10079657755, "歌一放起来班味就散了一半"),
    (8608579554, "华语 | 90后回忆杀 时光匆匆用歌声留住青春"),
    (467824586, "【日积月累】的日系良曲"),
]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "playlists.json"

KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")

# 名字里没有假名、但确定是日系的艺人（白名单兜底）
JP_ARTISTS = {
    "米津玄師", "米津玄师", "宇多田ヒカル", "久石让", "久石譲", "坂本龍一", "坂本龙一", "Aimer", "LiSA",
    "RADWIMPS", "澤野弘之", "泽野弘之", "Official髭男dism", "King Gnu", "あいみょん", "YOASOBI",
    "中島美嘉", "中岛美嘉", "浜崎あゆみ", "滨崎步", "西野カナ", "西野加奈", "倉木麻衣", "仓木麻衣",
    "大塚愛", "大冢爱", "大黒摩季", "B'z", "Mr.Children", "SPITZ", "スピッツ", "ZARD", "WANDS",
    "GARNET CROW", "安室奈美恵", "安室奈美惠", "槇原敬之", "平井堅", "平井坚", "コブクロ",
    "いきものがかり", "生物股长", "DREAMS COME TRUE", "MISIA", "Superfly", "YUI", "絢香", "绚香",
    "back number", "amazarashi", "AAA", "Yunomi", "nicamoq", "EGOIST", "supercell", "Kalafina",
    "梶浦由記", "鬼束ちひろ", "鬼束千寻", "尾崎豊", "尾崎丰", "松任谷由実", "竹内まりや", "山下達郎",
    "HoneyWorks", "ナナヲアカリ", "さユり", "三浦大知", "星野源", "秦基博",

    "ClariS", "KANAN", "riya", "千坂", "MONKEY MAJIK", "Goose house", "eufonius", "Lia", "茶太",
    "霜月はるか", "花たん", "鹿乃", "Mili", "MYTH & ROID", "藍井エイル", "南條愛乃", "fripSide",
    "川田まみ", "KOTOKO", "島みやえい子", "菅野よう子", "川井憲次", "折戸伸治", "水樹奈々",
    "田村ゆかり", "堀江由衣", "茅原実里", "高橋洋子", "倖田來未", "中森明菜", "松田聖子", "安全地帯",
    "サザンオールスターズ", "森山直太朗", "福山雅治", "桑田佳祐", "德永英明", "玉置浩二", "中孝介",
    "夏川りみ", "優里", "ヨルシカ", "ずっと真夜中でいいのに。", "なとり", "imase", "Vaundy", "Ado",
    "yama", "SawanoHiroyuki[nZk]", "Senya", "Another Infinity", "senya", "ゆず", "久石譲", "DEPAPEPE",
    "KOKIA", "坂本真綾", "坂本真绫", "中川翔子", "T.M.Revolution", "水樹奈奈", "アンジェラ・アキ",
}


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://music.163.com/"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_detail(pid):
    return get(f"https://music.163.com/api/v6/playlist/detail?id={pid}&n=1000").get("playlist", {})


def fetch_songs(ids):
    out = []
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        q = urllib.parse.quote(json.dumps(chunk, separators=(",", ":")))
        d = get(f"https://music.163.com/api/song/detail?ids={q}")
        for s in d.get("songs") or []:
            out.append({
                "netease_id": s.get("id"),
                "name": s.get("name", ""),
                "singers": " / ".join(a.get("name", "") for a in s.get("artists") or []),
                "album": (s.get("album") or {}).get("name", ""),
                "duration": int((s.get("duration") or 0) / 1000),
                "cover": (s.get("album") or {}).get("picUrl", ""),
            })
        time.sleep(0.3)
    return out


def is_japanese(song, from_jp_playlist=False):
    blob = f"{song['name']} {song['singers']} {song['album']}"
    if KANA.search(blob):
        return True
    for a in re.split(r"\s*/\s*", song["singers"]):
        if a.strip() in JP_ARTISTS:
            return True
    if from_jp_playlist:
        # 日系歌单里，歌手是纯英文/罗马字、歌名没有汉字的，基本是日文
        has_cn_artist = bool(re.search(r"[\u4e00-\u9fff]", song["singers"]))
        has_cn_name = bool(re.search(r"[\u4e00-\u9fff]", song["name"]))
        return (not has_cn_artist) or (has_cn_artist and not has_cn_name)
    return False


def main():
    per, all_songs = {}, []
    for pid, name in PL:
        pl = fetch_detail(pid)
        ids = [t["id"] for t in pl.get("trackIds") or []]
        songs = fetch_songs(ids)
        for s in songs:
            s["from"] = pid
        per[str(pid)] = {"name": pl.get("name") or name, "cover": pl.get("coverImgUrl"), "songs": songs}
        all_songs.extend(songs)
        print(f"{pid} {pl.get('name')}: {len(songs)}/{len(ids)} 首")

    seen, uniq = set(), []
    for s in all_songs:
        keys = {("id", s["netease_id"]),
                ("t", s["name"].strip().lower(), s["singers"].strip().lower())}
        if keys & seen:
            continue
        seen |= keys
        uniq.append(s)

    CJK = re.compile(r"[\u4e00-\u9fff]")
    jp, cn, other = [], [], []
    for s in uniq:
        if is_japanese(s, s["from"] == 467824586):
            jp.append(s)
        elif CJK.search(f"{s['name']} {s['singers']}"):
            cn.append(s)
        else:
            other.append(s)
    print(f"\n合计 {len(all_songs)}，去重后 {len(uniq)}：日语 {len(jp)} / 国语 {len(cn)} / 其他 {len(other)}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"sources": per, "japanese": jp, "chinese": cn, "other": other},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print("->", OUT)


if __name__ == "__main__":
    main()
