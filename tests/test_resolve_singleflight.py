"""同一首歌被多个客户端/预热同时请求时，只允许一个请求真正打源。"""
import threading
import time
import unittest

from app import music


class ResolveSingleFlightTests(unittest.TestCase):
    def test_same_song_is_resolved_once(self):
        calls = []
        gate = threading.Event()
        item = {"id": "singleflight0001", "name": "SingleFlightTestSong", "singers": "x"}

        def fake_impl(*args, **kwargs):
            calls.append((args, kwargs))
            gate.wait(2)
            return dict(item)

        old = music._resolve_impl
        music._resolve_impl = fake_impl
        music._resolve_cache.clear()
        music._resolve_inflight.clear()
        results = []

        def worker():
            results.append(music.resolve("SingleFlightTestSong", "x", want=123))

        try:
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for t in threads:
                t.start()
            time.sleep(0.1)
            gate.set()
            for t in threads:
                t.join(3)
            self.assertEqual(len(calls), 1, "两个并发请求只能真正打一次源")
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0]["id"], item["id"])
            self.assertEqual(results[1]["id"], item["id"])
        finally:
            music._resolve_impl = old
            music._resolve_cache.clear()
            music._resolve_inflight.clear()


if __name__ == "__main__":
    unittest.main()
