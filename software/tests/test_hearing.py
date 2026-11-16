import json
from pathlib import Path
import stat
import tempfile
import unittest
import wave

from hollie_assistant.hearing import HearingLog


class Tick:
    def __init__(self): self.t = 1000.0
    def __call__(self):
        self.t += 1
        return self.t


class HearingLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)/'heard'

    def tearDown(self):
        self.tmp.cleanup()

    def test_record_writes_wav_and_line(self):
        log = HearingLog(self.dir, keep=5, clock=Tick())
        pcm = (b'\x10\x00\xf0\xff') * 8000  # 16000 samples = 1.0 s
        path = log.record(pcm, 'what is the capital of france', 'general')
        with wave.open(str(path)) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()), (1, 2, 16000, 16000))
        line = json.loads((self.dir/'heard.jsonl').read_text().splitlines()[-1])
        self.assertEqual(line['text'], 'what is the capital of france')
        self.assertEqual(line['route'], 'general')
        self.assertEqual(line['file'], path.name)
        self.assertEqual(line['seconds'], 1.0)
        self.assertEqual(line['peak_rms'], 16)
        self.assertIn('at', line)

    def test_prunes_oldest_beyond_keep(self):
        log = HearingLog(self.dir, keep=2, clock=Tick())
        paths = [log.record(b'\x00\x00' * 160, f't{i}', 'general') for i in range(4)]
        self.assertEqual(sorted(p.name for p in self.dir.glob('*.wav')), sorted(p.name for p in paths[-2:]))
        self.assertEqual(len((self.dir/'heard.jsonl').read_text().splitlines()), 4)

    def test_files_are_private(self):
        log = HearingLog(self.dir, keep=2, clock=Tick())
        path = log.record(b'\x00\x00' * 160, 'x', 'general')
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.dir/'heard.jsonl').stat().st_mode), 0o600)


    def test_turn_line_fields(self):
        log = HearingLog(self.dir, keep=2, clock=Tick())
        log.turn(text='q', route='general', brain='fast', answer='a', answer_s=0.8)
        line = json.loads((self.dir/'turns.jsonl').read_text().splitlines()[-1])
        self.assertEqual(set(line), {'at', 'text', 'route', 'brain', 'answer', 'answer_s'})
        self.assertEqual(stat.S_IMODE((self.dir/'turns.jsonl').stat().st_mode), 0o600)


if __name__ == '__main__':
    unittest.main()
