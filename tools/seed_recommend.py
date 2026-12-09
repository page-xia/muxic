"""把 data/recommend.json 里的推荐曲目加成一个歌单（跳过用户已有的同名歌）。

用法（容器内）：docker exec music-web python /app/tools/seed_recommend.py
"""
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, "/app")
from app import db  # noqa: E402

ROOT = Path("/app")
PHONE = os.environ.get("SEED_PHONE", "")


def norm(s):
    return re.sub(r"[^\w\u4e00-\u9fff]", "", (s or "")).lower()


def main():
    db.init()
    user = db.get_user(PHONE)
    if not user:
        print("no user", PHONE)
        return
    uid = user["id"]
    data = json.loads((ROOT / "data" / "recommend.json").read_text(encoding="utf-8"))

    # 用户现有歌名集合（跨所有歌单）
    have = set()
    for pl in db.list_playlists(uid):
        for s in db.playlist_songs(pl["id"]):
            have.add(norm(s["name"]))

    name = "推荐 · 90后"
    with db.conn() as c:
        row = c.execute("SELECT id FROM playlists WHERE user_id=? AND name=?", (uid, name)).fetchone()
    pid = row["id"] if row else db.create_playlist(uid, name, "", 4)

    added = 0
    for _, items in data.items():
        batch = [{"name": n, "singers": ar, "album": "", "cover": "", "duration": 0, "ext": ""}
                 for n, ar in items if norm(n) not in have]
        if batch:
            added += db.add_songs(pid, batch)
            for b in batch:
                have.add(norm(b["name"]))
    print(f"playlist {name}: +{added} 首，总 {len(db.playlist_songs(pid))}")


if __name__ == "__main__":
    main()
