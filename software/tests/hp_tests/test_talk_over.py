"""Talking over Hollie stops her (owner, 2026-12-18: "I try to interrupt it and it won't let me"). A voice that keeps
going over her for about half a second stops her at once, and the rest of what the person says is heard and becomes
the next turn; a cough doesn't stop her. Her own echo never set off the detector in the December recordings (0 of 44
stretches, measured with the echo canceller on), so the detector, not the transcript, decides."""
import unittest
from unittest.mock import AsyncMock
from pathlib import Path
import wave

from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, InputAudioRawFrame,
                                   InterruptionFrame, STTMetadataFrame, UserStartedSpeakingFrame,
                                   UserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.tests.utils import SleepFrame, run_test

from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.settings import PipecatSettings
from hollie_pipecat.turns import user_aggregator_params
from test_wake_gate import Script, at, heard, loud, send, setup

SAMPLE = Path(__file__).parent.parent/'data/question_16k.wav'
CHUNK = 320  # 20 ms at 16 kHz


def frames(pcm):
    """20 ms chunks at the microphone's pace: Pipecat queues the detector's speech-started signal, so audio sent
    faster than real time would all pass before the signal does."""
    return [x for i in range(0, len(pcm) - CHUNK*2 + 1, CHUNK*2)
            for x in (InputAudioRawFrame(audio=pcm[i:i+CHUNK*2], sample_rate=16000, num_channels=1),
                      SleepFrame(sleep=.02))]


def silence(s):
    return bytes(int(16000*s)*2)


class Watch(FrameProcessor):
    """Where in the microphone stream (seconds of audio seen) each interruption and turn start happened."""

    def __init__(self):
        super().__init__()
        self.audio_s, self.interrupted, self.turns = 0.0, [], []

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            self.audio_s += len(frame.audio) / 32000
        elif isinstance(frame, InterruptionFrame):
            self.interrupted.append(round(self.audio_s, 2))
        elif isinstance(frame, UserStartedSpeakingFrame):
            self.turns.append(round(self.audio_s, 2))
        await self.push_frame(frame, direction)


class TalkOverTests(unittest.IsolatedAsyncioTestCase):
    async def run_over_her(self, pcm):
        """Hollie is speaking; `pcm` is what the microphone hears (after the echo canceller)."""
        s = PipecatSettings(base=ServiceSettings())
        params = user_aggregator_params(s)  # her own detector (boosted Silero) and turn rules
        params.audio_idle_timeout = 0
        params.user_turn_strategies.stop[0]._turn_analyzer.analyze_end_of_turn = AsyncMock(
            return_value=(EndOfTurnState.INCOMPLETE, None))
        agg = LLMContextAggregatorPair(LLMContext(messages=[{'role': 'system', 'content': 'Test'}]),
                                       user_params=params).user()
        watch = Watch()
        await run_test(Pipeline([agg, watch]), frames_to_send=[
            STTMetadataFrame('fake', 1), BotStartedSpeakingFrame(), *frames(pcm), SleepFrame(sleep=.2)])
        return watch

    def speech(self):
        with wave.open(str(SAMPLE)) as w:
            return w.readframes(w.getnframes())

    async def test_talking_over_her_stops_her_within_a_second(self):
        watch = await self.run_over_her(silence(1) + self.speech() + silence(1))
        self.assertTrue(watch.interrupted, 'talking over her never stopped her')
        self.assertTrue(watch.turns, 'talking over her never started a turn')
        onset = 1.0  # the sample's speech starts right away
        self.assertLess(watch.interrupted[0] - onset, 1.0)
        self.assertGreaterEqual(watch.interrupted[0] - onset, 0.4)  # not on the first syllable: see the cough test

    async def test_a_cough_over_her_does_not_stop_her(self):
        speech = self.speech()
        loudest = max(range(0, len(speech) - 9600, 640),
                      key=lambda i: sum(abs(int.from_bytes(speech[j:j+2], 'little', signed=True))
                                        for j in range(i, i + 9600, 64)))
        watch = await self.run_over_her(silence(1) + speech[loudest:loudest + 9600] + silence(1.5))  # 0.3 s burst
        self.assertEqual(watch.interrupted, [])
        self.assertEqual(watch.turns, [])

    async def test_silence_over_her_does_not_stop_her(self):
        watch = await self.run_over_her(silence(3))
        self.assertEqual((watch.interrupted, watch.turns), ([], []))


class GateHearsThemOutTests(unittest.IsolatedAsyncioTestCase):
    async def test_wake_only_keeps_listening_to_the_person_who_stopped_her(self):
        """With follow-up listening off, her stopping used to drop the microphone mid-sentence: only the first half
        second reached speech-to-text."""
        s = Script()
        gate, p = setup(s, 'speaking', follow_up_s=0)
        down, _ = await send(p, [*loud(1, 1.0), at(UserStartedSpeakingFrame(), 1.1), at(BotStoppedSpeakingFrame(), 1.2),
                                 *loud(1, 1.5), *loud(1, 2.5), at(UserStoppedSpeakingFrame(), 3.0), *loud(1, 4.0)])
        self.assertEqual(heard(down), [1.0, 1.5, 2.5])  # the whole sentence, then asleep again
        self.assertTrue(gate.follow_up)  # talking over her is never wake-word authority
        self.assertEqual(gate.state, 'idle')

    async def test_wake_only_still_sleeps_when_nobody_talked_over_her(self):
        s = Script()
        gate, p = setup(s, 'speaking', follow_up_s=0)
        down, _ = await send(p, [at(BotStoppedSpeakingFrame(), 1.0), *loud(1, 1.5)])
        self.assertEqual(heard(down), [])
        self.assertEqual(gate.state, 'idle')


if __name__ == '__main__':
    unittest.main()
