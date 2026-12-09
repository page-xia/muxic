"""给已经入库的歌单补封面。

1) 先用 data/playlists.json 里的专辑图（按 歌名+歌手 归一化匹配）；
2) 剩下的（推荐歌单）走网易云搜索接口取第一首的专辑图。

用法（容器内）：docker exec music-web python /app/tools/backfill_covers.py
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, "/app")
from app import db  # noqa: E402

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")


def norm(s):
    return re.sub(r"[^\w\u4e00-\u9fff]", "", (s or "")).lower()


def netease_cover(name, singers):
    q = urllib.parse.quote(f"{name} {singers}".strip())
    url = f"https://music.163.com/api/search/get?s={q}&type=1&limit=1"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://music.163.com/"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode("utf-8"))
        songs = (d.get("result") or {}).get("songs") or []
        if songs:
            return (songs[0].get("album") or {}).get("picUrl", "")
    except Exception as err:
        print("lookup failed", name, err, flush=True)
    return ""


def main():
    db.init()
    data = json.loads((Path("/app") / "data" / "playlists.json").read_text(encoding="utf-8"))
    mp = {}
    for k in ("chinese", "japanese", "other"):
        for s in data.get(k) or []:
            if s.get("cover"):
                mp[(norm(s["name"]), norm(s["singers"]))] = s["cover"]

    hit = miss = 0
    pending = []
    with db.conn() as c:
        rows = c.execute("SELECT id, title, singers, cover FROM songs").fetchall()
    for r in rows:
        if r["cover"]:
            hit += 1
            continue
        cov = mp.get((norm(r["title"]), norm(r["singers"])))
        if cov:
            with db.conn() as c:
                c.execute("UPDATE songs SET cover=? WHERE id=?", (cov, r["id"]))
            hit += 1
        else:
            pending.append(r)

    print(f"JSON 命中 {hit}，还要联网补 {len(pending)} 首", flush=True)
    for r in pending:
        cov = netease_cover(r["title"], r["singers"])
        if cov:
            with db.conn() as c:
                c.execute("UPDATE songs SET cover=? WHERE id=?", (cov, r["id"]))
            miss += 1
        time.sleep(0.2)
    print(f"联网补齐 {miss} 首", flush=True)

    with db.conn() as c:
        total = c.execute("SELECT COUNT(*) n FROM songs").fetchone()["n"]
        withcov = c.execute("SELECT COUNT(*) n FROM songs WHERE cover<>''").fetchone()["n"]
    print(f"最终有封面 {withcov}/{total}")


if __name__ == "__main__":
    main()
