"""新建账号（给需要多个人用时开号）。

用法：docker exec music-web python /app/tools/add_user.py 13800000000 密码
"""
import sys

sys.path.insert(0, "/app")
from app import db  # noqa: E402


def main():
    if len(sys.argv) < 3:
        print("usage: add_user.py <phone> <password>")
        return 1
    phone, password = sys.argv[1].strip(), sys.argv[2]
    if len(password) < 6:
        print("密码至少 6 位")
        return 1
    db.init()
    if db.get_user(phone):
        print(f"{phone} 已存在")
        return 1
    uid = db.create_user(phone, password)
    print(f"created user {phone} (id={uid})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
