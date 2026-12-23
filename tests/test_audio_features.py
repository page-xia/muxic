import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import audio_analysis, autoeq, db


class AutoEqParsingTests(unittest.TestCase):
    def test_index_entry_builds_safe_pinned_profile_path(self):
        rows = autoeq.parse_index_markdown(
            "# Index\n"
            "- [Sennheiser HD 800](./oratory1990/over-ear/Sennheiser%20HD%20800) by oratory1990\n"
            "- [1MORE Aero (ANC Off)](./HypetheSonics/GRAS%20RA0045%20in-ear/1MORE%20Aero%20(ANC%20Off)) by HypetheSonics on GRAS RA0045\n"
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["name"], "Sennheiser HD 800")
        self.assertEqual(rows[0]["source"], "oratory1990")
        self.assertEqual(
            rows[0]["profile_file"],
            "results/oratory1990/over-ear/Sennheiser HD 800/Sennheiser HD 800 ParametricEQ.txt",
        )
        self.assertEqual(rows[1]["profile_file"], "results/HypetheSonics/GRAS RA0045 in-ear/1MORE Aero (ANC Off)/1MORE Aero (ANC Off) ParametricEQ.txt")
        self.assertEqual(len(rows[0]["id"]), 16)

    def test_rejects_index_path_traversal(self):
        with self.assertRaises(ValueError):
            autoeq.parse_index_markdown("- [Bad](./../../secret) by unknown\n")

    def test_parses_parametric_eq_and_skips_disabled_filter(self):
        profile = autoeq.parse_profile_text(
            "Preamp: -6.1 dB\n"
            "Filter 1: ON LSC Fc 105 Hz Gain 6.4 dB Q 0.70\n"
            "Filter 2: OFF PK Fc 200 Hz Gain 2.0 dB Q 1.0\n"
            "Filter 3: ON PK Fc 1928 Hz Gain 3.5 dB Q 1.28\n"
            "Filter 4: ON HSC Fc 10000 Hz Gain -4.2 dB Q 0.70\n"
        )
        self.assertEqual(profile["preamp_db"], -6.1)
        self.assertEqual([f["type"] for f in profile["filters"]], ["lowshelf", "peaking", "highshelf"])
        self.assertEqual(profile["filters"][1]["frequency"], 1928)

    def test_profile_urls_prefer_the_china_reachable_mirror(self):
        entry = {"profile_file": "results/oratory1990/over-ear/Sennheiser HD 800/Sennheiser HD 800 ParametricEQ.txt"}
        urls = autoeq.profile_urls(entry)
        self.assertTrue(urls[0].startswith("https://cdn.jsdelivr.net/gh/jaakkopasanen/AutoEq@"))
        self.assertTrue(urls[0].endswith("Sennheiser%20HD%20800%20ParametricEQ.txt"))
        self.assertIn("raw.githubusercontent.com", urls[1])

    def test_rejects_invalid_or_unsupported_filter_values(self):
        with self.assertRaises(ValueError):
            autoeq.parse_profile_text("Preamp: 0 dB\nFilter 1: ON NOTCH Fc 1000 Hz Gain 3 dB Q 1\n")
        with self.assertRaises(ValueError):
            autoeq.parse_profile_text("Preamp: nan dB\nFilter 1: ON PK Fc 1000 Hz Gain 3 dB Q 1\n")


class R128Tests(unittest.TestCase):
    def test_extracts_loudnorm_measurements_from_ffmpeg_log(self):
        output = '''[Parsed_loudnorm_0] {\n"input_i":"-21.11",\n"input_tp":"-18.06",\n"input_lra":"0.00"\n}'''
        self.assertEqual(audio_analysis.parse_loudnorm_output(output), {
            "integrated_lufs": -21.11,
            "true_peak_db": -18.06,
        })

    def test_gain_targets_loudness_without_crossing_true_peak_ceiling(self):
        self.assertAlmostEqual(audio_analysis.calculate_gain_db(-21.11, -18.06), 7.11, places=2)
        self.assertAlmostEqual(audio_analysis.calculate_gain_db(-25.0, -10.0), 9.0, places=2)
        self.assertAlmostEqual(audio_analysis.calculate_gain_db(-8.0, -0.2), -6.0, places=2)

    def test_real_ffmpeg_analysis_measures_a_generated_tone(self):
        if not audio_analysis.ffmpeg_available():
            self.skipTest("ffmpeg is unavailable")
        import subprocess

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tone.wav"
            subprocess.run([
                audio_analysis.ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=997:sample_rate=48000:duration=4",
                str(path),
            ], check=True, capture_output=True)
            measured = audio_analysis.measure_file(path)
        self.assertAlmostEqual(measured["integrated_lufs"], -21.1, delta=0.6)
        self.assertAlmostEqual(measured["gain_db"], 7.1, delta=0.6)


class AudioMetricStorageTests(unittest.TestCase):
    def test_metrics_roundtrip_by_source_id(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.db"
            with patch.object(db, "DB_PATH", str(path)):
                db.init()
                db.set_audio_metric("0123456789abcdef", -18.25, -2.1, -1.9, 100.0)
                self.assertEqual(db.get_audio_metric("0123456789abcdef"), {
                    "sid": "0123456789abcdef",
                    "integrated_lufs": -18.25,
                    "true_peak_db": -2.1,
                    "gain_db": -1.9,
                    "analyzed_at": 100.0,
                })
                self.assertIsNone(db.get_audio_metric("fedcba9876543210"))


class AudioRoutingTests(unittest.TestCase):
    def test_cdn_url_switches_to_audiofx_route(self):
        from app import cache, config
        previous = config.CDN_BASE
        config.CDN_BASE = "https://cdn.test"
        try:
            self.assertEqual(cache.cdn_url("0123456789abcdef", "flac"), "https://cdn.test/audio/0123456789abcdef.flac")
            self.assertEqual(cache.cdn_url("0123456789abcdef", "flac", audiofx=True),
                             "https://cdn.test/audio-eq/0123456789abcdef.flac")
        finally:
            config.CDN_BASE = previous

    def test_audiofx_origin_route_is_registered(self):
        from app.main import app
        # FastAPI 新版把 include_router 收成 _IncludedRouter，用 openapi 拿扁平路径
        paths = set(app.openapi()["paths"])
        self.assertIn("/audio-eq/{fname}", paths)
        self.assertIn("/audio/{fname}", paths)

    def test_cdn_origin_sends_cors_headers_for_plain_audio(self):
        # 音效开启时 <audio crossOrigin=anonymous>：CDN 回源响应缺 CORS 头会被判 Format error
        import asyncio
        import tempfile
        from starlette.requests import Request
        from app import cache, config
        from app.main import cdn_origin
        previous = config.CACHE_DIR
        with tempfile.TemporaryDirectory() as tmp:
            config.CACHE_DIR = tmp
            try:
                path = cache.path_for("0123456789abcdef", "flac")
                path.write_bytes(b"fLaC" + b"\0" * 256)
                request = Request({"type": "http", "method": "GET", "path": f"/audio/{path.name}",
                                   "headers": [], "query_string": b""})
                response = asyncio.run(cdn_origin(path.name, request))
                self.assertEqual(response.headers["access-control-allow-origin"], "*")
                self.assertIn("content-range", response.headers["access-control-expose-headers"].lower())
            finally:
                config.CACHE_DIR = previous


class AudioAnalysisQueueTests(unittest.TestCase):
    def setUp(self):
        self.saved = (audio_analysis._pending, audio_analysis._waiting_for_cache,
                      audio_analysis._failed_until, audio_analysis._executor)
        audio_analysis._pending = set()
        audio_analysis._waiting_for_cache = set()
        audio_analysis._failed_until = {}

        class _Executor:
            def __init__(self):
                self.submitted = []

            def submit(self, fn, *args):
                self.submitted.append(args)

        self.executor = _Executor()
        audio_analysis._executor = self.executor

    def tearDown(self):
        (audio_analysis._pending, audio_analysis._waiting_for_cache,
         audio_analysis._failed_until, audio_analysis._executor) = self.saved

    def test_request_without_file_waits_for_cache_then_queues_once(self):
        with patch.object(db, "get_audio_metric", return_value=None):
            self.assertEqual(audio_analysis.request_analysis("0123456789abcdef")[0], "pending")
            self.assertEqual(audio_analysis.request_analysis("0123456789abcdef")[0], "pending")
        self.assertEqual(self.executor.submitted, [])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "0123456789abcdef.flac"
            path.write_bytes(b"fLaC")
            audio_analysis.on_audio_cached("0123456789abcdef", path)
            audio_analysis.on_audio_cached("0123456789abcdef", path)
        self.assertEqual(len(self.executor.submitted), 1)

    def test_request_rejects_bad_sid(self):
        with self.assertRaises(ValueError):
            audio_analysis.request_analysis("../../etc/passwd")


    def test_resolves_packaged_ffmpeg_when_system_binary_is_absent(self):
        import sys
        import types

        fake = types.SimpleNamespace(get_ffmpeg_exe=lambda: "/opt/bundled/ffmpeg")
        with patch.dict(sys.modules, {"imageio_ffmpeg": fake}), \
             patch.object(audio_analysis.shutil, "which", return_value=None), \
             patch.dict(audio_analysis.os.environ, {}, clear=False):
            audio_analysis.os.environ.pop("FFMPEG_BIN", None)
            self.assertEqual(audio_analysis.ffmpeg_path(), "/opt/bundled/ffmpeg")
            self.assertTrue(audio_analysis.ffmpeg_available())


if __name__ == "__main__":
    unittest.main()
