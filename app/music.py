"""musicdl 搜索封装：多源并行、结果归一化、内存缓存。"""
import hashlib
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests as _requests

# musicdl 部分第三方解析接口没传 timeout，会永久阻塞；在进程内统一补默认超时
_orig_request = _requests.sessions.Session.request


def _request_with_timeout(self, method, url, **kwargs):
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = (8, 20)
    return _orig_request(self, method, url, **kwargs)


_requests.sessions.Session.request = _request_with_timeout

import musicdl.modules.sources as _sources  # noqa: E402
from musicdl.modules.utils.logger import LoggerHandle

from . import cache, config, probe

_CLASSES = {}
for _name in ("Netease", "Kuwo", "QQ", "Migu", "Kugou", "Qianqian", "Bodian", "FiveSing"):
    _cls = getattr(_sources, _name + "MusicClient", None)
    if _cls:
        _CLASSES[_name.lower()] = _cls

_logger = LoggerHandle()
_clients = {}
_locks = {s: threading.Lock() for s in config.SOURCES}
_store = {}          # sid -> record
_store_lock = threading.Lock()
_search_cache = {}   # keyword -> (ts, [sids])

MAX_STORE = 8000
# 只保留可直接播放的格式；mgg/mflac/qmc/kwm 等是平台加密容器，浏览器播不了
AUDIO_EXTS = {"mp3", "flac", "m4a", "aac", "wav", "ogg", "ape", "alac", "wma"}
BAD_SUFFIX = (".mgg", ".mflac", ".mflac0", ".qmc0", ".qmc2", ".qmc3", ".qmcflac",
              ".qmogg", ".kwm", ".xm", ".tm0", ".tm3")


_fast_clients = {}   # 专给「歌单秒播」用的轻量客户端：每源只要 4 条
_fast_locks = {}


def _fast_client(src: str):
    cls = _CLASSES.get(src)
    if not cls:
        return None
    c = _fast_clients.get(src)
    if c is None:
        c = cls(search_size_per_source=3, disable_print=True, logger_handle=_logger, max_retries=1)
        _fast_clients[src] = c
        _fast_locks[src] = threading.Lock()
    return c


def _client(src: str):
    cls = _CLASSES.get(src)
    if not cls:
        return None
    c = _clients.get(src)
    if c is None:
        c = cls(search_size_per_source=config.SEARCH_SIZE, disable_print=True,
                logger_handle=_logger, max_retries=2)
        _clients[src] = c
    return c


def _get(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _dur_s(text):
    if not text:
        return 0
    parts = str(text).split(":")
    try:
        parts = [int(p) for p in parts]
    except ValueError:
        return 0
    sec = 0
    for p in parts:
        sec = sec * 60 + p
    return sec


def _sid(source, name, singers, album, ext):
    raw = "|".join([source, (name or "").strip(), (singers or "").strip(),
                    (album or "").strip(), (ext or "").lower()])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _normalize(src, info):
    url = _get(info, "download_url")
    status = _get(info, "download_url_status") or {}
    if not isinstance(url, str) or not url.startswith("http"):
        return None
    if isinstance(status, dict) and status.get("ok") is False:
        return None
    name = _get(info, "song_name") or ""
    singers = _get(info, "singers") or ""
    album = _get(info, "album") or ""
    ext = (_get(info, "ext") or "").lower()
    if ext not in AUDIO_EXTS or url.lower().split("?")[0].endswith(BAD_SUFFIX):
        return None
    sid = _sid(src, name, singers, album, ext)
    size = _get(info, "file_size_bytes") or 0
    lyric = _get(info, "lyric") or ""
    if not isinstance(lyric, str) or lyric.strip().upper() in {"NULL", "NONE"}:
        lyric = ""
    rec = {
        "id": sid,
        "name": name,
        "singers": singers,
        "album": album,
        "ext": ext,
        "size": int(size or 0),
        "size_text": _get(info, "file_size") or "",
        "duration": _get(info, "duration_s") or _dur_s(_get(info, "duration")),
        "cover": _get(info, "cover_url") or "",
        "source": src,
        "source_label": config.SOURCE_LABELS.get(src, src),
        "bitrate": _get(info, "bitrate") or 0,
        "lyric": lyric,
        "url": url,
        "headers": _get(info, "default_download_headers") or {},
        "ts": time.time(),
    }
    return rec


def _remember(rec):
    with _store_lock:
        _store[rec["id"]] = rec
        if len(_store) > MAX_STORE:
            cutoff = time.time() - config.RESULT_TTL
            for k in [k for k, v in _store.items() if v["ts"] < cutoff][:2000]:
                _store.pop(k, None)


def get(sid):
    rec = _store.get(sid)
    if not rec or time.time() - rec["ts"] > config.RESULT_TTL:
        return None
    return rec


def _search_one(src, keyword):
    c = _client(src)
    if c is None:
        return []
    lock = _locks.setdefault(src, threading.Lock())
    with lock:
        try:
            raw = c.search(keyword=keyword, num_threadings=5)
        except Exception as err:  # 单源失败不影响整体
            print(f"[search] {src} failed: {type(err).__name__}: {err}", flush=True)
            return []
    out = []
    for info in raw or []:
        try:
            rec = _normalize(src, info)
        except Exception:
            rec = None
        if rec:
            out.append(rec)
    return out


def search(keyword, sources=None, limit=None):
    keyword = (keyword or "").strip()
    if not keyword:
        return {"keyword": keyword, "items": [], "errors": {}, "elapsed": 0}
    sources = [s for s in (sources or config.SOURCES) if s in _CLASSES]
    limit = limit or config.SEARCH_SIZE
    t0 = time.time()
    results, errors = [], {}
    pool = ThreadPoolExecutor(max_workers=max(1, len(sources)))
    futs = {pool.submit(_search_one, s, keyword): s for s in sources}
    try:
        for fut in as_completed(futs, timeout=config.SEARCH_TIMEOUT):
            src = futs[fut]
            try:
                results.extend(fut.result()[:limit])
            except Exception as err:
                errors[src] = f"{type(err).__name__}: {err}"
    except Exception:
        for fut, src in futs.items():
            if not fut.done():
                errors[src] = "timeout"
    pool.shutdown(wait=False, cancel_futures=True)

    # 同名同源去重（保留体积最大的那条，通常是高码率版本）
    best = {}
    for rec in results:
        key = (rec["source"], rec["name"], rec["singers"])
        cur = best.get(key)
        if cur is None or rec["size"] > cur["size"]:
            best[key] = rec
    items = sorted(best.values(), key=lambda r: (r["source"], r["name"]))
    for rec in items:
        _remember(rec)
    return {
        "keyword": keyword,
        "items": [public(r) for r in items],
        "errors": errors,
        "elapsed": round(time.time() - t0, 2),
    }


def public(rec, include_lyric=False):
    d = {k: rec[k] for k in ("id", "name", "singers", "album", "ext", "size",
                             "size_text", "duration", "cover", "source", "source_label")}
    d["quality"] = (rec["ext"] or "").upper() + (f" {rec['bitrate']}k" if rec.get("bitrate") else "")
    d["has_lyric"] = bool((rec.get("lyric") or "").strip())
    if include_lyric:
        d["lyric"] = rec.get("lyric") or ""
    return d


def _norm(s):
    return re.sub(r"[^\w一-鿿]", "", (s or "")).lower()


def _fast_search(src, keyword):
    c = _fast_client(src)
    if c is None:
        return []
    lock = _fast_locks.setdefault(src, threading.Lock())
    with lock:
        try:
            raw = c.search(keyword=keyword, num_threadings=3)
        except Exception as err:
            print(f"[fast] {src} failed: {type(err).__name__}: {err}", flush=True)
            return []
    out = []
    for info in raw or []:
        try:
            rec = _normalize(src, info)
        except Exception:
            rec = None
        if rec:
            out.append(rec)
    return out


_AUDIO_MAGIC = (b"fLaC", b"OggS", b"RIFF", b"MAC ", b"FORM")

# 音质档位：FLAC/ALAC 这类无损 > m4a/aac/ogg > mp3（同档再比 bitrate）
_FMT_RANK = {"flac": 4, "alac": 4, "wav": 4, "ape": 4, "m4a": 3, "aac": 2, "ogg": 2, "mp3": 1}


def _quality_rank(rec) -> int:
    fmt = _FMT_RANK.get((rec.get("ext") or "").lower(), 0)
    return fmt * 1000 + min(int(rec.get("bitrate") or 0), 999)


def rank_candidates(cands, want=0, cached_ids=()):
    """按「匹配分 → 时长接近度 → 已缓存 → 音质」排序候选。

    want 是客户端给的标称时长：差得太远（>max(45s, 40%)）的候选沉到队尾，
    只有当别的都验不过时才会退回去用它。
    """
    def key(item):
        score, rec = item
        d = int(rec.get("duration") or 0)
        if want and d:
            gap = abs(d - want)
            far = 1 if gap > max(45, int(want * 0.4)) else 0
        else:
            gap, far = 9999, 0        # 时长未知：排在同分候选的后面，但不判死
        return (far, -score, gap, 0 if rec["id"] in cached_ids else 1, -_quality_rank(rec))

    return sorted(cands, key=key)


def _looks_audio(head: bytes) -> bool:
    if len(head) < 4:
        return False
    if head[:3] == b"ID3":  # ID3v2 头只有 3 字节，不能和 4 字节魔数一起比
        return True
    if head[:4] in _AUDIO_MAGIC or head[4:8] == b"ftyp":
        return True
    return head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


def _audio_ok(rec) -> bool:
    """拿 4KB 头验一下：能下、状态码正常、字节像音频、而且不是试听片段。

    FLAC 的 STREAMINFO / MP3 的 Xing 头都在前几 KB 里，可以直接算出时长，
    小于 30 秒的一律判死（换下一个候选），避免「解析成功、点开只有 12 秒」。
    """
    import httpx

    h = {"User-Agent": config.UA, "Accept-Encoding": "identity", "Range": "bytes=0-4095"}
    h.update({k: v for k, v in (rec.get("headers") or {}).items() if isinstance(v, str)})
    try:
        with httpx.stream("GET", rec["url"], headers=h, timeout=8, follow_redirects=True) as r:
            if r.status_code >= 400:
                return False
            first = next(r.iter_raw(), b"")
    except Exception:
        return False
    if not _looks_audio(first):
        return False
    dur = probe.seconds_from_bytes(first, rec.get("size"))
    if dur is not None and 0 < dur < 30:
        print(f"[resolve] {rec['name'][:16]}@{rec['source']} 只有 {dur:.0f}s，判为试听片段", flush=True)
        return False
    return True


def _verify_first(cands, dead=None):
    """按分数从高到低挑第一个真正能播的（已判死的直接跳过）。"""
    dead = dead if dead is not None else set()
    bad = 0
    for score, rec in cands:
        if rec["id"] in dead:
            continue
        if _audio_ok(rec):
            if bad:
                print(f"[resolve] 跳过 {bad} 个不可播候选", flush=True)
            return rec
        bad += 1
        dead.add(rec["id"])
        print(f"[resolve] {rec['name'][:16]}@{rec['source']} 校验失败({rec['ext']})", flush=True)
    return None


def resolve(name, singers, deadline=9.0, grace=1.2, exclude=(), want=0, exclude_sids=()):
    """歌单条目（只有名字+歌手）→ 能播的结果。

    三个源并行抢答；命中后先用 4KB 头校验，不可播就换下一个候选。
    排序不只看出价：时长接近度（避免解析成同名的另一个版本）、已缓存（点开就能放）、
    音质（无损优先）都会影响候选顺序。
    """
    import queue as _queue

    name = (name or "").strip()
    if not name:
        return None
    keyword = f"{name} {singers}".strip()
    target = _norm(name)
    artist = _norm(singers)
    want = int(want or 0)
    banned = set(str(x) for x in (exclude_sids or ()))
    t0 = time.time()

    sources = [x for x in ("bodian", "kuwo", "migu", "qq") if x not in set(exclude or ())] or ["bodian", "kuwo", "qq"]
    q = _queue.Queue()
    pool = ThreadPoolExecutor(max_workers=len(sources))
    for src in sources:
        fut = pool.submit(_fast_search, src, keyword)
        fut.add_done_callback(lambda f, s=src: q.put((s, f)))

    def _cached_ids():
        return {rec["id"] for _, rec in cands if cache.find_local(rec["id"])}

    cands = []          # [(score, rec)]，每轮都会重新排序
    seen = set()
    dead = set()
    first_reply = 0.0
    try:
        while True:
            left = deadline - (time.time() - t0)
            if cands and first_reply:
                left = min(left, grace - (time.time() - first_reply))
            if left <= 0:
                break
            try:
                _, fut = q.get(timeout=left)
            except _queue.Empty:
                break
            try:
                items = fut.result()
            except Exception:
                items = []
            if items and not first_reply:
                first_reply = time.time()
            for it in items:
                n, a = _norm(it["name"]), _norm(it["singers"])
                if n == target:
                    score = 3 if (artist and artist in a) else 2
                elif n and (n in target or target in n):
                    score = 1 if (artist and artist in a) else 0
                else:
                    continue
                if it["id"] in seen or it["id"] in banned:
                    continue
                seen.add(it["id"])
                cands.append((score, it))
            cands[:] = rank_candidates(cands, want, _cached_ids())
            # 有精确命中就立刻验，验不过继续等别的源
            if cands and cands[0][0] == 3:
                rec = _verify_first([c for c in cands if c[0] == 3], dead)
                if rec:
                    print(f"[resolve] {name} -> {rec['source']} 精确且可播 {time.time()-t0:.1f}s"
                          f" dur={rec.get('duration')} want={want}", flush=True)
                    pool.shutdown(wait=False, cancel_futures=True)
                    _remember(rec)
                    return public(rec, include_lyric=True)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    cands[:] = rank_candidates(cands, want, _cached_ids())
    rec = _verify_first(cands, dead)
    if rec:
        print(f"[resolve] {name} -> {rec['source']} 可播命中 {time.time()-t0:.1f}s", flush=True)
        _remember(rec)
        return public(rec, include_lyric=True)
    # 全都校验不过也别直接判死：回退最好的候选，播放端还能换源重试
    if cands:
        rec = cands[0][1]
        print(f"[resolve] {name} -> {rec['source']} 无校验通过，回退候选 {time.time()-t0:.1f}s", flush=True)
        _remember(rec)
        return public(rec, include_lyric=True)
    print(f"[resolve] {name} -> 没有结果 {time.time()-t0:.1f}s", flush=True)
    return None
