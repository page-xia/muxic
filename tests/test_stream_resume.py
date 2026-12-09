"""代理断流续传：上游第一次只发一半就断，服务端要自己按 Range 续上。

回归的是线上真实故障（2026-12-09 20:48）：kuwo 传到 25196772/27578609 字节断流，
服务器把半截响应直接结束，浏览器 <audio> 报 MEDIA_ERR_NETWORK，歌在快放完时被切断。
"""
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ["CACHE_DIR"] = tempfile.mkdtemp(prefix="music-cache-")
os.environ.setdefault("DB_PATH", str(Path(os.environ["CACHE_DIR"]) / "app.db"))

from starlette.requests import Request  # noqa: E402

from app import cache, config, music  # noqa: E402

config.CACHE_DIR = os.environ["CACHE_DIR"]   # 其它测试可能已经先导入过 config
from app.main import _serve  # noqa: E402

PAYLOAD = b"fLaC" + bytes((i * 37) % 256 for i in range(199_996))
CUT_AT = 120_000


class _FlakyUpstream(BaseHTTPRequestHandler):
    requests = []

    def do_GET(self):  # noqa: N802
        rng = self.headers.get("Range", "")
        type(self).requests.append(rng)
        start = 0
        if rng.startswith("bytes="):
            start = int(rng[6:].partition("-")[0] or 0)
        if start > 0:   # 续传请求：正常按 Range 返回
            body = PAYLOAD[start:]
            self.send_response(206)
            self.send_header("Content-Type", "audio/flac")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
            self.end_headers()
            self.wfile.write(body)
            return
        # 第一次：声明完整长度，只发一半就断开连接
        self.send_response(200)
        self.send_header("Content-Type", "audio/flac")
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.end_headers()
        self.wfile.write(PAYLOAD[:CUT_AT])
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, *args):
        pass


class StreamResumeTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FlakyUpstream)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _request(self, range_header=b"bytes=0-"):
        scope = {
            "type": "http", "method": "GET", "path": "/api/stream/test", "raw_path": b"/api/stream/test",
            "query_string": b"", "scheme": "http", "server": ("test", 80), "client": ("127.0.0.1", 1),
            "headers": [(b"range", range_header)],
        }
        return Request(scope)

    async def test_body_is_complete_after_upstream_break(self):
        _FlakyUpstream.requests.clear()
        rec = {
            "id": "resumetest00001", "name": "resume", "singers": "", "album": "", "ext": "flac",
            "size": len(PAYLOAD), "size_text": "", "duration": 180, "cover": "", "source": "fake",
            "source_label": "fake", "bitrate": 0, "lyric": "", "url": self.base + "/audio/x.flac",
            "headers": {}, "ts": 9_999_999_999,
        }
        music._remember(rec)

        resp = await _serve("resumetest00001", self._request(), attachment=False)
        got = b""
        async for chunk in resp.body_iterator:
            got += chunk

        self.assertEqual(len(got), len(PAYLOAD), "客户端收到的字节数必须等于 Content-Length")
        self.assertEqual(got, PAYLOAD, "续传后内容必须和上游原文逐字节一致")
        self.assertEqual(_FlakyUpstream.requests[0], "bytes=0-")
        self.assertEqual(len(_FlakyUpstream.requests), 2, "断流后应自动补一次续传请求")
        self.assertEqual(_FlakyUpstream.requests[1], f"bytes={CUT_AT}-")
        self.assertEqual(resp.headers["content-length"], str(len(PAYLOAD)))
        # 完整落盘：缓存文件大小也要对上
        cached = cache.path_for("resumetest00001", "flac")
        self.assertTrue(cached.exists(), "完整的流应该被提交进缓存")
        self.assertEqual(cached.stat().st_size, len(PAYLOAD))
        self.assertFalse(cache.sidecar_for(cached).exists(), "下完就该清掉 sidecar")

    async def test_resumes_from_part_after_process_restart(self):
        """进程重启后内存记录没了，靠 sidecar + .part 接着下，而不是回 410。"""
        sid = "resumetest00002"
        rec = {
            "id": sid, "name": "resume2", "singers": "", "album": "", "ext": "flac",
            "size": len(PAYLOAD), "size_text": "", "duration": 180, "cover": "", "source": "fake",
            "source_label": "fake", "bitrate": 0, "lyric": "", "url": self.base + "/audio/y.flac",
            "headers": {}, "ts": 9_999_999_999,
        }
        local = cache.path_for(sid, "flac")
        part = local.with_name(local.name + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(PAYLOAD[:CUT_AT])      # 上次只下到这里就重启了
        cache.write_sidecar(sid, rec)
        self.assertIsNone(music.get(sid), "重启后内存里不该有这条记录")
        self.assertIsNone(cache.find_local(sid), "半截文件不能被当成可播的完整文件")
        _FlakyUpstream.requests.clear()

        resp = await _serve(sid, self._request(), attachment=False)
        got = b""
        async for chunk in resp.body_iterator:
            got += chunk

        self.assertEqual(resp.status_code, 200, "续传时对浏览器要按整首 200 返回")
        self.assertEqual(resp.headers["content-length"], str(len(PAYLOAD)))
        self.assertEqual(len(got), len(PAYLOAD))
        self.assertEqual(got, PAYLOAD, "断点前的部分 + 续传部分必须和原文逐字节一致")
        self.assertEqual(_FlakyUpstream.requests, [f"bytes={CUT_AT}-"],
                         "重启续传只能从断点要一次，不要整首重下")
        self.assertEqual(local.stat().st_size, len(PAYLOAD), "续完后要落成完整文件")
        self.assertFalse(cache.sidecar_for(local).exists())

    async def test_resumes_from_part_when_record_still_in_memory(self):
        """重启后客户端先 resolve 了一次，内存记录有了，也不能把 .part 丢掉重下。"""
        sid = "resumetest00003"
        rec = {
            "id": sid, "name": "resume3", "singers": "", "album": "", "ext": "flac",
            "size": len(PAYLOAD), "size_text": "", "duration": 180, "cover": "", "source": "fake",
            "source_label": "fake", "bitrate": 0, "lyric": "", "url": self.base + "/audio/z.flac",
            "headers": {}, "ts": 9_999_999_999,
        }
        local = cache.path_for(sid, "flac")
        part = local.with_name(local.name + ".part")
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(PAYLOAD[:CUT_AT])
        music._remember(rec)                      # 刚 resolve 过，记录在内存里
        _FlakyUpstream.requests.clear()

        resp = await _serve(sid, self._request(), attachment=False)
        got = b""
        async for chunk in resp.body_iterator:
            got += chunk

        self.assertEqual(got, PAYLOAD)
        self.assertEqual(_FlakyUpstream.requests, [f"bytes={CUT_AT}-"],
                         "有内存记录时也要从 .part 断点续，不要整首重下")
        self.assertEqual(local.stat().st_size, len(PAYLOAD))


if __name__ == "__main__":
    unittest.main()
