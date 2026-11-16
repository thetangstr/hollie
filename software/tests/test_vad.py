import os
from pathlib import Path
import struct
import unittest

from hollie_assistant.listen import UtteranceCollector
from hollie_assistant.vad import SileroVAD, WINDOW, CONTEXT


class FakeSession:
    """Mimics onnxruntime.InferenceSession for Silero v5: returns probabilities from a script."""
    def __init__(self, probs):
        self.probs, self.calls = list(probs), []
    def run(self, outputs, feeds):
        import numpy as np
        self.calls.append(feeds)
        p = self.probs.pop(0) if self.probs else 0.0
        return [np.array([[p]], dtype=np.float32), feeds['state'] + 1]


def pcm(samples, value=0):
    return struct.pack('<%dh' % samples, *([value] * samples))


@unittest.skipUnless(__import__('importlib').util.find_spec('numpy'), 'numpy not installed')
class SileroWindowTests(unittest.TestCase):
    def test_splits_into_windows_and_carries_remainder(self):
        s = FakeSession([0.1] * 10)
        vad = SileroVAD(None, session=s)
        vad.is_speech(pcm(1280))          # 80 ms chunk: 2 full windows, 256 samples carried
        self.assertEqual(len(s.calls), 2)
        vad.is_speech(pcm(1280))          # 256 + 1280 = 1536 → 3 windows, 0 carried
        self.assertEqual(len(s.calls), 5)
        self.assertEqual(s.calls[0]['input'].shape, (1, CONTEXT + WINDOW))
        self.assertEqual(int(s.calls[0]['sr']), 16000)

    def test_state_is_passed_back(self):
        s = FakeSession([0.0] * 3)
        vad = SileroVAD(None, session=s)
        vad.is_speech(pcm(1024))
        self.assertEqual(float(s.calls[1]['state'].max()), 1.0)
        vad.reset()
        vad.is_speech(pcm(512))
        self.assertEqual(float(s.calls[2]['state'].max()), 0.0)

    def test_threshold(self):
        vad = SileroVAD(None, threshold=0.5, session=FakeSession([0.2, 0.6]))
        self.assertTrue(vad.is_speech(pcm(1024)))
        vad = SileroVAD(None, threshold=0.5, session=FakeSession([0.2, 0.4]))
        self.assertFalse(vad.is_speech(pcm(1024)))


class CollectorWithVadTests(unittest.TestCase):
    CHUNK = pcm(1280)  # 80 ms of silence; the injected detector decides

    def test_ends_after_one_second_of_non_speech(self):
        script = iter([True] * 5 + [False] * 100)
        c = UtteranceCollector(is_speech=lambda chunk: next(script))
        n = 0
        while not c.feed(self.CHUNK):
            n += 1
        self.assertTrue(c.voiced)
        self.assertEqual(n + 1, 5 + 13)   # 13 × 80 ms ≥ 1.0 s of quiet

    def test_gives_up_without_speech(self):
        c = UtteranceCollector(is_speech=lambda chunk: False)
        n = 1
        while not c.feed(self.CHUNK):
            n += 1
        self.assertFalse(c.voiced)
        self.assertEqual(n, 50)           # 4.0 s / 80 ms


class SilenceWaitTests(unittest.TestCase):
    def test_vad_silence_is_0_7(self):
        from hollie_assistant.listen import VAD_SILENCE_S, UtteranceCollector
        self.assertEqual(VAD_SILENCE_S, 0.7)
        script = iter([True] * 5 + [False] * 100)
        c = UtteranceCollector(is_speech=lambda chunk: next(script), silence_s=VAD_SILENCE_S)
        n = 0
        while not c.feed(pcm(1280)):
            n += 1
        self.assertEqual(n + 1, 5 + 9)   # 9 × 80 ms ≥ 0.7 s

class ChimeTests(unittest.TestCase):
    def test_chime_at_start_is_not_speech(self):
        # 0.4 s "speech" (the chime), 1 s quiet, then the real question: capture must not end at the chime
        script = iter([True] * 5 + [False] * 13 + [True] * 20 + [False] * 100)
        c = UtteranceCollector(is_speech=lambda chunk: next(script), silence_s=0.7, ignore_s=0.5)
        n = 1
        while not c.feed(pcm(1280)):
            n += 1
        self.assertEqual(n, 5 + 13 + 20 + 9)

class EarlySpeechTests(unittest.TestCase):
    def test_speech_only_inside_the_chime_window_is_still_kept(self):
        # a quick "stop" said over the chime, then silence: capture must count it, not drop it
        script = iter([True] * 6 + [False] * 100)
        c = UtteranceCollector(is_speech=lambda chunk: next(script), silence_s=0.7, ignore_s=0.7)
        while not c.feed(pcm(1280)):
            pass
        self.assertTrue(c.voiced)
        self.assertTrue(c.early_only)

    def test_chime_window_default_covers_tink(self):
        from hollie_assistant.listen import CHIME_IGNORE_S
        self.assertGreaterEqual(CHIME_IGNORE_S, 0.7)

MODEL = Path(os.environ.get('SILERO_MODEL', Path.home()/'hollie-assistant/models/silero_vad.onnx'))
SAMPLE = Path(__file__).parent/'data/question_16k.wav'


@unittest.skipUnless(__import__('importlib').util.find_spec('onnxruntime') and MODEL.exists(), 'onnxruntime or model missing')
class RealModelTests(unittest.TestCase):
    def test_question_is_speech_and_silence_is_not(self):
        import wave
        vad = SileroVAD(MODEL)
        with wave.open(str(SAMPLE)) as w:
            audio = w.readframes(w.getnframes())
        self.assertTrue(any(vad.is_speech(audio[i:i+2560]) for i in range(0, len(audio), 2560)))
        vad.reset()
        self.assertFalse(any(vad.is_speech(pcm(1280)) for _ in range(25)))


if __name__ == '__main__':
    unittest.main()
