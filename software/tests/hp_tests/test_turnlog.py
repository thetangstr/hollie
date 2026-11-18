import json
from pathlib import Path
import tempfile
import unittest

from pipecat.frames.frames import (BotStartedSpeakingFrame, FunctionCallsStartedFrame, InputAudioRawFrame,
                                   LLMContextFrame, TranscriptionFrame, TTSSpeakFrame)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import FunctionCallFromLLM
from pipecat.tests.utils import run_test

from hollie_assistant.hearing import HearingLog
from hollie_pipecat.turnlog import AnswerLog, RecordOnly, TurnLog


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


class SessionRecorderTests(unittest.IsolatedAsyncioTestCase):
    async def test_mic_and_events_recorded_in_test_sessions(self):
        from pipecat.frames.frames import UserStartedSpeakingFrame
        from hollie_pipecat.turnlog import SessionRecorder
        d = Path(tempfile.mkdtemp())
        rec = SessionRecorder(d, enabled=lambda: True, clock=iter(range(100)).__next__)
        frames = [InputAudioRawFrame(audio=b'\x10\x00' * 320, sample_rate=16000, num_channels=1) for _ in range(5)]
        await run_test(rec, frames_to_send=frames + [UserStartedSpeakingFrame()])
        rec.close()
        mic = list(d.glob('session-*/mic.wav'))
        self.assertEqual(len(mic), 1)
        import wave
        with wave.open(str(mic[0])) as w:
            self.assertEqual(w.getnframes(), 5 * 320)
        events = (mic[0].parent/'events.jsonl').read_text()
        self.assertIn('UserStartedSpeakingFrame', events)
        self.assertIn('"mic_s"', events)

    async def test_recording_stops_when_the_test_session_ends(self):  # review: speaker audio kept being written
        import wave
        from hollie_pipecat.turnlog import SessionRecorder
        d, on = Path(tempfile.mkdtemp()), [True]
        rec = SessionRecorder(d, enabled=lambda: on[0], clock=iter(range(100)).__next__)
        chunk = InputAudioRawFrame(audio=b'\x10\x00' * 320, sample_rate=16000, num_channels=1)
        rec.push_frame = _swallow
        await rec.process_frame(chunk, FrameDirection.DOWNSTREAM)
        rec.write_speaker(b'\x10\x00' * 320)
        on[0] = False
        rec.write_speaker(b'\x10\x00' * 320)   # Hollie speaking after the session ended
        rec.event('wake')
        await rec.process_frame(chunk, FrameDirection.DOWNSTREAM)
        self.assertIsNone(rec.speaker)
        (speaker,) = d.glob('session-*/speaker.wav')
        with wave.open(str(speaker)) as w:
            self.assertEqual(w.getnframes(), 320)
        self.assertNotIn('wake', (speaker.parent/'events.jsonl').read_text())

    async def test_nothing_written_normally(self):
        from hollie_pipecat.turnlog import SessionRecorder
        d = Path(tempfile.mkdtemp())
        rec = SessionRecorder(d, enabled=lambda: False)
        await run_test(rec, frames_to_send=[InputAudioRawFrame(audio=b'\x10\x00' * 320, sample_rate=16000, num_channels=1)])
        rec.close()
        self.assertEqual(list(d.iterdir()), [])


class AnswerLogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp())/'turns.jsonl'
        self.now = [10.0]
        self.follow_up = [False]
        self.log = AnswerLog(TurnLog(self.path, words=lambda: True), lambda: self.follow_up[0], clock=lambda: self.now[0])

    async def send(self, frame, direction=FrameDirection.DOWNSTREAM):
        await self.log.process_frame(frame, direction)

    def context(self, text):
        return LLMContextFrame(LLMContext(messages=[{'role': 'system', 'content': 's'}, {'role': 'user', 'content': text}]))

    async def test_answered_turn_logged_once_at_first_sound(self):
        self.log.push_frame = lambda frame, direction=FrameDirection.DOWNSTREAM: _done()
        await self.send(self.context('What is the capital of China?'))
        self.now[0] = 11.5
        await self.send(BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        await self.send(BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)  # a second sentence: same turn
        (line,) = lines(self.path)
        self.assertEqual((line['route'], line['tool'], line['reason'], line['follow_up'], line['llm_to_sound_s']),
                         ('woken', None, 'answered', False, 1.5))
        self.assertEqual(line['text'], 'What is the capital of China?')

    async def test_tool_turn_names_the_tool(self):
        self.log.push_frame = lambda frame, direction=FrameDirection.DOWNSTREAM: _done()
        self.follow_up[0] = True
        await self.send(self.context('and the kitchen light'))
        call = FunctionCallFromLLM(function_name='control_home', tool_call_id='c1', arguments={}, context=None)
        await self.send(FunctionCallsStartedFrame(function_calls=[call]), FrameDirection.UPSTREAM)
        await self.send(BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        (line,) = lines(self.path)
        self.assertEqual((line['route'], line['tool'], line['reason']), ('follow_up', 'control_home', 'tool:control_home'))

    async def test_speech_without_a_question_is_not_a_turn(self):
        self.log.push_frame = lambda frame, direction=FrameDirection.DOWNSTREAM: _done()
        await self.send(BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)  # a timer going off, "Yes?"
        self.assertFalse(self.path.exists())


async def _swallow(frame, direction=FrameDirection.DOWNSTREAM):
    return None


async def _done():
    return None
