"""musicdl web 服务：搜索 / 播放 / 下载 / 缓存(本地+OSS+CDN)。"""
import asyncio
import hashlib
import json
import mimetypes
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from . import audio_analysis, autoeq, cache, config, db, music

APP_DIR = Path(__file__).resolve().parent
WEB_DIR = APP_DIR.parent / "web"
AUTOEQ_PROFILES = autoeq.load_index()
cache.set_audio_commit_callback(audio_analysis.on_audio_cached)
COOKIE = "mw_auth"
COOKIE_MAX_AGE = 30 * 24 * 3600

MIME = {
    "mp3": "audio/mpeg", "flac": "audio/flac", "m4a": "audio/mp4", "aac": "audio/aac",
    "wav": "audio/wav", "ogg": "audio/ogg", "ape": "audio/x-ape", "wma": "audio/x-ms-wma",
}

app = FastAPI(title="musicdl web", docs_url=None, redoc_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1024)


# ---------------- 账号 ----------------
_fails = {}  # phone -> [timestamps]
_regs = {}   # ip -> [timestamps]，注册限流


def require_uid(request: Request) -> int:
    token = request.cookies.get(COOKIE)
    uid = db.unsign(token) if token else None
    if not uid:
        raise HTTPException(401, "请先登录")
    return uid


@app.post("/api/login")
async def api_login(request: Request):
    body = await request.json()
    phone = str(body.get("phone", "")).strip()
    password = str(body.get("password", ""))
    now = time.time()
    hist = [t for t in _fails.get(phone, []) if now - t < 600]
    if len(hist) >= 8:
        raise HTTPException(429, "尝试次数过多，请 10 分钟后再试")
    user = db.get_user(phone)
    if not user or not db.verify_password(password, user["pass_hash"]):
        _fails[phone] = hist + [now]
        raise HTTPException(401, "账号或密码不对")
    _fails.pop(phone, None)
    exp = int(now + COOKIE_MAX_AGE)
    resp = JSONResponse({"ok": True, "phone": phone})
    resp.set_cookie(COOKIE, db.sign(user["id"], exp), max_age=COOKIE_MAX_AGE,
                    httponly=True, samesite="lax", secure=True, path="/")
    return resp


@app.post("/api/register")
async def api_register(request: Request):
    body = await request.json()
    phone = str(body.get("phone", "")).strip()
    password = str(body.get("password", ""))
    if not re.fullmatch(r"1[3-9]\d{9}", phone):
        raise HTTPException(400, "手机号格式不对")
    if not (6 <= len(password) <= 64):
        raise HTTPException(400, "密码请用 6–64 位")
    ip = request.client.host if request.client else "-"
    now = time.time()
    hist = [t for t in _regs.get(ip, []) if now - t < 3600]
    if len(hist) >= 5:
        raise HTTPException(429, "注册太频繁了，过一会儿再试")
    if db.get_user(phone):
        raise HTTPException(400, "这个手机号已经注册过了")
    uid = db.create_user(phone, password)
    db.default_playlist(uid)   # 新号默认带「我的喜欢」
    _regs[ip] = hist + [now]
    exp = int(now + COOKIE_MAX_AGE)
    resp = JSONResponse({"ok": True, "phone": phone})
    resp.set_cookie(COOKIE, db.sign(uid, exp), max_age=COOKIE_MAX_AGE,
                    httponly=True, samesite="lax", secure=True, path="/")
    print(f"[register] {phone} ip={ip}", flush=True)
    return resp


@app.post("/api/logout")
async def api_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@app.get("/api/me")
async def api_me(uid: int = Depends(require_uid)):
    user = db.get_user_by_id(uid)
    return {"phone": user["phone"], "playlists": db.list_playlists(uid)}


_import_jobs = {}
_import_quota = {}


def _default_name(uid: int) -> str:
    """解析不到原名时的兜底：「默认歌单 1」「默认歌单 2」…"""
    used = set()
    for p in db.list_playlists(uid):
        m = re.fullmatch(r"默认歌单\s*(\d+)", p["name"] or "")
        if m:
            used.add(int(m.group(1)))
    n = 1
    while n in used:
        n += 1
    return f"默认歌单 {n}"


def _unique_name(uid: int, name: str) -> str:
    """新歌单重名时加序号，避免和已有歌单撞名。"""
    names = {p["name"] for p in db.list_playlists(uid)}
    if name not in names:
        return name
    i = 2
    while f"{name} {i}" in names:
        i += 1
    return f"{name} {i}"


def _netease_import(job: str, uid: int, pid: str):
    import urllib.parse
    import urllib.request

    j = _import_jobs[job]

    def get(u):
        req = urllib.request.Request(u, headers={"User-Agent": config.UA, "Referer": "https://music.163.com/"})
        with urllib.request.urlopen(req, timeout=25) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        pl = (get(f"https://music.163.com/api/v6/playlist/detail?id={pid}&n=1000") or {}).get("playlist") or {}
        j["name"] = pl.get("name") or ""
        ids = [t["id"] for t in pl.get("trackIds") or []]
        j["total"] = len(ids)
        if not ids:
            j["status"] = "done"
            j["error"] = "这个歌单是空的或不可见"
            return
        base = (j["name"] or "").strip() or _default_name(uid)
        j["name"] = _unique_name(uid, base)
        dest = db.create_playlist(uid, j["name"])
        j["playlist"] = dest
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            q = urllib.parse.quote(json.dumps(chunk, separators=(",", ":")))
            dd = get(f"https://music.163.com/api/song/detail?ids={q}")
            batch = []
            for x in dd.get("songs") or []:
                batch.append({
                    "name": x.get("name", ""),
                    "singers": " / ".join(a.get("name", "") for a in x.get("artists") or []),
                    "album": (x.get("album") or {}).get("name", ""),
                    "cover": (x.get("album") or {}).get("picUrl", ""),
                    "duration": int((x.get("duration") or 0) / 1000),
                })
            if batch:
                j["added"] += db.add_songs(dest, batch)
        if j["added"] <= 0:
            db.delete_playlist(uid, dest)
            j["playlist"] = 0
        j["status"] = "done"
        print(f"[import] {pid} {j['name']} -> playlist {j['playlist']}: {j['added']}/{j['total']}", flush=True)
    except Exception as err:
        j["status"] = "error"
        j["error"] = f"{type(err).__name__}: {err}"
        print(f"[import] {pid} failed: {err}", flush=True)


@app.post("/api/import")
async def api_import(request: Request, uid: int = Depends(require_uid)):
    body = await request.json()
    url = str(body.get("url", "")).strip()
    m = re.search(r"[?&#]id=(\d+)", url)
    if not m:
        raise HTTPException(400, "链接里找不到歌单 id，形如 .../playlist?id=123456")
    if "music.163" not in url and "163cn.tv" not in url and "y.music.163" not in url:
        raise HTTPException(400, "目前只支持网易云歌单链接")
    now = time.time()
    hist = [t for t in _import_quota.get(uid, []) if now - t < 600]
    if len(hist) >= 5:
        raise HTTPException(429, "导入太频繁，过一会儿再试")
    _import_quota[uid] = hist + [now]
    job = secrets.token_hex(6)
    _import_jobs[job] = {"status": "running", "added": 0, "total": 0, "name": "", "error": "", "playlist": 0}
    threading.Thread(target=_netease_import, args=(job, uid, m.group(1)), daemon=True).start()
    return {"job": job}


@app.get("/api/import/{job}")
async def api_import_status(job: str, uid: int = Depends(require_uid)):
    j = _import_jobs.get(job)
    if not j:
        raise HTTPException(404, "任务不存在或已过期")
    return j


@app.get("/api/likes")
async def api_likes(uid: int = Depends(require_uid)):
    pid = db.default_playlist(uid)
    return {"playlist_id": pid, "keys": list(db.song_keys(pid).keys())}


@app.post("/api/likes/toggle")
async def api_likes_toggle(request: Request, uid: int = Depends(require_uid)):
    return db.toggle_like(uid, await request.json())


@app.get("/api/playlists/{pid}")
async def api_playlist(pid: int, uid: int = Depends(require_uid)):
    pl = db.own_playlist(uid, pid)
    if not pl:
        raise HTTPException(404, "歌单不存在")
    return {"id": pid, "name": pl["name"], "songs": db.playlist_songs(pid)}


@app.post("/api/playlists/{pid}/add")
async def api_playlist_add(pid: int, request: Request, uid: int = Depends(require_uid)):
    if not db.own_playlist(uid, pid):
        raise HTTPException(404, "歌单不存在")
    body = await request.json()
    items = body.get("items") or ([body["item"]] if body.get("item") else [])
    added = db.add_songs(pid, items)
    return {"ok": True, "added": added}


@app.post("/api/playlists")
async def api_create_playlist(request: Request, uid: int = Depends(require_uid)):
    body = await request.json()
    name = str(body.get("name", "")).strip()[:40]
    if not name:
        raise HTTPException(400, "歌单名不能为空")
    pid = db.create_playlist(uid, name, "", 9)
    return {"id": pid, "name": name}


@app.post("/api/playlists/{pid}/rename")
async def api_rename_playlist(pid: int, request: Request, uid: int = Depends(require_uid)):
    body = await request.json()
    name = str(body.get("name", "")).strip()[:40]
    if not name:
        raise HTTPException(400, "歌单名不能为空")
    if not db.rename_playlist(uid, pid, name):
        raise HTTPException(400, "「我的喜欢」不能改名，或者歌单不存在")
    return {"ok": True, "name": name}


@app.delete("/api/playlists/{pid}")
async def api_delete_playlist(pid: int, uid: int = Depends(require_uid)):
    if not db.delete_playlist(uid, pid):
        raise HTTPException(400, "「我的喜欢」不能删除，或者歌单不存在")
    return {"ok": True}


@app.post("/api/playlists/{pid}/remove")
async def api_remove_many(pid: int, request: Request, uid: int = Depends(require_uid)):
    if not db.own_playlist(uid, pid):
        raise HTTPException(404, "歌单不存在")
    body = await request.json()
    return {"ok": True, "removed": db.delete_songs(pid, body.get("rows") or [])}


@app.delete("/api/playlists/{pid}/songs/{row}")
async def api_playlist_del(pid: int, row: int, uid: int = Depends(require_uid)):
    return {"ok": db.delete_song(uid, pid, row)}


@app.post("/api/resolve")
async def api_resolve(request: Request, uid: int = Depends(require_uid)):
    """歌单里的条目只有名字/歌手，播放前用搜索换一个可用结果。

    客户端会把这一行的标称时长传上来（want）和刚失败的那个 sid（exclude_sids），
    服务端据此把「时长对得上、已经缓存过、音质更好」的候选排到前面。
    """
    body = await request.json()
    row = int(body.get("row") or 0)
    exclude = body.get("exclude") or []
    exclude_sids = body.get("exclude_sids") or []
    item = await asyncio.to_thread(music.resolve, body.get("name", ""), body.get("singers", ""),
                                   exclude=[str(x) for x in exclude],
                                   want=int(body.get("duration") or 0),
                                   exclude_sids=[str(x) for x in exclude_sids])
    if not item:
        raise HTTPException(404, "没搜到这首歌，换个源或稍后再试")
    if row:
        db.set_song_sid(row, item["id"], item.get("ext", ""), item.get("lyric", ""))
        db.set_song_cover(row, item.get("cover", ""))
    return item


@app.get("/api/audio-profiles")
async def api_audio_profiles(q: str = "", limit: int = 30, uid: int = Depends(require_uid)):
    return {"items": autoeq.search_profiles(AUTOEQ_PROFILES, q, limit)}


@app.get("/api/audio-profile/{profile_id}")
async def api_audio_profile(profile_id: str, uid: int = Depends(require_uid)):
    if not re.fullmatch(r"[0-9a-f]{16}", profile_id):
        raise HTTPException(404, "AutoEq 配置不存在")
    try:
        return await autoeq.fetch_profile(profile_id, AUTOEQ_PROFILES, config.CACHE_DIR)
    except (KeyError, FileNotFoundError):
        raise HTTPException(404, "该型号没有可用的 Parametric EQ 配置")
    except (httpx.HTTPError, ValueError) as err:
        print(f"[autoeq] profile fetch failed: {type(err).__name__}", flush=True)
        raise HTTPException(502, "AutoEq 配置暂时无法获取")


@app.post("/api/audio-metrics/{sid}")
async def api_audio_metrics(sid: str, uid: int = Depends(require_uid)):
    if not re.fullmatch(r"[0-9a-f]{16}", sid):
        raise HTTPException(404, "歌曲音频 id 无效")
    metric = db.get_audio_metric(sid)
    if metric:
        return {"status": "ready", **metric, "target_lufs": audio_analysis.TARGET_LUFS,
                "peak_limit_db": audio_analysis.TRUE_PEAK_LIMIT_DBTP}
    found = cache.find_local(sid)
    rec = None if found else (music.get(sid) or cache.read_sidecar(sid))
    if not found and not rec:
        return {"status": "unavailable"}
    path = found[0] if found else None
    if path:
        cache.touch(path)
    status, metric = audio_analysis.request_analysis(sid, path)
    if status == "ready" and metric:
        return {"status": "ready", **metric, "target_lufs": audio_analysis.TARGET_LUFS,
                "peak_limit_db": audio_analysis.TRUE_PEAK_LIMIT_DBTP}
    if status == "pending" and rec:
        headers = {"User-Agent": config.UA}
        headers.update({k: v for k, v in (rec.get("headers") or {}).items() if isinstance(v, str)})
        cache.resume_async(sid, rec["url"], rec["ext"], headers,
                           int(rec.get("size") or 0) if rec.get("_sidecar") else 0)
    return {"status": status}


@app.get("/api/lyrics/{sid}")
async def api_lyrics(sid: str, uid: int = Depends(require_uid)):
    """歌词按 sid 获取：命中内存/缓存记录时直接返回，否则按名字回查一次。"""
    rec = music.get(sid)
    if rec:
        return {"id": sid, "lyric": rec.get("lyric") or ""}
    name, singers = "", ""
    row_match = re.fullmatch(r"row(\d+)", sid or "")
    if row_match:
        row = db.own_song(uid, int(row_match.group(1)))
        if row:
            name, singers = row["name"], row.get("singers", "")
            if row.get("lyric"):
                return {"id": sid, "lyric": row["lyric"]}
    if not name:
        raise HTTPException(404, "找不到这首歌的歌词")
    item = await asyncio.to_thread(music.resolve, name, singers)
    if not item:
        raise HTTPException(404, "没搜到歌词")
    return {"id": item["id"], "lyric": item.get("lyric", "")}


@app.on_event("startup")
def _startup():
    db.init()
    phone = config.SEED_PHONE
    if phone and not db.get_user(phone):
        uid = db.create_user(phone, config.SEED_PASS)
        seed = APP_DIR.parent / "data" / "playlists.json"
        n = db.load_seed(seed, uid) if seed.exists() else 0
        print(f"[seed] user {phone} created, {n} songs imported", flush=True)


@app.get("/api/health")
async def health():
    return {"ok": True, "sources": [s for s in config.SOURCES if s in music._CLASSES],
            "cache": cache.stats()}


@app.get("/api/search")
async def api_search(q: str = "", sources: str = "", limit: int = 0,
                     uid: int = Depends(require_uid)):
    picked = [s.strip() for s in sources.split(",") if s.strip()] or None
    res = await asyncio.to_thread(music.search, q, picked, limit or None)
    return res


def _mime(ext: str, upstream: str = "") -> str:
    return MIME.get((ext or "").lower()) or upstream or "application/octet-stream"


# 已知音频文件头：fLaC / ID3v2(3 字节) / OggS / RIFF(wav) / MAC (ape) / FORM(aiff) / mp4 ftyp / mp3帧同步
_AUDIO_MAGIC = (b"fLaC", b"OggS", b"RIFF", b"MAC ", b"FORM")


def _is_audio(head: bytes) -> bool:
    if len(head) < 4:
        return True  # 太短不判，交给播放器
    if head[:3] == b"ID3":  # ID3v2 头只有 3 字节，不能和 4 字节魔数一起比
        return True
    if head[:4] in _AUDIO_MAGIC or head[4:8] == b"ftyp":
        return True
    return head[0] == 0xFF and (head[1] & 0xE0) == 0xE0  # MPEG/AAC 帧同步


def _filename(rec) -> str:
    name = f"{rec['singers']} - {rec['name']}".strip(" -")
    name = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or rec["id"]
    return f"{name}.{rec['ext']}"


def _file_response(path: Path, request: Request, rec, attachment: bool):
    size = path.stat().st_size
    mime = _mime(rec["ext"])
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "public, max-age=86400",
               "Content-Type": mime}
    if attachment:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(_filename(rec))}"
    rng = request.headers.get("range", "")
    if rng.startswith("bytes="):
        start_s, _, end_s = rng[6:].partition("-")
        try:
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else size - 1
        except ValueError:
            raise HTTPException(416, "bad range")
        if start >= size or start > end:
            raise HTTPException(416, "range not satisfiable",
                                headers={"Content-Range": f"bytes */{size}"})
        end = min(end, size - 1)
        length = end - start + 1
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        headers["Content-Length"] = str(length)

        def iter_file():
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    left -= len(chunk)
                    yield chunk

        return StreamingResponse(iter_file(), status_code=206, headers=headers)
    headers["Content-Length"] = str(size)
    return FileResponse(path, media_type=mime, headers=headers)


async def _serve(sid: str, request: Request, attachment: bool, audiofx: bool = False):
    rec = music.get(sid)
    if not rec:
        # 内存里的搜索结果没了（容器重启/过期），但磁盘上有缓存就照样能放
        found = cache.find_local(sid)
        if found:
            local, ext = found
            if config.CDN_BASE and not attachment:
                return RedirectResponse(cache.cdn_url(sid, ext, audiofx=audiofx), status_code=302)
            cache.touch(local)
            return _file_response(local, request, {"ext": ext, "singers": "", "name": sid, "id": sid},
                                  attachment)
        # 只下了一半的歌：靠 sidecar 里的上游地址接着拉
        rec = cache.read_sidecar(sid)
        if not rec:
            raise HTTPException(410, "搜索结果已过期，请重新搜索")
    ext = rec["ext"]
    local = cache.path_for(sid, ext)

    if local.exists() and local.stat().st_size > 0:
        cache.touch(local)
        if config.CDN_BASE and not attachment:
            return RedirectResponse(cache.cdn_url(sid, ext, audiofx=audiofx), status_code=302)
        return _file_response(local, request, rec, attachment)

    rng = request.headers.get("range", "")
    tmp_path = local.with_name(local.name + ".part")
    # 断点续传：只要 .part 在、客户端要的是整首，就从断点接着要（不管记录来自内存还是 sidecar）。
    # shortcut: 只接 bytes=0-/无 Range 的请求；从中途 Range 进来的不碰 .part，免得写坏顺序流。
    part_have = 0
    if rng in ("", "bytes=0-") and tmp_path.exists():
        part_have = tmp_path.stat().st_size
        known = int((cache.read_sidecar(sid) or {}).get("size") or 0)
        if known and part_have >= known:
            # 半截其实已经下满（上次提交前挂了）：直接落盘当完整文件
            print(f"[proxy] {sid} part already complete ({part_have}B), committing", flush=True)
            try:
                cache.commit(tmp_path, local)
            except OSError as err:
                print(f"[proxy] {sid} commit part failed: {err}", flush=True)
                part_have = 0
            else:
                if config.CDN_BASE and not attachment:
                    return RedirectResponse(cache.cdn_url(sid, ext, audiofx=audiofx), status_code=302)
                return _file_response(local, request, rec, attachment)
    headers = {"User-Agent": config.UA, "Accept-Encoding": "identity"}
    headers.update({k: v for k, v in (rec.get("headers") or {}).items() if isinstance(v, str)})
    if part_have:
        headers["Range"] = f"bytes={part_have}-"
    elif rng:
        headers["Range"] = rng

    client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=60.0), follow_redirects=True)
    try:
        req = client.build_request("GET", rec["url"], headers=headers)
        resp = await client.send(req, stream=True)
    except Exception as err:
        await client.aclose()
        raise HTTPException(502, f"上游请求失败: {err}")

    if resp.status_code >= 400:
        body = await resp.aread()
        await resp.aclose()
        await client.aclose()
        if resp.status_code in (401, 403, 404, 410):
            raise HTTPException(410, "上游链接已失效，请重新搜索")
        raise HTTPException(502, f"上游返回 {resp.status_code}: {body[:120]!r}")

    up_len = resp.headers.get("content-length")
    if part_have and resp.status_code != 206:
        # 上游不认 Range（回了 200 整首）：旧半截只能丢掉，从头来
        print(f"[proxy] {sid} upstream ignored resume range, restart from 0", flush=True)
        part_have = 0
    total = str(part_have + int(up_len)) if (part_have and up_len) else up_len
    ctype = resp.headers.get("content-type", "")
    print(f"[proxy] {sid} src={rec.get('source')} ct={ctype} len={total} part={part_have} "
          f"url={rec['url'][:96]}", flush=True)
    # 上游若是 206（浏览器带了 Range），续传要从这个绝对偏移量接着要。
    # part_have > 0 时 state["written"] 本身就是文件里的绝对位置，基址算 0。
    base = 0
    _cr = resp.headers.get("content-range", "")
    if not part_have and _cr.startswith("bytes "):
        try:
            base = int(_cr[6:].split("-")[0])
        except ValueError:
            base = 0

    it = resp.aiter_raw()
    try:
        first = await it.__anext__()
    except StopAsyncIteration:
        first = b""
    # 从 .part 续传时拿到的首块是文件中部，不是文件头，别拿它验音频魔数
    if first and not part_have and not _is_audio(first):
        await resp.aclose()
        await client.aclose()
        print(f"[proxy] {sid} rejected: not audio (first4={first[:4]!r})", flush=True)
        raise HTTPException(502, "上游返回的不是音频数据（可能已加密），请换一个源")
    full = rng in ("", "bytes=0-")
    claimed = bool(full and total and int(total) > 0) and not attachment and cache.claim(sid)
    can_cache = claimed
    out_headers = {"Accept-Ranges": "bytes", "Content-Type": _mime(ext, resp.headers.get("content-type", ""))}
    if total:
        out_headers["Content-Length"] = total
    if resp.headers.get("content-range") and not part_have:
        out_headers["Content-Range"] = resp.headers["content-range"]
    if attachment:
        out_headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(_filename(rec))}"

    state = {"fh": None, "written": part_have}
    keep_part = False
    if can_cache:
        try:
            tmp_path.parent.mkdir(parents=True, exist_ok=True)
            state["fh"] = open(tmp_path, "ab" if part_have else "wb")
            cache.write_sidecar(sid, {**rec, "size": int(total)} if total else rec)
        except OSError as err:
            print(f"[cache] open failed {err}", flush=True)
            can_cache = False

    async def _reopen(offset: int):
        """上游断流后从 offset 续传，返回 (aiter, resp, client)。上游不认 206 就抛错。"""
        h = {k: v for k, v in headers.items() if k.lower() != "range"}
        h["Range"] = f"bytes={offset}-"
        c = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=60.0), follow_redirects=True)
        r = await c.send(c.build_request("GET", rec["url"], headers=h), stream=True)
        if r.status_code != 206:
            errbody = await r.aread()
            await r.aclose()
            await c.aclose()
            raise RuntimeError(f"上游不支持续传({r.status_code}): {errbody[:60]!r}")
        return r.aiter_raw(), r, c

    async def body():
        nonlocal keep_part, it, resp, client
        keep_part = False
        try:
            # 先把 .part 里已有的部分吐出去（断点续传的"断点"）
            if part_have:
                with open(tmp_path, "rb") as pf:
                    left = part_have
                    while left > 0:
                        chunk = pf.read(min(256 * 1024, left))
                        if not chunk:
                            break
                        left -= len(chunk)
                        yield chunk
            pending = first
            retries = 0
            while True:
                if pending:
                    if state["fh"]:
                        state["fh"].write(pending)
                    state["written"] += len(pending)
                    yield pending
                    pending = b""
                try:
                    async for chunk in it:
                        if state["fh"]:
                            state["fh"].write(chunk)
                        state["written"] += len(chunk)
                        yield chunk
                    break                      # 上游正常结束
                except Exception as err:
                    # 上游中途断流：已经给浏览器发了 Content-Length，不能就这么半截收场，
                    # 否则 <audio> 会报 MEDIA_ERR_NETWORK，歌在播到一半时被打断
                    print(f"[proxy] {sid} upstream broke: {type(err).__name__}: {err}", flush=True)
                if not total or state["written"] >= int(total) or retries >= 3:
                    break
                retries += 1
                try:
                    await resp.aclose()
                except Exception:
                    pass
                await client.aclose()
                try:
                    it, resp, client = await _reopen(base + state["written"])
                    print(f"[proxy] {sid} resumed at {state['written']}", flush=True)
                except Exception as err:
                    print(f"[proxy] {sid} resume failed: {type(err).__name__}: {err}", flush=True)
                    break
        finally:
            await resp.aclose()
            await client.aclose()
            if state["fh"]:
                state["fh"].close()
                ok = can_cache and state["written"] == int(total)
                if ok:
                    cache.commit(tmp_path, local)
                    print(f"[cache] stored {local.name} ({state['written']}B)", flush=True)
                elif claimed and state["written"] > 0 and total and int(total) > state["written"]:
                    # 客户端提前断开（浏览器只缓冲一部分）：保留已下载的部分，后台续传
                    keep_part = True
                else:
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
            if claimed:
                cache.release(sid)
                if keep_part:
                    cache.resume_async(sid, rec["url"], ext, headers, int(total))

    # 从 .part 续传时客户端要的是「整首」，上游却回 206，对浏览器得按 200 回
    return StreamingResponse(body(), status_code=200 if part_have else resp.status_code,
                             headers=out_headers)


@app.get("/api/stream/{sid}")
async def api_stream(sid: str, request: Request, uid: int = Depends(require_uid)):
    return await _serve(sid, request, attachment=False,
                        audiofx=request.query_params.get("audiofx") == "1")


@app.get("/api/download/{sid}")
async def api_download(sid: str, request: Request, uid: int = Depends(require_uid)):
    return await _serve(sid, request, attachment=True)


@app.get("/audio-eq/{fname}")
@app.get("/audio/{fname}")
async def cdn_origin(fname: str, request: Request):
    """CDN 回源专用：只服务已缓存的整文件，绝不去上游拉（避免回源超时/放大）。"""
    sid, _, ext = fname.partition(".")
    if not sid or ext.lower() not in MIME:
        raise HTTPException(404)
    local = cache.path_for(sid, ext)
    if not local.exists() or local.stat().st_size == 0:
        if not await asyncio.to_thread(cache.fetch_from_oss, sid, ext, local):
            raise HTTPException(404, "not cached")
    cache.touch(local)
    response = _file_response(local, request, {"ext": ext, "singers": "", "name": sid, "id": sid}, False)
    if request.url.path.startswith("/audio-eq/"):
        response.headers["Access-Control-Allow-Origin"] = "*"
    return response


@app.get("/api/stats")
async def api_stats():
    return cache.stats()


@app.post("/api/warm/{sid}")
async def api_warm(sid: str, uid: int = Depends(require_uid)):
    """手动预热：后台把整首拉完并缓存（前端正常播放不需要调，stream 自己会续传）。"""
    rec = music.get(sid) or cache.read_sidecar(sid)
    if not rec:
        found = cache.find_local(sid)
        if found:
            cache.upload_async(found[0].stem, found[1], found[0])
            return {"ok": True, "cached": True}
        raise HTTPException(410, "expired")
    local = cache.path_for(sid, rec["ext"])
    if local.exists():
        cache.upload_async(sid, rec["ext"], local)
        return {"ok": True, "cached": True}
    headers = {"User-Agent": config.UA}
    headers.update({k: v for k, v in (rec.get("headers") or {}).items() if isinstance(v, str)})
    # 只有 sidecar 里的 size 是上游 content-length（可信）；内存记录的 size 是源元数据
    cache.resume_async(sid, rec["url"], rec["ext"], headers,
                       int(rec.get("size") or 0) if rec.get("_sidecar") else 0)
    return {"ok": True, "cached": False}


def _static_version() -> str:
    h = hashlib.md5()
    for name in ("app.js", "player-timing.js", "style.css"):
        f = WEB_DIR / "static" / name
        if f.exists():
            h.update(f.read_bytes())
    return h.hexdigest()[:8]


STATIC_V = _static_version()


@app.get("/", response_class=HTMLResponse)
async def index():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    base = config.CDN_STATIC_BASE or "/static"
    return HTMLResponse(html.replace("__STATIC_BASE__", base).replace("__V__", STATIC_V))


@app.get("/favicon.ico")
async def favicon():
    p = WEB_DIR / "static" / "favicon.svg"
    if p.exists():
        return FileResponse(p, media_type="image/svg+xml")
    return JSONResponse({}, status_code=404)


@app.exception_handler(HTTPException)
async def http_exc(request: Request, exc: HTTPException):
    # 410/502 这类结果不能被浏览器或 CDN 缓存，否则同一首歌会一直「过期」
    headers = {"Cache-Control": "no-store", **(exc.headers or {})}
    if request.url.path.startswith(("/api/", "/audio/", "/audio-eq/")):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=headers)
    return HTMLResponse(f"<h1>{exc.status_code}</h1><p>{exc.detail}</p>",
                        status_code=exc.status_code, headers=headers)


from fastapi.staticfiles import StaticFiles  # noqa: E402

if (WEB_DIR / "static").exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")
