"""音频缓存：本地磁盘 LRU + OSS 上传 + CDN 直链。"""
import json
import os
import queue
import threading
import time
from pathlib import Path

from . import config, probe

os.makedirs(config.CACHE_DIR, exist_ok=True)
_evict_lock = threading.Lock()
AUDIO_EXTS = {"mp3", "flac", "m4a", "aac", "wav", "ogg", "ape", "alac", "wma"}
_oss = None
_oss_ok = False
_uploading = set()
_running = set()
_ulock = threading.Lock()
_audio_commit_callback = None


def set_audio_commit_callback(callback):
    global _audio_commit_callback
    _audio_commit_callback = callback


def _notify_audio_commit(sid: str, path: Path):
    callback = _audio_commit_callback
    if callback is not None:
        try:
            callback(sid, path)
        except Exception as err:
            print(f"[audio-analysis] cache callback failed: {type(err).__name__}", flush=True)


def path_for(sid: str, ext: str) -> Path:
    return Path(config.CACHE_DIR) / f"{sid}.{(ext or 'mp3').lower()}"


def looks_audio(path: Path) -> bool:
    """缓存文件头必须是浏览器能放的音频；kuwo 偶尔会把加密容器伪装成 audio/x-flac。"""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError:
        return False
    if len(head) < 4:
        return False
    if head[:3] == b"ID3":
        return True
    if head[:4] in (b"fLaC", b"OggS", b"RIFF", b"MAC ", b"FORM") or head[4:8] == b"ftyp":
        return True
    return head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


def find_local(sid: str):
    """按 id 在缓存目录里找已落盘的音频（容器重启后内存没了也能播）。

    只认音频后缀：同期目录里还有 <sid>.<ext>.part / <sid>.<ext>.json，别当成音频返回。
    """
    for p in Path(config.CACHE_DIR).glob(f"{sid}.*"):
        ext = p.suffix.lstrip(".").lower()
        if p.is_file() and ext in AUDIO_EXTS:
            if looks_audio(p):
                return p, ext
            print(f"[cache] drop non-audio {p.name}", flush=True)
            try:
                p.unlink()
                sidecar_for(p).unlink(missing_ok=True)
                p.with_name(p.name + ".part").unlink(missing_ok=True)
            except OSError:
                pass
    return None


def sidecar_for(local: Path) -> Path:
    return local.with_name(local.name + ".json")


def write_sidecar(sid: str, rec):
    """记下上游地址：进程重启/内存过期后，靠它把没下完的 .part 续完。"""
    p = sidecar_for(path_for(sid, rec["ext"]))
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps({k: rec.get(k) for k in
                                   ("url", "headers", "ext", "name", "singers", "source", "source_label")},
                                  ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except OSError as err:
        print(f"[sidecar] write failed {err}", flush=True)


def read_sidecar(sid: str):
    """按 id 找 sidecar（ext 未知，用 glob）；找不到或坏了就当没有。"""
    for p in Path(config.CACHE_DIR).glob(f"{sid}.*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("url"):
            d["id"] = sid
            d["_sidecar"] = True
            d.setdefault("headers", {})
            d.setdefault("ext", p.name.rsplit(".", 2)[-2])
            return d
    return None


def drop_sidecar(local: Path):
    try:
        sidecar_for(local).unlink(missing_ok=True)
    except OSError:
        pass


def key_for(sid: str, ext: str) -> str:
    return f"{config.OSS_AUDIO_PREFIX}/{sid}.{(ext or 'mp3').lower()}"


def cdn_url(sid: str, ext: str, audiofx: bool = False) -> str:
    """CDN route with CORS enabled for Web Audio processing when requested."""
    if not config.CDN_BASE:
        return ""
    path = "audio-eq" if audiofx else "audio"
    return f"{config.CDN_BASE}/{path}/{sid}.{(ext or 'mp3').lower()}"


def _client():
    global _oss, _oss_ok
    if _oss is not None or not config.OSS_ENABLED:
        return _oss
    if not (config.OSS_BUCKET and config.OSS_KEY_ID and config.OSS_KEY_SECRET):
        print("[oss] disabled: missing bucket/ak", flush=True)
        return None
    try:
        import oss2
        auth = oss2.Auth(config.OSS_KEY_ID, config.OSS_KEY_SECRET)
        _oss = oss2.Bucket(auth, config.OSS_ENDPOINT, config.OSS_BUCKET)
        _oss_ok = True
        print(f"[oss] ready bucket={config.OSS_BUCKET} endpoint={config.OSS_ENDPOINT}", flush=True)
    except Exception as err:
        print(f"[oss] init failed: {err}", flush=True)
        _oss = None
    return _oss


def oss_has(sid: str, ext: str) -> bool:
    b = _client()
    if not b:
        return False
    try:
        return bool(b.object_exists(key_for(sid, ext)))
    except Exception as err:
        print(f"[oss] exists check failed: {err}", flush=True)
        return False


def fetch_from_oss(sid: str, ext: str, local: Path) -> bool:
    """本地被 LRU 清掉后，从 OSS 拉回一份再对外服务。"""
    b = _client()
    if not b:
        return False
    try:
        if not b.object_exists(key_for(sid, ext)):
            return False
        tmp = local.with_name(local.name + ".part")
        b.get_object_to_file(key_for(sid, ext), str(tmp))
        dur = probe.seconds(tmp)
        if dur is not None and 0 < dur < 30:
            # 早期缓存进去的试听片段：别再拉回来服务
            print(f"[oss] reject short {local.name}: {dur:.0f}s", flush=True)
            try:
                tmp.unlink()
            except OSError:
                pass
            return False
        tmp.replace(local)
        print(f"[oss] restored {local.name}", flush=True)
        if local.stat().st_size > 0:
            _notify_audio_commit(sid, local)
            return True
        return False
    except Exception as err:
        print(f"[oss] restore failed {sid}: {err}", flush=True)
        return False


def _upload(sid: str, ext: str, local: Path):
    b = _client()
    if not b:
        return
    try:
        import mimetypes
        ctype = mimetypes.guess_type(local.name)[0] or "application/octet-stream"
        b.put_object_from_file(key_for(sid, ext), str(local), headers={"Content-Type": ctype})
        print(f"[oss] uploaded {local.name} ({local.stat().st_size}B)", flush=True)
    except Exception as err:
        print(f"[oss] upload failed {local.name}: {err}", flush=True)
    finally:
        with _ulock:
            _uploading.discard(sid)


def upload_async(sid: str, ext: str, local: Path):
    if not config.OSS_ENABLED or not local.exists():
        return
    with _ulock:
        if sid in _uploading:
            return
        _uploading.add(sid)
    threading.Thread(target=_upload, args=(sid, ext, local), daemon=True).start()


def touch(local: Path):
    """更新 mtime，给 LRU 用。"""
    try:
        os.utime(local, None)
    except OSError:
        pass


def claim(sid: str) -> bool:
    """同一首歌只允许一个请求写 .part，避免并发写坏缓存文件。"""
    with _ulock:
        if sid in _running:
            return False
        _running.add(sid)
        return True


def release(sid: str):
    with _ulock:
        _running.discard(sid)


def commit(tmp: Path, final: Path):
    """下载完整后落盘并触发 OSS 上传。试听片段（<30s）直接丢掉，不写缓存也不上 CDN。"""
    if not looks_audio(tmp):
        print(f"[cache] reject non-audio {final.name}", flush=True)
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    dur = probe.seconds(tmp)
    if dur is not None and 0 < dur < 30:
        print(f"[cache] reject short {final.name}: {dur:.0f}s", flush=True)
        try:
            tmp.unlink()
        except OSError:
            pass
        return False
    tmp.replace(final)
    drop_sidecar(final)          # 已经完整了，不再需要续传信息
    touch(final)
    evict()
    upload_async(final.stem, final.suffix.lstrip("."), final)
    _notify_audio_commit(final.stem, final)
    return True


def evict():
    if not _evict_lock.acquire(blocking=False):
        return
    try:
        # 顺手清掉搁浅的 .part 和 sidecar（进程重启后没人续的），免得一直占盘
        cutoff = time.time() - 24 * 3600
        for pat in ("*.part", "*.json"):
            for p in Path(config.CACHE_DIR).glob(pat):
                try:
                    if p.stat().st_mtime < cutoff:
                        p.unlink()
                except OSError:
                    pass
        files = [(p, p.stat()) for p in Path(config.CACHE_DIR).glob("*")
                 if p.is_file() and p.suffix.lower().lstrip(".") in AUDIO_EXTS]
        total = sum(s.st_size for _, s in files)
        limit = config.CACHE_MAX_GB * 1024 ** 3
        if total <= limit:
            return
        for p, s in sorted(files, key=lambda x: x[1].st_mtime):
            if total <= limit:
                break
            if p.suffix == ".part":
                continue
            try:
                p.unlink()
                drop_sidecar(p)
                total -= s.st_size
            except OSError:
                pass
    finally:
        _evict_lock.release()


def stats():
    files = [p for p in Path(config.CACHE_DIR).glob("*")
             if p.is_file() and p.suffix.lower().lstrip(".") in AUDIO_EXTS]
    return {
        "files": len(files),
        "bytes": sum(p.stat().st_size for p in files),
        "max_gb": config.CACHE_MAX_GB,
        # 配置是否就绪（客户端惰性初始化，未用过时 _oss 仍为 None）
        "oss": bool(config.OSS_ENABLED and config.OSS_BUCKET and config.OSS_KEY_ID),
        "oss_ready": _oss is not None,
        "cdn": bool(config.CDN_BASE),
    }


def resume_async(sid: str, url: str, ext: str, headers: dict, total: int):
    """客户端中途断流后，后台把 `.part` 续传到完整，再落盘 + 传 OSS。

    这就是「边播边缓存」：已经流下去的字节不算白费，下次播放直接命中本地/CDN。
    播放走 CDN，后台预热不占客户端带宽，所以不做串行/让路，几首可以并行下。
    """
    if not claim(sid):
        return
    threading.Thread(target=_resume, args=(sid, url, ext, dict(headers or {}), int(total or 0)),
                     daemon=True).start()


# 预热单独排队：固定 worker 数，避免大量客户端同时预热时瞬间拉起几千个下载线程
_warm_queue = queue.Queue(maxsize=2000)
_warm_queued = set()
_warm_lock = threading.Lock()
_warm_started = False


def _warm_worker():
    while True:
        sid, url, ext, headers, total = _warm_queue.get()
        try:
            if claim(sid):
                _resume(sid, url, ext, dict(headers or {}), int(total or 0))
        finally:
            with _warm_lock:
                _warm_queued.discard(sid)
            _warm_queue.task_done()


def warm_async(sid: str, url: str, ext: str, headers: dict, total: int):
    """把预热任务放进全局队列；播放断流仍走 resume_async，保证播放优先。"""
    global _warm_started
    with _warm_lock:
        if sid in _warm_queued or sid in _running:
            return
        _warm_queued.add(sid)
        if not _warm_started:
            for _ in range(4):
                threading.Thread(target=_warm_worker, daemon=True).start()
            _warm_started = True
    try:
        _warm_queue.put_nowait((sid, url, ext, dict(headers or {}), int(total or 0)))
    except queue.Full:
        with _warm_lock:
            _warm_queued.discard(sid)
        print(f"[warm] queue full, drop {sid}", flush=True)


def _resume(sid: str, url: str, ext: str, headers: dict, total: int):
    import httpx

    local = path_for(sid, ext)
    part = local.with_name(local.name + ".part")
    headers.pop("Range", None)
    headers["Accept-Encoding"] = "identity"
    try:
        for _ in range(3):
            have = part.stat().st_size if part.exists() else 0
            if total and have >= total:
                break
            hh = dict(headers)
            if have:
                hh["Range"] = f"bytes={have}-"
            with httpx.stream("GET", url, headers=hh, timeout=180, follow_redirects=True) as r:
                if r.status_code == 416:
                    break
                if r.status_code >= 400:
                    print(f"[resume] {sid} upstream {r.status_code}", flush=True)
                    return
                if r.status_code == 200 and have:
                    # 上游不支持断点续传，只能整段重下
                    part.unlink(missing_ok=True)
                    have = 0
                with open(part, "ab") as f:
                    for chunk in r.iter_bytes():
                        f.write(chunk)
            if not total or part.stat().st_size >= total:
                break
            time.sleep(1)
        if part.exists() and part.stat().st_size > 0 and (not total or part.stat().st_size >= total):
            if commit(part, local):
                print(f"[resume] {local.name} cached ({local.stat().st_size}B)", flush=True)
            else:
                print(f"[resume] {sid} 非音频，已丢弃", flush=True)
        else:
            print(f"[resume] {sid} incomplete, kept part", flush=True)
    except Exception as err:
        print(f"[resume] {sid} failed: {type(err).__name__}: {err}", flush=True)
    finally:
        release(sid)
