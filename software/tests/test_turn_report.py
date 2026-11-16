import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('turn_report', Path(__file__).parents[1]/'tools/turn_report.py')
tr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tr)


class TurnReportTests(unittest.TestCase):
    def test_first_sound_without_bridge(self):
        self.assertAlmostEqual(tr.first_sound_s({'answer_s': 1.0, 'bridge_s': None}, 1.06), 2.06)

    def test_first_sound_with_bridge(self):
        self.assertEqual(tr.first_sound_s({'answer_s': 9.0, 'bridge_s': 1.2}, 1.0), 1.2)

    def test_summarize(self):
        self.assertEqual(tr.summarize([1, 2, 3, 10]), {'n': 4, 'median': 2.5, 'p90': 10, 'under_3s': 3})

    def test_pair_turns_with_voice_lines(self):
        turns = [{'route': 'general', 'answer_s': 1.0, 'bridge_s': None}, {'route': 'general', 'answer_s': 8.0, 'bridge_s': 1.1}]
        log = ['2026-11-16 10:00:00,000 INFO turn route=general brain=fast error=- answer_s=1.00',
               '2026-11-16 10:00:00,900 INFO voice first_audio_s=0.90 sentences=1',
               '2026-11-16 10:01:00,000 INFO turn route=general brain=agy error=- answer_s=8.00',
               '2026-11-16 10:01:00,500 INFO voice first_audio_s=0.40 sentences=1',
               '2026-11-16 10:01:05,000 INFO voice first_audio_s=0.70 sentences=2']
        self.assertEqual(tr.first_audio_per_turn(log), [0.9, 0.4])


if __name__ == '__main__':
    unittest.main()
