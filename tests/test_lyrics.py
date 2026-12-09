import unittest

from app.lyrics import active_line_index, parse_lrc


class ParseLrcTests(unittest.TestCase):
    def test_parses_centiseconds_and_multiple_timestamps(self):
        self.assertEqual(
            parse_lrc("[00:01.20][00:02.3]Night dancer\n[00:04.005]Keep moving"),
            [
                {"time": 1.2, "text": "Night dancer"},
                {"time": 2.3, "text": "Night dancer"},
                {"time": 4.005, "text": "Keep moving"},
            ],
        )

    def test_ignores_metadata_and_merges_translation_at_same_time(self):
        self.assertEqual(
            parse_lrc("[ar:imase]\n[00:03.00]夜の中\n[00:03.00]在夜色之中"),
            [{"time": 3.0, "text": "夜の中 / 在夜色之中"}],
        )

    def test_active_line_stays_before_first_and_advances_at_timestamp(self):
        lines = parse_lrc("[00:02.00]first\n[00:05.00]second")
        self.assertEqual(active_line_index(lines, 1.99), -1)
        self.assertEqual(active_line_index(lines, 2.0), 0)
        self.assertEqual(active_line_index(lines, 6.0), 1)

    def test_empty_or_plain_text_has_no_timed_lines(self):
        self.assertEqual(parse_lrc(""), [])
        self.assertEqual(parse_lrc("plain lyric line\n[ar:artist]"), [])


if __name__ == "__main__":
    unittest.main()
