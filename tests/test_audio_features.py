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


if __name__ == "__main__":
    unittest.main()
