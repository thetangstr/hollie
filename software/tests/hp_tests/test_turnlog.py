import json
from pathlib import Path
import tempfile
import unittest

from pipecat.frames.frames import InputAudioRawFrame, TranscriptionFrame, TTSSpeakFrame
from pipecat.tests.utils import run_test

from hollie_assistant.hearing import HearingLog
from hollie_pipecat.turnlog import RecordOnly, TurnLog


def lines(path):
    return [json.loads(l) for l in Path(path).read_text().splitlines()]


class TurnLogTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp())/'heard'/'turns.jsonl'

    def test_normal_mode_has_no_words(self):
        TurnLog(self.path, words=lambda: False).turn('general', None, 'answered', False, {'stt_s': 0.8},
                                                    text='turn on the office light', answer='Done.')
        line = lines(self.path)[0]
        self.assertNotIn('text', line)
        self.assertNotIn('answer', line)
        self.assertEqual((line['route'], line['reason'], line['stt_s']), ('general', 'answered', 0.8))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_debug_mode_has_words(self):
        TurnLog(self.path, words=lambda: True).turn('home', 'control_home', 'tool:control_home', True, {},
                                                   text='office light on', answer='Turned on the Office Main Lights.')
        line = lines(self.path)[0]
        self.assertEqual((line['text'], line['tool'], line['follow_up']), ('office light on', 'control_home', True))

    def test_gate_silent_logged_in_both_modes(self):
        TurnLog(self.path, words=lambda: False).turn('follow_up', None, 'gate_silent', True, {}, text='Bye-bye.')
        TurnLog(self.path, words=lambda: True).turn('follow_up', None, 'gate_silent', True, {}, text='Bye-bye.')
        got = lines(self.path)
        self.assertEqual([l['reason'] for l in got], ['gate_silent', 'gate_silent'])
        self.assertNotIn('text', got[0])
        self.assertEqual(got[1]['text'], 'Bye-bye.')

    def test_bad_reason_refused(self):
        with self.assertRaises(ValueError):
            TurnLog(self.path, words=lambda: False).turn('general', None, 'because', False, {})


class RecordOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_record_only_keeps_audio_and_never_answers(self):
        d = Path(tempfile.mkdtemp())
        flag = d/'record-only'
        flag.touch()
        hearing = HearingLog(d/'heard', keep=50)
        p = RecordOnly(flag, hearing, active=lambda: True)
        audio = [InputAudioRawFrame(audio=b'\x10\x00' * 320, sample_rate=16000, num_channels=1) for _ in range(25)]
        down, _ = await run_test(p, frames_to_send=audio + [TranscriptionFrame('Hey Hollie, turn it on', '', '')])
        self.assertFalse(any(isinstance(f, (TranscriptionFrame, TTSSpeakFrame)) for f in down))
        self.assertEqual(len(list((d/'heard').glob('*.wav'))), 1)
        self.assertEqual(lines(d/'heard'/'heard.jsonl')[0]['text'], 'Hey Hollie, turn it on')

    async def test_capture_without_words_is_kept_when_listening_ends(self):
        d = Path(tempfile.mkdtemp())
        (d/'record-only').touch()
        calls = []

        def active():  # listening for the first 25 chunks, then the window closes
            calls.append(1)
            return len(calls) <= 25
        p = RecordOnly(d/'record-only', HearingLog(d/'heard', keep=50), active=active)
        frames = [InputAudioRawFrame(audio=b'\x10\x00' * 320, sample_rate=16000, num_channels=1) for _ in range(26)]
        await run_test(p, frames_to_send=frames)
        self.assertEqual(len(list((d/'heard').glob('*.wav'))), 1)
        self.assertEqual(lines(d/'heard'/'heard.jsonl')[0]['text'], '')

    async def test_without_flag_passes_everything(self):
        d = Path(tempfile.mkdtemp())
        p = RecordOnly(d/'record-only', HearingLog(d/'heard', keep=50), active=lambda: True)
        down, _ = await run_test(p, frames_to_send=[TranscriptionFrame('hello', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['hello'])
