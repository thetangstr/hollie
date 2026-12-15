import unittest

from pipecat.frames.frames import TranscriptionFrame

from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.settings import PipecatSettings
from hollie_pipecat.stt import HollieWhisperMLX, make_stt, stt_confidence, summarize


class SttTests(unittest.TestCase):
    def test_make_stt_uses_setting(self):
        s = PipecatSettings(base=ServiceSettings(), stt_model='mlx-community/whisper-small-mlx', stt_wait_s=45)
        stt = make_stt(s)
        self.assertIsInstance(stt, HollieWhisperMLX)
        self.assertEqual(stt._settings.model, 'mlx-community/whisper-small-mlx')
        self.assertEqual(stt._ttfs_p99_latency, 45)
        self.assertIsNone(stt._settings.language)  # detect English or Mandarin per turn

    def test_stt_confidence_missing_fields_is_none(self):
        self.assertEqual(stt_confidence(TranscriptionFrame('hi', '', '')), (None, None))

    def test_stt_confidence_read(self):
        f = TranscriptionFrame('hi', '', '', result={'no_speech_prob': 0.2, 'avg_logprob': -0.4})
        self.assertEqual(stt_confidence(f), (0.2, -0.4))

    def test_summarize(self):
        chunk = {'language': 'zh', 'segments': [
            {'text': '好的', 'no_speech_prob': 0.1, 'avg_logprob': -0.2},
            {'text': ' 谢谢观看', 'no_speech_prob': 0.1, 'avg_logprob': -0.3, 'compression_ratio': 0.5555555555555556},
            {'text': ' 开灯', 'no_speech_prob': 0.3, 'avg_logprob': -0.6}]}
        text, lang, nsp, alp = summarize(chunk)
        self.assertEqual((text, lang), ('好的 开灯', 'zh'))  # the hallucination marker segment is dropped
        self.assertAlmostEqual(nsp, 0.3)                   # worst segment
        self.assertAlmostEqual(alp, -0.4)                  # mean

    def test_summarize_other_language_is_english(self):
        self.assertEqual(summarize({'language': 'nn', 'segments': [{'text': 'hello'}]})[1], 'en')

    def test_summarize_empty(self):
        self.assertEqual(summarize({'segments': []}), ('', 'en', None, None))


class BenchScoringTests(unittest.TestCase):
    def setUp(self):
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location('stt_bench', Path(__file__).parents[2]/'tools/stt_bench.py')
        self.b = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.b)

    def test_word_error_rate(self):
        self.assertEqual(self.b.error_rate('turn on the office light', 'turn on the office light'), 0.0)
        self.assertAlmostEqual(self.b.error_rate('turn on the office light', 'turn on office lights'), 0.4)

    def test_mandarin_by_character(self):
        self.assertAlmostEqual(self.b.error_rate('打开厨房的灯', '打开厨房灯'), 1 / 6)


class SimplifiedTests(unittest.TestCase):
    """Eval 2026-12-08: Whisper wrote Mandarin in Traditional characters ("現在幾點了", "這週六有什麼活動") and Hollie
    answered in Traditional; the family's calendar and notes are Simplified."""

    def test_mandarin_comes_out_simplified(self):
        from hollie_pipecat.stt import summarize
        chunk = {'language': 'zh', 'segments': [{'text': '現在幾點了？這週六有什麼活動？', 'no_speech_prob': 0.01,
                                                 'avg_logprob': -0.2, 'compression_ratio': 1.0}]}
        self.assertEqual(summarize(chunk)[0], '现在几点了？这周六有什么活动？')

    def test_english_untouched(self):
        from hollie_pipecat.stt import summarize
        chunk = {'language': 'en', 'segments': [{'text': ' Turn on the lights.', 'no_speech_prob': 0.01,
                                                 'avg_logprob': -0.2, 'compression_ratio': 1.0}]}
        self.assertEqual(summarize(chunk)[0], 'Turn on the lights.')
