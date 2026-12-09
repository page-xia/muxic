"""把「国语·我的」「推荐·90后」并进「我的喜欢」，并删掉这两个旧歌单（幂等）。

用法（容器内）：docker exec music-web python /app/tools/merge_likes.py
"""
import os
import sys

sys.path.insert(0, "/app")
from app import db  # noqa: E402


def main():
    db.init()
    phone = os.environ.get("SEED_PHONE", "")
    user = db.get_user(phone)
    if not user:
        print("no user", phone)
        return
    moved, total = db.merge_into_likes(user["id"])
    print(f"并入 {moved} 首，现在「我的喜欢」共 {total} 首")
    print([p["name"] + ":" + str(p["count"]) for p in db.list_playlists(user["id"])])


if __name__ == "__main__":
    main()
