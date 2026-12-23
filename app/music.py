"""musicdl 搜索封装：多源并行、结果归一化、内存缓存。"""
import hashlib
import os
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
_src_lock = threading.Lock()
_src_inflight = {}
_src_last = {}
_src_turn = 0


def _pick_sources(all_sources, warm=False):
    """按「当前并发少、最久没用」挑源：播放和预热都并发探测最多 3 个源。"""
    global _src_turn
    with _src_lock:
        now = time.time()
        ordered = sorted(all_sources, key=lambda s: (_src_inflight.get(s, 0), _src_last.get(s, 0)))
        if ordered:
            offset = _src_turn % len(ordered)
            _src_turn += 1
            ordered = ordered[offset:] + ordered[:offset]
        take = 3
        picked = ordered[:max(1, min(take, len(ordered)))]
        for s in picked:
            _src_last[s] = now
    return picked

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


def search(keyword, sources=None, limit=None, timeout=None, early=None):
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
        for fut in as_completed(futs, timeout=timeout or config.SEARCH_TIMEOUT):
            src = futs[fut]
            try:
                results.extend(fut.result()[:limit])
            except Exception as err:
                errors[src] = f"{type(err).__name__}: {err}"
            # 凑够条数就走，不等慢源（MCP 搜索用，网页搜索仍等全部）
            if early and len(results) >= early:
                break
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
    with _src_lock:
        _src_inflight[src] = _src_inflight.get(src, 0) + 1
    try:
        lock = _fast_locks.setdefault(src, threading.Lock())
        with lock:
            try:
                raw = c.search(keyword=keyword, num_threadings=3)
            except Exception as err:
                print(f"[fast] {src} failed: {type(err).__name__}: {err}", flush=True)
                return []
    finally:
        with _src_lock:
            _src_inflight[src] = max(0, _src_inflight.get(src, 1) - 1)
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


# 版本干扰词：伴奏/纯音乐/翻唱/串烧这类一旦命中，基本不是用户要的那一轨
_VERSION_MARK = re.compile(
    r"伴奏|伴唱|卡拉ok|karaoke|カラオケ|off\s*vocal|纯音乐|纯伴奏|演奏版?|钢琴版|吉他版|"
    r"翻唱|cover|串烧|medley|联唱|改编|抖音|dj\s*版|片段|铃声|试听版?|消音", re.I)
_SINGLE_TITLE_MARK = re.compile(r"\+|串烧|medley|联唱", re.I)


def _artist_tokens(s):
    """歌手串按 / & 、；, ; 切开，逐个人比；「励阳 / 徐君」和「励阳&徐君」算同一个人。"""
    return {t for t in (_norm(x) for x in re.split(r"[/&、,;；+＋]", s or "")) if t}


def _artist_hit(singers, cand_singers):
    a, b = _artist_tokens(singers), _artist_tokens(cand_singers)
    if not a:
        return False
    if a & b:
        return True
    # 有人把「周杰伦」写成「周杰伦 (Jay Chou)」这类，保留一次整串包含
    return bool(_norm(singers)) and _norm(singers) in _norm(cand_singers)


def _suspicious(rec, target):
    """候选是不是「同一首歌的另一个版本」（伴奏/翻唱/串烧）。

    目标标题本身就带这些词时（用户收藏的就是伴奏）放行，否则一律不要。
    """
    hay = f"{rec.get('name') or ''} {rec.get('album') or ''}"
    if _VERSION_MARK.search(hay) and not _VERSION_MARK.search(target):
        return True
    name = rec.get("name") or ""
    if _SINGLE_TITLE_MARK.search(name) and not _SINGLE_TITLE_MARK.search(target):
        return True
    return False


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


_ne_search_cache = {}
_ne_lyric_cache = {}
_NE_TTL = 180.0


def _ne_candidates(name, singers, limit=6):
    key = ((name or "").strip().lower(), (singers or "").strip().lower(), int(limit))
    now = time.time()
    hit = _ne_search_cache.get(key)
    if hit and now - hit[0] < _NE_TTL:
        return hit[1]
    from . import netease_direct
    infos = netease_direct.candidates(name, singers, limit=limit)
    if len(_ne_search_cache) > 500:
        _ne_search_cache.clear()
    _ne_search_cache[key] = (now, infos)
    return infos


def _ne_lyric(song_id):
    if not song_id:
        return ""
    now = time.time()
    hit = _ne_lyric_cache.get(song_id)
    if hit and now - hit[0] < _NE_TTL * 3:
        return hit[1]
    from . import netease_direct
    ly = netease_direct.lyric(song_id) or ""
    if len(_ne_lyric_cache) > 800:
        _ne_lyric_cache.clear()
    _ne_lyric_cache[song_id] = (now, ly)
    return ly


_lyric_probe = {}
_lyric_probe_lock = threading.Lock()


def _song_has_lyrics(name, singers, want=0) -> bool:
    """这首歌本身有没有词（用网易云判定）。

    只用来区分「候选被换成了伴奏」和「本来就是纯音乐/OST」：
    没有这一步，伴奏的标题往往干干净净，靠关键词永远认不出来。
    """
    key = (name, (singers or "").strip())
    with _lyric_probe_lock:
        if key in _lyric_probe:
            return _lyric_probe[key]
    ok = False
    try:
        for info in _ne_candidates(name, singers, limit=4):
            dur = int(info.get("duration_s") or 0)
            if want and dur and abs(dur - int(want)) > max(10, int(int(want) * 0.06)):
                continue
            if len((_ne_lyric(info.get("netease_id")) or "").strip()) > 80:
                ok = True
                break
    except Exception as err:
        print(f"[lyric-probe] {name} 失败: {type(err).__name__}: {err}", flush=True)
    with _lyric_probe_lock:
        if len(_lyric_probe) > 4000:
            _lyric_probe.clear()
        _lyric_probe[key] = ok
    return ok


def _match_score(target_name, singers, rec, want=0):
    """候选打分：标题 2 分 + 歌手 2 分；不相关或明显是片段时返回 None。

    两个入口（三源解析、网易云兜底）都用它，否则兜底那条会把翻唱当正版。
    """
    target, n = _norm(target_name), _norm(rec.get("name"))
    if not target or not n or _suspicious(rec, target_name):
        return None
    d = int(rec.get("duration") or 0)
    if want and d and d < int(want) * 0.5:
        return None
    hit = _artist_hit(singers, rec.get("singers") or "")
    if n == target:
        return 2 + (2 if hit else (-2 if singers else 0))
    if (n in target or target in n) and hit:
        return 2
    return None


def _try_vocal(rec, name, singers, want, exclude_sids):
    """主源结果不够好时问一次网易云，谁更像用谁。

    「不够好」有三种：歌手/标题只沾边（score<4）、时长差太远、或者干脆没歌词
    （这首本该有词）。第三种是伴奏最隐蔽的形态——标题干净得像原版。
    """
    score = _match_score(name, singers, rec, want) or 0
    lyric = len((rec.get("lyric") or "").strip())
    close = _close_enough(rec, want)
    if score >= 4 and close and lyric >= 40:
        return None
    needs = score < 4 or not close
    if not needs and want and lyric < 40:
        needs = _song_has_lyrics(name, singers, want)
    if not needs:
        return None
    alt = _resolve_netease(name, singers, want, exclude_sids=tuple(exclude_sids) + (rec["id"],))
    if not alt:
        return None
    a_score = _match_score(name, singers, {"name": alt.get("name"), "singers": alt.get("singers"),
                                           "duration": alt.get("duration")}, want) or 0
    a_close = _close_enough({"duration": alt.get("duration")}, want)
    a_lyric = len((alt.get("lyric") or "").strip())
    if a_score >= 4 and a_close and (a_score > score or not close or (lyric < 40 <= a_lyric)):
        print(f"[resolve] {name} 主源不够像（score={score} {rec.get('duration')}s 词{lyric}）"
              f" → 网易云 {alt.get('name')[:14]} {alt.get('duration')}s 词{a_lyric}", flush=True)
        return alt
    return None


def _close_enough(rec, want) -> bool:
    """时长和歌单记录对得上（±8s 或 4%）才算「同一轨」，否则只是候选。"""
    if not want:
        return True
    d = int(rec.get("duration") or 0)
    return bool(d) and abs(d - int(want)) <= max(8, int(int(want) * 0.04))


def _resolve_once(name, singers, deadline=9.0, grace=1.2, exclude=(), want=0, exclude_sids=(), warm=False,
                  only_sources=None, match=None, prefer_cache=True):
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
    # 退化关键词会丢掉歌手，但「像不像这首歌」仍要按原始歌名/歌手判，
    # 否则第二遍搜索会把别人的同名歌放进来。
    mname, msingers = match or (name, singers)
    want = int(want or 0)
    banned = set(str(x) for x in (exclude_sids or ()))
    t0 = time.time()

    all_sources = ([x for x in (only_sources or ("bodian", "kuwo", "migu", "qq"))
                    if x not in set(exclude or ())] or ["bodian", "kuwo", "qq"])
    sources = _pick_sources(all_sources, warm=warm)
    remaining = [s for s in all_sources if s not in sources]
    q = _queue.Queue()
    pool = ThreadPoolExecutor(max_workers=len(sources))
    for src in sources:
        fut = pool.submit(_fast_search, src, keyword)
        fut.add_done_callback(lambda f, s=src: q.put((s, f)))

    def _cached_ids():
        # 重新匹配（prefer_cache=False）时不能偏向已缓存的候选，
        # 否则刷一遍数据还是会选回旧的那一条。
        if not prefer_cache:
            return set()
        return {rec["id"] for _, rec in cands if cache.find_local(rec["id"])}

    cands = []          # [(score, rec)]，每轮都会重新排序
    pending = len(sources)   # 还有几个源没回话（预热时要等齐）
    seen = set()
    dead = set()
    first_reply = 0.0
    try:
        while True:
            left = deadline - (time.time() - t0)
            if cands and first_reply and not warm:
                left = min(left, grace - (time.time() - first_reply))
            if left <= 0:
                break
            try:
                _, fut = q.get(timeout=left)
            except _queue.Empty:
                break
            pending -= 1
            try:
                items = fut.result()
            except Exception:
                items = []
            if items and not first_reply:
                first_reply = time.time()
            for it in items:
                # 标题和歌手各 2 分：精确标题但歌手不对（翻唱）只有 0 分，
                # 会输给「歌手对、标题多几个字」的正版（如 伍佰 的 Live 版）。
                score = _match_score(mname, msingers, it, want)
                if score is None:
                    continue
                if it["id"] in seen or it["id"] in banned:
                    continue
                seen.add(it["id"])
                cands.append((score, it))
            cands[:] = rank_candidates(cands, want, _cached_ids())
            # 有精确命中就立刻验；但时长对不上时先别急，等别的源给出更像的那一轨
            if not warm and cands and cands[0][0] >= 4 and _close_enough(cands[0][1], want):
                rec = _verify_first([c for c in cands if c[0] >= 4], dead)
                if rec:
                    alt = _try_vocal(rec, mname, msingers, want, exclude_sids)
                    if alt:
                        pool.shutdown(wait=False, cancel_futures=True)
                        return alt
                    print(f"[resolve] {name} -> {rec['source']} 精确且可播 {time.time()-t0:.1f}s"
                          f" dur={rec.get('duration')} want={want}", flush=True)
                    pool.shutdown(wait=False, cancel_futures=True)
                    _remember(rec)
                    return public(rec, include_lyric=True)
            if pending <= 0:
                break        # 所有源都回过话了（预热攒够就挑最好的）
            if warm and pending <= 1 and cands and cands[0][0] >= 4 and _close_enough(cands[0][1], want)                     and len((cands[0][1].get("lyric") or "").strip()) >= 40:
                break        # 已经有一条完美命中，只剩一个慢源时不再等
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    cands[:] = rank_candidates(cands, want, _cached_ids())
    close = [c for c in cands if _close_enough(c[1], want)]
    rec = _verify_first(close, dead) if close else None
    if rec:
        alt = _try_vocal(rec, mname, msingers, want, exclude_sids)
        if alt:
            return alt
        print(f"[resolve] {name} -> {rec['source']} 可播命中 {time.time()-t0:.1f}s", flush=True)
        _remember(rec)
        return public(rec, include_lyric=True)
    # 剩下的都给不出「时长对得上」的版本：再问没出过手的源，别直接拿别的版本凑合
    if remaining and not only_sources:
        left = deadline - (time.time() - t0)
        if left > 0.5:
            alt = _resolve_once(name, singers, min(4.5, left), grace, exclude, want, exclude_sids,
                                warm=warm, only_sources=remaining, match=match, prefer_cache=prefer_cache)
            if alt:
                return alt
    rec = _verify_first(cands, dead)
    if rec:
        alt = _try_vocal(rec, mname, msingers, want, exclude_sids)
        if alt:
            return alt
        # 歌手明显不是同一个人、时长又对不上：宁可让客户端换源，也别放另一首歌
        if want and not _close_enough(rec, want) and (_match_score(mname, msingers, rec, want) or 0) <= 0:
            print(f"[resolve] {name} 只有别人唱的版本({rec.get('singers')} {rec.get('duration')}s)，不播",
                  flush=True)
            return None
        print(f"[resolve] {name} -> {rec['source']} 时长不符兜底 {rec.get('duration')}/{want} "
              f"{time.time()-t0:.1f}s", flush=True)
        _remember(rec)
        return public(rec, include_lyric=True)
    # 全都校验不过也别直接判死：回退最好的候选，播放端还能换源重试
    if cands:
        rec = cands[0][1]
        print(f"[resolve] {name} -> {rec['source']} 无校验通过，回退候选 {time.time()-t0:.1f}s", flush=True)
        _remember(rec)
        return public(rec, include_lyric=True)
    # 负载均衡只让部分源先抢答；没结果再用剩下的源补一次，避免为了省并发漏掉只在冷门源上的歌
    if remaining and not only_sources:
        left = deadline - (time.time() - t0)
        if left > 0.5:
            return _resolve_once(name, singers, min(3.0, left), grace, exclude, want, exclude_sids,
                                 warm=warm, only_sources=remaining, match=match, prefer_cache=prefer_cache)
    print(f"[resolve] {name} -> 没有结果 {time.time()-t0:.1f}s", flush=True)
    return None

def _clean_title(title):
    """标题里的版本说明会干扰搜索：去掉括号补充和 feat. 后缀。"""
    t = (title or "").strip()
    t = re.sub(r"[\(（\[【].*?[\)）\]】]", " ", t)
    t = re.split(r"\s+(?:feat\.?|ft\.?)\s+", t, flags=re.I)[0]
    # 结尾的「- Live / - Remastered / 现场版」也是版本说明
    t = re.sub(r"\s*-\s*(?:live|remaster(?:ed)?|demo|acoustic|instrumental|karaoke|"
               r"off\s*vocal|现场版?|伴奏|纯音乐).*$", "", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip()
    return t or (title or "").strip()


def _fallback_queries(name, singers):
    """第一次搜不到时的退化关键词：先丢歌手，再去掉标题里的版本说明。"""
    base = (name or "").strip()
    singer = (singers or "").strip()
    clean = _clean_title(base)
    out = []
    if singer:
        out.append((base, ""))
    if clean and _norm(clean) != _norm(base):
        out.append((clean, singer))
        if singer:
            out.append((clean, ""))
    return out


_resolve_lock = threading.Lock()
_resolve_cache = {}
_resolve_inflight = {}


def _copy_item(item):
    return dict(item) if item else None


def resolve(name, singers, deadline=9.0, grace=1.2, exclude=(), want=0, exclude_sids=(), warm=False,
            prefer_cache=True):
    """先按「歌名 + 歌手」搜；搜不到再用退化关键词重试，别让导入歌单里的脏歌手字段直接判死。

    同一个歌名在歌单里被点开/预热多次时，只让第一个请求真正打源，其余等它的结果；
    否则 1,000 个客户端同时点同一首会把源打到限流，后到的请求全部超时。
    """
    if warm:
        # 后台预热不走「谁的答案先到用谁」：宽限到 12 秒，等齐几个源再挑匹配度最高的
        deadline, grace = max(deadline, 8.0), max(grace, 4.0)
    key = ((name or "").strip().lower(), (singers or "").strip().lower(), int(want or 0),
           tuple(exclude or ()), tuple(exclude_sids or ()))
    now = time.time()
    with _resolve_lock:
        hit = _resolve_cache.get(key)
        if hit:
            ttl = 300 if hit[1] else 3
            if now - hit[0] < ttl:
                return _copy_item(hit[1])
        event = _resolve_inflight.get(key)
        owner = event is None
        if owner:
            event = threading.Event()
            _resolve_inflight[key] = event
    if not owner:
        event.wait(timeout=max(1.0, deadline))
        with _resolve_lock:
            hit = _resolve_cache.get(key)
            return _copy_item(hit[1]) if hit else None
    try:
        item = _resolve_impl(name, singers, deadline, grace, exclude, want, exclude_sids, warm=warm,
                             prefer_cache=prefer_cache)
        with _resolve_lock:
            _resolve_cache[key] = (time.time(), item)
            if len(_resolve_cache) > 1000:
                oldest = min(_resolve_cache, key=lambda k: _resolve_cache[k][0])
                _resolve_cache.pop(oldest, None)
        return _copy_item(item)
    finally:
        with _resolve_lock:
            _resolve_inflight.pop(key, None)
        event.set()


def _resolve_netease(name, singers, want=0, exclude_sids=()):
    """前三源全失败才走这里：网易云直连兜底。

    不进 `_pick_sources` 轮转，避免它抢走正常解析、也避免匿名搜索返回的翻唱
    顶掉正规音源的正确版本。NETEASE_FALLBACK=0 可整体关掉。
    """
    if os.environ.get("NETEASE_FALLBACK", "1") == "0":
        return None
    try:
        infos = _ne_candidates(name, singers)
    except Exception as err:
        print(f"[netease] 兜底搜索失败: {type(err).__name__}: {err}", flush=True)
        return None
    cands, ne_ids = [], {}
    for info in infos:
        rec = _normalize("netease", info)
        if not rec or rec["id"] in exclude_sids:
            continue
        score = _match_score(name, singers, rec, want)
        if score is None:
            continue
        cands.append((score, rec))
        ne_ids[rec["id"]] = info.get("netease_id")
    if not cands:
        return None
    cands[:] = rank_candidates(cands, want, ())
    rec = _verify_first(cands)
    if not rec:
        print(f"[netease] {name} 兜底候选都不可播", flush=True)
        return None
    if not rec.get("lyric"):
        try:
            rec["lyric"] = _ne_lyric(ne_ids.get(rec["id"])) or ""
        except Exception:
            pass
    _remember(rec)
    print(f"[resolve] {name} -> netease 兜底命中 {rec['name'][:16]} {time.time()-rec['ts']:.1f}s", flush=True)
    return public(rec, include_lyric=True)


def _resolve_impl(name, singers, deadline=9.0, grace=1.2, exclude=(), want=0, exclude_sids=(), warm=False,
                  prefer_cache=True):
    item = _resolve_once(name, singers, deadline, grace, exclude, want, exclude_sids, warm=warm,
                         prefer_cache=prefer_cache)
    if item:
        return item
    for alt_name, alt_singers in _fallback_queries(name, singers):
        print(f"[resolve] {name} 换关键词重试: {alt_name!r} {alt_singers!r}", flush=True)
        item = _resolve_once(alt_name, alt_singers, min(deadline, 5.0), grace,
                             exclude, want, exclude_sids, warm=warm, match=(name, singers),
                             prefer_cache=prefer_cache)
        if item:
            return item
    return _resolve_netease(name, singers, want, exclude_sids)
