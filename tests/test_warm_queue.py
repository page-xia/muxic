"""预热队列与源负载均衡：1,000 个客户端同时点歌时不能各自拉起线程/每次都打满四个源。"""
import threading
import time
import unittest

from app import cache, music


class SourceBalanceTests(unittest.TestCase):
    def test_warm_and_playback_both_probe_three_sources(self):
        """预热时间宽裕：同样并发探测 3 个源，等齐后比匹配度，不靠先到先得。"""
        sources = ["bodian", "kuwo", "migu", "qq"]
        seen_warm = set()
        seen_play = set()
        for _ in range(8):
            seen_warm.update(music._pick_sources(sources, warm=True))
            seen_play.update(music._pick_sources(sources, warm=False))
        self.assertEqual(len(music._pick_sources(sources, warm=True)), 3)
        self.assertEqual(len(music._pick_sources(sources, warm=False)), 3)
        self.assertEqual(seen_warm, set(sources), "轮转后每个源都应被预热用到")
        self.assertEqual(seen_play, set(sources), "轮转后每个源都应被播放用到")


class WarmQueueTests(unittest.TestCase):
    def test_warm_queue_dedupes_and_caps_workers(self):
        gate = threading.Event()
        active = 0
        peak = 0
        lock = threading.Lock()

        def fake_resume(sid, url, ext, headers, total):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            gate.wait(2)
            with lock:
                active -= 1

        old_resume, old_claim = cache._resume, cache.claim
        cache._resume = fake_resume
        cache.claim = lambda sid: True
        try:
            sids = [f"warmqueue{i:08d}" for i in range(8)]
            for sid in sids:
                cache.warm_async(sid, "http://example.invalid/x.flac", "flac", {}, 100)
            cache.warm_async(sids[0], "http://example.invalid/x.flac", "flac", {}, 100)
            deadline = time.time() + 2
            while time.time() < deadline:
                with lock:
                    if active >= 4:
                        break
                time.sleep(0.02)
            with lock:
                self.assertLessEqual(peak, 4, "预热 worker 不能超过 4 个")
                self.assertEqual(active, 4, "8 个任务应排队，不应一次拉起 8 个下载线程")
            gate.set()
            deadline = time.time() + 3
            while time.time() < deadline:
                with lock:
                    if active == 0 and cache._warm_queue.empty():
                        break
                time.sleep(0.02)
            self.assertTrue(cache._warm_queue.empty())
            self.assertFalse(cache._warm_queued & set(sids), "完成后队列去重集合要清空")
        finally:
            gate.set()
            cache._resume, cache.claim = old_resume, old_claim


if __name__ == "__main__":
    unittest.main()
