"""探测 musicdl 各源在服务器上的可用性：搜索耗时、命中数、首个链接是否是音频。

用法（容器内）：docker exec music-web python -u /app/tools/probe_sources.py
"""
import sys
import time
import warnings

warnings.filterwarnings("ignore")
sys.path.insert(0, "/app")

import httpx  # noqa: E402
import musicdl.modules.sources as S  # noqa: E402

CANDIDATES = ["Kuwo", "QQ", "Migu", "Kugou", "Qianqian", "Qianqian", "Bodian", "Bilibili",
              "Lizhi", "Ximalaya", "Mitu", "Soda", "Buguyy", "FiveSing", "TwoT58", "Yinyuedao",
              "Fangpi", "FiveSong", "HTQYY", "Gequbao", "Gequhai", "Gequke", "Heishan", "JBSou",
              "KKWS", "Leedodo", "MGMP3", "MyFreeMP3", "Qingting", "Sgogo", "XiaoBai",
              "Yinyueku", "XMFWAV", "TuneHub", "FMA", "MP3Juice"]

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
MAGIC = (b"fLaC", b"ID3", b"OggS", b"RIFF", b"MAC ", b"FORM")


def is_audio(head):
    if len(head) < 4:
        return False
    if head[:4] in MAGIC or head[4:8] == b"ftyp":
        return True
    return head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


def probe(name):
    cls = getattr(S, name + "MusicClient", None)
    if cls is None:
        return None
    t0 = time.time()
    try:
        c = cls(search_size_per_source=3, disable_print=True, max_retries=1)
        rows = c.search(keyword="晴天", num_threadings=3) or []
    except Exception as err:
        return {"src": name, "err": f"{type(err).__name__}: {err}"[:80], "t": time.time() - t0}
    dt = time.time() - t0
    if not rows:
        return {"src": name, "n": 0, "t": dt, "ok": 0}
    g = (lambda o, k: o.get(k) if isinstance(o, dict) else getattr(o, k, None))
    ok = 0
    for r in rows[:3]:
        u = g(r, "download_url")
        if not isinstance(u, str) or not u.startswith("http"):
            continue
        try:
            resp = httpx.get(u, headers={"User-Agent": UA, "Accept-Encoding": "identity", "Range": "bytes=0-2047"},
                             timeout=12, follow_redirects=True)
            if resp.status_code < 400 and is_audio(resp.content[:16]):
                ok += 1
        except Exception:
            pass
    return {"src": name, "n": len(rows), "ok": ok, "t": dt,
            "sample": g(rows[0], "song_name"), "ext": g(rows[0], "ext")}


def main():
    out = []
    for name in CANDIDATES:
        r = probe(name)
        if r is None:
            continue
        out.append(r)
        if "err" in r:
            print(f"{r['src']:10} ERR {r['t']:5.1f}s {r['err']}", flush=True)
        else:
            print(f"{r['src']:10} n={r['n']:2} playable={r['ok']}/{min(r['n'],3)} {r['t']:5.1f}s "
                  f"{r.get('ext','')} {str(r.get('sample',''))[:18]}", flush=True)
    good = [r["src"] for r in out if r.get("ok", 0) >= 2 and r.get("t", 99) < 15]
    print("\n推荐加入:", ",".join(s.lower() for s in good))


if __name__ == "__main__":
    main()
