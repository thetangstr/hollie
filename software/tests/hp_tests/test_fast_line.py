"""The Fast line times her answer from the end of the person's speech, so speech detection and transcription count
(2026-12-15 review: it was timed from the question reaching the model)."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from pipecat.frames.frames import BotStartedSpeakingFrame, LLMContextFrame, VADUserStoppedSpeakingFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection

from hollie_pipecat.turnlog import AnswerLog, TurnLog
from tools.great import fast, scorecard


async def _done():
    return None


class SpeechToSoundTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp())/'turns.jsonl'
        self.now = [0.0]
        self.log = AnswerLog(TurnLog(self.path, words=lambda: False), lambda: False, clock=lambda: self.now[0])
        self.log.push_frame = lambda frame, direction=FrameDirection.DOWNSTREAM: _done()

    async def at(self, t, frame, direction=FrameDirection.DOWNSTREAM):
        self.now[0] = t
        await self.log.process_frame(frame, direction)

    def question(self, text='What is the capital of China?'):
        return LLMContextFrame(LLMContext(messages=[{'role': 'user', 'content': text}]))

    def lines(self):
        return [json.loads(x) for x in self.path.read_text().splitlines()]

    async def test_time_from_the_end_of_speech_to_her_first_sound(self):
        await self.at(9.0, VADUserStoppedSpeakingFrame(stop_secs=0.2))  # speech ended at 8.8
        await self.at(10.0, self.question())
        await self.at(11.5, BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        (line,) = self.lines()
        self.assertEqual((line['llm_to_sound_s'], line['speech_to_sound_s']), (1.5, 2.7))

    async def test_the_last_speech_before_the_question_counts(self):
        await self.at(5.0, VADUserStoppedSpeakingFrame(stop_secs=0.2))  # "Hey Hollie." then a pause
        await self.at(9.0, VADUserStoppedSpeakingFrame(stop_secs=0.2))  # the question itself
        await self.at(10.0, self.question())
        await self.at(11.0, BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        self.assertEqual(self.lines()[0]['speech_to_sound_s'], 2.2)

    async def test_speech_after_the_question_does_not_change_its_time(self):
        await self.at(9.0, VADUserStoppedSpeakingFrame(stop_secs=0.2))
        await self.at(10.0, self.question())
        await self.at(10.5, VADUserStoppedSpeakingFrame(stop_secs=0.2))  # "um" while she thinks
        await self.at(11.5, BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        self.assertEqual(self.lines()[0]['speech_to_sound_s'], 2.7)

    async def test_a_question_with_no_speech_of_its_own_has_no_speech_time(self):
        await self.at(9.0, VADUserStoppedSpeakingFrame(stop_secs=0.2))
        await self.at(10.0, self.question())
        await self.at(11.0, BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        await self.at(20.0, self.question('And Japan?'))  # no new speech heard: a replay or a typed question
        await self.at(21.0, BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        self.assertNotIn('speech_to_sound_s', self.lines()[1])


class FastLineTests(unittest.TestCase):
    NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)

    def fast(self, *turns):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'turns.jsonl'
            path.write_text('\n'.join(json.dumps({'at': (self.NOW - timedelta(hours=i + 1)).isoformat(),
                                                  'reason': 'answered', **t}) for i, t in enumerate(turns)))
            return fast(path, now=self.NOW)

    def test_end_of_speech_is_the_measure_once_twenty_turns_have_it(self):
        new = [{'llm_to_sound_s': 1.0, 'speech_to_sound_s': 2.0 + i / 100} for i in range(20)]
        lat = self.fast({'llm_to_sound_s': 1.0}, *new)
        self.assertEqual((lat['n'], lat['from']), (20, 'speech'))
        self.assertAlmostEqual(lat['median'], 2.095, delta=0.006)  # median of 2.00 ... 2.19

    def test_until_then_the_model_measure_decides_and_the_line_says_so(self):
        lat = self.fast({'llm_to_sound_s': 1.0}, {'llm_to_sound_s': 2.0, 'speech_to_sound_s': 9.0})
        self.assertEqual((lat['n'], lat['median'], lat['from'], lat['speech_n']), (2, 1.5, 'model', 1))

    def test_the_scorecard_says_what_was_timed(self):
        def value(lat):
            card = {row['n']: row for row in scorecard({'latency': lat})}
            return card[11]['value']
        self.assertIn('from the end of speech', value({'n': 9, 'median': 2.0, 'p90': 3.0, 'from': 'speech'}))
        self.assertIn('end of speech timed for 3 so far',
                      value({'n': 9, 'median': 2.0, 'p90': 3.0, 'from': 'model', 'speech_n': 3}))
