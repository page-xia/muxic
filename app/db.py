"""SQLite：用户、歌单、歌单歌曲。单进程单文件，够用。"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

DB_PATH = os.environ.get("DB_PATH", "/data/music-web/app.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  phone TEXT UNIQUE NOT NULL,
  pass_hash TEXT NOT NULL,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS playlists(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  cover TEXT DEFAULT '',
  sort INTEGER DEFAULT 0,
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS songs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  playlist_id INTEGER NOT NULL,
  sid TEXT DEFAULT '',
  title TEXT NOT NULL,
  singers TEXT DEFAULT '',
  album TEXT DEFAULT '',
  cover TEXT DEFAULT '',
  duration INTEGER DEFAULT 0,
  lyric TEXT DEFAULT '',
  ext TEXT DEFAULT '',
  added_at REAL NOT NULL,
  UNIQUE(playlist_id, title, singers)
);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS mcp_codes(
  code TEXT PRIMARY KEY,
  uid INTEGER NOT NULL,
  created REAL NOT NULL,
  expires REAL NOT NULL,
  used INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS mcp_tokens(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  token_hash TEXT UNIQUE NOT NULL,
  uid INTEGER NOT NULL,
  name TEXT DEFAULT '',
  created REAL NOT NULL,
  last_used REAL,
  revoked INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audio_metrics(
  sid TEXT PRIMARY KEY,
  integrated_lufs REAL NOT NULL,
  true_peak_db REAL NOT NULL,
  gain_db REAL NOT NULL,
  analyzed_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_songs_pl ON songs(playlist_id);
CREATE TABLE IF NOT EXISTS devices(
  k TEXT PRIMARY KEY,
  uid INTEGER NOT NULL,
  kind TEXT NOT NULL,
  created REAL NOT NULL,
  last_seen REAL
);
CREATE INDEX IF NOT EXISTS idx_devices_uid ON devices(uid);
"""


def _connect():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA temp_store=MEMORY")  # 本机/容器里都别用磁盘临时文件
    return conn


@contextmanager
def conn():
    c = _connect()
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        columns = {row["name"] for row in c.execute("PRAGMA table_info(songs)")}
        if "lyric" not in columns:
            c.execute("ALTER TABLE songs ADD COLUMN lyric TEXT DEFAULT ''")


def meta_get(k, default=None):
    with conn() as c:
        row = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return row["v"] if row else default


def meta_set(k, v):
    with conn() as c:
        c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


def get_audio_metric(sid: str):
    with conn() as c:
        row = c.execute(
            "SELECT sid, integrated_lufs, true_peak_db, gain_db, analyzed_at "
            "FROM audio_metrics WHERE sid=?", (sid,)
        ).fetchone()
    return dict(row) if row else None


def set_audio_metric(sid: str, integrated_lufs: float, true_peak_db: float,
                     gain_db: float, analyzed_at: float):
    with conn() as c:
        c.execute(
            "INSERT INTO audio_metrics(sid, integrated_lufs, true_peak_db, gain_db, analyzed_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(sid) DO UPDATE SET "
            "integrated_lufs=excluded.integrated_lufs, true_peak_db=excluded.true_peak_db, "
            "gain_db=excluded.gain_db, analyzed_at=excluded.analyzed_at",
            (sid, integrated_lufs, true_peak_db, gain_db, analyzed_at),
        )


# ---------- MCP：一次性配对码 + Bearer token ----------
MCP_CODE_TTL = 600
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 去掉 0/O/1/I 这类易混字符


def mcp_issue_code(uid: int, ttl: int = MCP_CODE_TTL):
    code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
    now = time.time()
    with conn() as c:
        c.execute("INSERT INTO mcp_codes(code,uid,created,expires,used) VALUES(?,?,?,?,0)",
                  (code, uid, now, now + ttl))
    return code, int(now + ttl)


def mcp_redeem_code(code: str):
    """配对码一次性使用：过期/已用/不存在都返回 None。"""
    code = (code or "").strip().upper()
    if not code:
        return None
    now = time.time()
    with conn() as c:
        row = c.execute("SELECT uid, expires, used FROM mcp_codes WHERE code=?", (code,)).fetchone()
        if not row or row["used"] or row["expires"] < now:
            return None
        c.execute("UPDATE mcp_codes SET used=1 WHERE code=?", (code,))
        return int(row["uid"])


def mcp_new_token(uid: int, name: str = ""):
    raw = "mcp_" + secrets.token_urlsafe(24)
    h = hashlib.sha256(raw.encode()).hexdigest()
    with conn() as c:
        c.execute("INSERT INTO mcp_tokens(token_hash,uid,name,created,last_used,revoked) "
                  "VALUES(?,?,?,?,NULL,0)", (h, uid, (name or "")[:40], time.time()))
    return raw


def mcp_uid_by_token(raw: str) -> int:
    if not raw:
        return 0
    h = hashlib.sha256(raw.encode()).hexdigest()
    with conn() as c:
        row = c.execute("SELECT id, uid FROM mcp_tokens WHERE token_hash=? AND revoked=0", (h,)).fetchone()
        if not row:
            return 0
        c.execute("UPDATE mcp_tokens SET last_used=? WHERE id=?", (time.time(), row["id"]))
        return int(row["uid"])


def mcp_list_tokens(uid: int):
    with conn() as c:
        rows = c.execute("SELECT id, name, created, last_used FROM mcp_tokens "
                         "WHERE uid=? AND revoked=0 ORDER BY id DESC", (uid,)).fetchall()
    return [dict(r) for r in rows]


def mcp_revoke_token(uid: int, tid: int) -> bool:
    with conn() as c:
        cur = c.execute("UPDATE mcp_tokens SET revoked=1 WHERE id=? AND uid=?", (tid, uid))
        return cur.rowcount > 0


def secret_key() -> bytes:
    """签名密钥持久化在库里，重启后 cookie 仍有效。"""
    v = meta_get("secret")
    if not v:
        v = secrets.token_hex(32)
        meta_set("secret", v)
    return v.encode()


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 120_000)
    return f"pbkdf2$120000${salt}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(rounds))
        return hmac.compare_digest(dk.hex(), digest)
    except Exception:
        return False


def sign(uid: int, exp: int) -> str:
    mac = hmac.new(secret_key(), f"{uid}.{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{uid}.{exp}.{mac}"


def unsign(token: str):
    try:
        uid, exp, mac = token.split(".")
        if int(exp) < time.time():
            return None
        want = hmac.new(secret_key(), f"{uid}.{exp}".encode(), hashlib.sha256).hexdigest()[:32]
        return int(uid) if hmac.compare_digest(mac, want) else None
    except Exception:
        return None


# ---------- users ----------
def create_user(phone: str, password: str):
    with conn() as c:
        cur = c.execute("INSERT INTO users(phone, pass_hash, created_at) VALUES(?,?,?)",
                        (phone, hash_password(password), time.time()))
        return cur.lastrowid


def get_user(phone: str):
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE phone=?", (phone,)).fetchone()
    return dict(row) if row else None


def get_user_by_id(uid: int):
    with conn() as c:
        row = c.execute("SELECT id, phone FROM users WHERE id=?", (uid,)).fetchone()
    return dict(row) if row else None


# ---------- devices（卸载重装免登录） ----------
# 存的是凭据的 HMAC，不是明文：App 端凭据是 ANDROID_ID，web 端是服务端签的随机 token。
def _device_hash(kind: str, secret: str) -> str:
    return hmac.new(secret_key(), f"{kind}:{secret}".encode(), hashlib.sha256).hexdigest()[:32]


def bind_device(kind: str, secret: str, uid: int) -> None:
    """把设备凭据绑到账号。同一凭据再登别的号会覆盖，一台设备只留一条。"""
    k = _device_hash(kind, secret)
    now = time.time()
    with conn() as c:
        c.execute("INSERT INTO devices(k, uid, kind, created, last_seen) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(k) DO UPDATE SET uid=excluded.uid, last_seen=excluded.last_seen",
                  (k, uid, kind, now, now))


def device_uid(kind: str, secret: str):
    k = _device_hash(kind, secret)
    with conn() as c:
        row = c.execute("SELECT uid FROM devices WHERE k=?", (k,)).fetchone()
        if not row:
            return None
        c.execute("UPDATE devices SET last_seen=? WHERE k=?", (time.time(), k))
        return row["uid"]


def unbind_device(kind: str, secret: str) -> None:
    k = _device_hash(kind, secret)
    with conn() as c:
        c.execute("DELETE FROM devices WHERE k=?", (k,))


# ---------- playlists ----------
def list_playlists(uid: int):
    with conn() as c:
        rows = c.execute(
            """SELECT p.id, p.name, p.cover, COUNT(s.id) AS count,
                      (SELECT s2.cover FROM songs s2
                        WHERE s2.playlist_id=p.id AND s2.cover<>'' LIMIT 1) AS first_cover
               FROM playlists p LEFT JOIN songs s ON s.playlist_id=p.id
               WHERE p.user_id=? GROUP BY p.id ORDER BY p.sort, p.id""", (uid,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["cover"] = d.get("cover") or d.get("first_cover") or ""
        d.pop("first_cover", None)
        out.append(d)
    return out


def create_playlist(uid: int, name: str, cover: str = "", sort: int = 99):
    with conn() as c:
        cur = c.execute("INSERT INTO playlists(user_id, name, cover, sort, created_at) VALUES(?,?,?,?,?)",
                        (uid, name, cover, sort, time.time()))
        return cur.lastrowid


def rename_playlist(uid: int, pid: int, name: str) -> bool:
    """改歌单名。默认歌单（我的喜欢）按名字被引用，不允许改名。"""
    with conn() as c:
        row = c.execute("SELECT name FROM playlists WHERE id=? AND user_id=?", (pid, uid)).fetchone()
        if not row or row["name"] == LIKES:
            return False
        c.execute("UPDATE playlists SET name=? WHERE id=?", (name, pid))
    return True


def delete_playlist(uid: int, pid: int) -> bool:
    with conn() as c:
        row = c.execute("SELECT name FROM playlists WHERE id=? AND user_id=?", (pid, uid)).fetchone()
        if not row or row["name"] == LIKES:
            return False
        c.execute("DELETE FROM songs WHERE playlist_id=?", (pid,))
        c.execute("DELETE FROM playlists WHERE id=?", (pid,))
    return True


def own_playlist(uid: int, pid: int):
    with conn() as c:
        row = c.execute("SELECT * FROM playlists WHERE id=? AND user_id=?", (pid, uid)).fetchone()
    return dict(row) if row else None


def playlist_songs(pid: int, limit=3000):
    with conn() as c:
        rows = c.execute(
            "SELECT id, sid, title AS name, singers, album, cover, duration, lyric, ext FROM songs "
            "WHERE playlist_id=? ORDER BY id LIMIT ?", (pid, limit)).fetchall()
    return [dict(r) for r in rows]


def _song_key(title, singers):
    """判重用：全角/半角、空格、大小写都不算不同歌（各音源同一首常差这些）。"""
    def n(s):
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s or ""))).lower()
    return n(title), n(singers)


def add_songs(pid: int, songs):
    """songs: [{sid?, name, singers, album, cover, duration, ext?}]，重复的跳过。"""
    added = 0
    with conn() as c:
        have = {_song_key(r["title"], r["singers"]) for r in
                c.execute("SELECT title, singers FROM songs WHERE playlist_id=?", (pid,))}
        for s in songs:
            key = _song_key(s.get("name"), s.get("singers"))
            if key in have:
                continue
            try:
                c.execute(
                    "INSERT INTO songs(playlist_id, sid, title, singers, album, cover, duration, lyric, ext, added_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (pid, s.get("sid", ""), s["name"], s.get("singers", ""), s.get("album", ""),
                     s.get("cover", ""), int(s.get("duration") or 0), s.get("lyric", "") or "", s.get("ext", ""), time.time()))
                added += 1
                have.add(key)
            except sqlite3.IntegrityError:
                continue
    return added


def songs_for_copy(pid: int, rows):
    """按行 id 取出原始记录，用于批量复制到另一个歌单。

    前端曾把行号当 sid 传进来（复制后 sid 变成行 id，播放端每次都要重解析），
    所以复制统一走服务端取原始字段。
    """
    ids = [int(x) for x in rows if str(x).isdigit()]
    if not ids:
        return []
    q = ",".join("?" * len(ids))
    with conn() as c:
        rs = c.execute(
            "SELECT sid, title AS name, singers, album, cover, duration, lyric, ext "
            f"FROM songs WHERE playlist_id=? AND id IN ({q})", [pid] + ids).fetchall()
    return [dict(r) for r in rs]


def own_song(uid: int, row_id: int):
    with conn() as c:
        row = c.execute(
            "SELECT s.id, s.sid, s.title AS name, s.singers, s.album, s.cover, s.duration, s.lyric, s.ext "
            "FROM songs s JOIN playlists p ON p.id=s.playlist_id WHERE s.id=? AND p.user_id=?",
            (row_id, uid)).fetchone()
    return dict(row) if row else None


def song_by_sid(sid: str):
    """CDN 回源兜底：内存记录过期后，用 sid 反查歌名/歌手/时长重新解析。"""
    with conn() as c:
        row = c.execute(
            "SELECT title AS name, singers, album, cover, duration, ext "
            "FROM songs WHERE sid=? LIMIT 1", (sid,)).fetchone()
    return dict(row) if row else None


def song_lyric_by_sid(uid: int, sid: str):
    with conn() as c:
        row = c.execute(
            "SELECT s.lyric FROM songs s JOIN playlists p ON p.id=s.playlist_id "
            "WHERE p.user_id=? AND s.sid=? AND s.lyric<>'' ORDER BY s.id DESC LIMIT 1",
            (uid, sid)).fetchone()
    return row["lyric"] if row else ""


def set_song_sid(row_id: int, sid: str, ext: str, lyric: str = ""):
    with conn() as c:
        c.execute("UPDATE songs SET sid=?, ext=?, lyric=CASE WHEN ?<>'' THEN ? ELSE lyric END WHERE id=?",
                  (sid, ext, lyric or "", lyric or "", row_id))


def set_song_cover(row_id: int, cover: str):
    if not cover:
        return
    with conn() as c:
        c.execute("UPDATE songs SET cover=? WHERE id=? AND (cover IS NULL OR cover='')", (cover, row_id))


def delete_songs(pid: int, rows):
    ids = [int(x) for x in rows if str(x).isdigit() or isinstance(x, int)]
    if not ids:
        return 0
    q = ",".join("?" * len(ids))
    with conn() as c:
        cur = c.execute(f"DELETE FROM songs WHERE playlist_id=? AND id IN ({q})", [pid] + ids)
        return cur.rowcount


def delete_song(uid: int, pid: int, row_id: int):
    if not own_playlist(uid, pid):
        return False
    with conn() as c:
        c.execute("DELETE FROM songs WHERE id=? AND playlist_id=?", (row_id, pid))
    return True


def load_seed(path: Path, uid: int):
    """把 data/playlists.json 灌成 3 个歌单（幂等）。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    plan = [("日语 · 我的", data.get("japanese") or [], 1),
            ("国语 · 我的", data.get("chinese") or [], 2),
            ("其他 · 英文混合", data.get("other") or [], 3)]
    created = 0
    for name, songs, sort in plan:
        if not songs:
            continue
        with conn() as c:
            row = c.execute("SELECT id FROM playlists WHERE user_id=? AND name=?", (uid, name)).fetchone()
            pid = row["id"] if row else create_playlist(uid, name, "", sort)
        created += add_songs(pid, songs)
    return created


LIKES = "我的喜欢"


def norm_key(title: str, singers: str) -> str:
    return re.sub(r"[^\w一-鿿]", "", f"{title or ''}{singers or ''}").lower()


def default_playlist(uid: int, name: str = LIKES) -> int:
    with conn() as c:
        row = c.execute("SELECT id FROM playlists WHERE user_id=? AND name=?", (uid, name)).fetchone()
    return row["id"] if row else create_playlist(uid, name, "", 0)


def song_keys(pid: int):
    """{(标题+歌手) 归一化: 行 id}，给「喜欢」状态比对用。"""
    with conn() as c:
        rows = c.execute("SELECT id, title, singers FROM songs WHERE playlist_id=?", (pid,)).fetchall()
    return {norm_key(r["title"], r["singers"]): r["id"] for r in rows}


def toggle_like(uid: int, song: dict):
    pid = default_playlist(uid)
    key = norm_key(song.get("name"), song.get("singers"))
    keys = song_keys(pid)
    if key in keys:
        with conn() as c:
            c.execute("DELETE FROM songs WHERE id=?", (keys[key],))
        return {"liked": False, "playlist_id": pid}
    add_songs(pid, [{
        "sid": song.get("sid") or "", "name": song.get("name") or "", "singers": song.get("singers") or "",
        "album": song.get("album") or "", "cover": song.get("cover") or "",
        "duration": int(song.get("duration") or 0), "ext": song.get("ext") or "", "lyric": song.get("lyric") or "",
    }])
    return {"liked": True, "playlist_id": pid}


def merge_into_likes(uid: int, names=("国语 · 我的", "推荐 · 90后")):
    """把指定歌单并进「我的喜欢」并删掉旧歌单（幂等）。"""
    likes = default_playlist(uid)
    moved = 0
    for name in names:
        with conn() as c:
            row = c.execute("SELECT id FROM playlists WHERE user_id=? AND name=?", (uid, name)).fetchone()
        if not row:
            continue
        pid = row["id"]
        songs = playlist_songs(pid)
        moved += add_songs(likes, songs)
        with conn() as c:
            c.execute("DELETE FROM songs WHERE playlist_id=?", (pid,))
            c.execute("DELETE FROM playlists WHERE id=?", (pid,))
    return moved, len(playlist_songs(likes))
