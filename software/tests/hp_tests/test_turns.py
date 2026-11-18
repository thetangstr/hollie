import unittest

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, TranscriptionFrame,
                                   VADUserStartedSpeakingFrame)

from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.settings import PipecatSettings
from hollie_pipecat.turns import StopWordStartStrategy, is_stop, turn_strategies, vad_params


def said(text):
    return TranscriptionFrame(text=text, user_id='', timestamp='')


class StopWordTests(unittest.TestCase):
    def test_is_stop(self):
        for text in ('Stop.', 'okay stop', '停', '停下', '别说了', '算了', "I can't stop laughing"):
            self.assertTrue(is_stop(text), text)
        for text in ('stopwatch', 'nonstop', 'Whales.', 'I’m sorry, I’m sorry'):
            self.assertFalse(is_stop(text), text)


class StrategyTests(unittest.IsolatedAsyncioTestCase):
    async def run_frames(self, frames):
        s = StopWordStartStrategy()
        started, resets = [], []

        @s.event_handler('on_user_turn_started')
        async def on_started(strategy, params):
            started.append(params)

        @s.event_handler('on_reset_aggregation')
        async def on_reset(strategy):
            resets.append(1)

        for f in frames:
            await s.process_frame(f)
        return started, resets

    async def test_speech_during_bot_does_not_start_turn(self):
        started, resets = await self.run_frames([BotStartedSpeakingFrame(), said("I'm sorry, I'm sorry")])
        self.assertEqual(started, [])
        self.assertEqual(len(resets), 1)  # the words are dropped, not kept for the next turn

    async def test_stop_during_bot_interrupts(self):
        started, _ = await self.run_frames([BotStartedSpeakingFrame(), said('stop')])
        self.assertEqual(len(started), 1)

    async def test_speech_while_bot_silent_starts_turn_at_vad(self):  # before any transcript: no words lost
        started, _ = await self.run_frames([BotStartedSpeakingFrame(), BotStoppedSpeakingFrame(),
                                            VADUserStartedSpeakingFrame()])
        self.assertEqual(len(started), 1)

    async def test_vad_during_bot_speech_does_not_start_turn(self):
        started, _ = await self.run_frames([BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame()])
        self.assertEqual(started, [])

    async def test_transcript_while_bot_silent_adds_no_second_start(self):
        started, resets = await self.run_frames([said('Whales.')])
        self.assertEqual((started, resets), ([], []))


class StrategyValueTests(unittest.TestCase):
    def test_values_from_settings(self):
        s = PipecatSettings(base=ServiceSettings())
        vp = vad_params(s)
        self.assertEqual(vp.stop_secs, 0.25)
        self.assertEqual(vp.min_volume, 0.0)
        self.assertEqual(vp.confidence, 0.5)
        strategies = turn_strategies(s)
        self.assertIsInstance(strategies.start[0], StopWordStartStrategy)
        self.assertEqual(len(strategies.start), 1)  # no VAD start: speech alone never interrupts her
        self.assertEqual(strategies.stop[0]._turn_analyzer.params.stop_secs, 3.0)
