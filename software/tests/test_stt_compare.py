import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('stt_compare', Path(__file__).parents[1]/'tools/stt_compare.py')
stt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stt)


class WerTests(unittest.TestCase):
    def test_normalize_drops_case_punctuation_and_numbers(self):
        self.assertEqual(stt.normalize("Set a timer for 10 minutes."), 'set a timer for ten minutes')
        self.assertEqual(stt.normalize("What's 7 times 8?"), 'whats seven times eight')

    def test_wer_counts_edits_over_reference_words(self):
        self.assertEqual(stt.wer("What's the capital of Australia?", "what's the capital of australia"), 0.0)
        self.assertAlmostEqual(stt.wer("What's the capital of Australia?", "Once the capital of Australia."), 0.2)
        self.assertAlmostEqual(stt.wer("How far away is the moon?", "I'll find a way to the moon."), 5/6)

    def test_summary_reports_median_and_p90(self):
        s = stt.summarize([0.1, 0.2, 0.3, 0.4, 1.0], [0.0, 0.5])
        self.assertEqual((s['wer'], s['median_s'], s['p90_s']), (0.25, 0.3, 1.0))


if __name__ == '__main__':
    unittest.main()
