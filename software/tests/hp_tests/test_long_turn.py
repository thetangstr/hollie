"""Regression coverage for local batch STT arriving after a long spoken turn."""
import copy
import unittest
from unittest.mock import AsyncMock

from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.frames.frames import (DataFrame, LLMContextFrame, STTMetadataFrame, TranscriptionFrame, UserStoppedSpeakingFrame,
                                   VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.tests.utils import SleepFrame, run_test

from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.settings import PipecatSettings
from hollie_pipecat.turns import user_aggregator_params


class Checkpoint(DataFrame):
    pass


class Observe(FrameProcessor):
    def __init__(self):
        super().__init__()
        self.contexts, self.checkpoints = [], []
        self.stops, self.stops_at_checkpoints = 0, []  # turns ended (UserStoppedSpeakingFrame) by each checkpoint

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            self.contexts.append(copy.deepcopy(frame.context.get_messages()))
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self.stops += 1
        elif isinstance(frame, Checkpoint):
            # EndFrame can flush abandoned text at shutdown; that is too late to answer a person.
            self.checkpoints.append(copy.deepcopy(self.contexts))
            self.stops_at_checkpoints.append(self.stops)
        await self.push_frame(frame, direction)


def transcript(text, final=True):
    return TranscriptionFrame(text, '', '', finalized=final)


class LongTurnTests(unittest.IsolatedAsyncioTestCase):
    async def run_turn(self, frames, wait=10):
        settings = PipecatSettings(base=ServiceSettings(), stt_wait_s=wait)
        params = user_aggregator_params(settings)
        params.user_turn_strategies.stop[0].min_silence_s = 0
        params.user_turn_strategies.stop[0].long_silence_s = 0
        params.audio_idle_timeout = 0  # frames simulate VAD; no microphone or real-time audio playback
        params.user_turn_strategies.stop[0]._turn_analyzer.analyze_end_of_turn = AsyncMock(
            return_value=(EndOfTurnState.COMPLETE, None))
        context = LLMContext(messages=[{'role': 'system', 'content': 'Synthetic speech test'}])
        agg = LLMContextAggregatorPair(context, user_params=params).user()
        observer = Observe()
        metadata = STTMetadataFrame(service_name='HollieWhisperMLX', ttfs_p99_latency=wait)
        await run_test(Pipeline([agg, observer]), frames_to_send=[metadata, *frames])
        self.stops_at_checkpoints = observer.stops_at_checkpoints
        return observer.checkpoints

    async def test_six_second_transcript_is_answered_before_session_ends(self):
        text = 'At the beginning: amber castle. In the middle: emerald bicycle. At the end: silver lantern.'
        snapshots = await self.run_turn([VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=.25),
                                         SleepFrame(sleep=6), transcript(text), SleepFrame(sleep=.15), Checkpoint()])
        self.assertEqual(len(snapshots[0]), 1)
        self.assertEqual(snapshots[0][0][-1], {'role': 'user', 'content': text})

    async def test_resumed_speech_waits_for_latest_segment_instead_of_answering_partial_text(self):
        snapshots = await self.run_turn([
            VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=.25),
            VADUserStartedSpeakingFrame(), transcript('The beginning is amber castle.', final=False),
            VADUserStoppedSpeakingFrame(stop_secs=.25), SleepFrame(sleep=6), Checkpoint(),
            transcript('The ending is silver lantern.'), SleepFrame(sleep=.15), Checkpoint()])
        self.assertEqual(snapshots[0], [])
        self.assertEqual(len(snapshots[1]), 1)
        self.assertEqual(snapshots[1][0][-1]['content'],
                         'The beginning is amber castle. The ending is silver lantern.')

    async def test_fast_final_transcript_does_not_wait_for_long_budget(self):
        snapshots = await self.run_turn([VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=.25),
                                         transcript('Hello there.'), SleepFrame(sleep=.15), Checkpoint()])
        self.assertEqual(len(snapshots[0]), 1)
        self.assertEqual(snapshots[0][0][-1]['content'], 'Hello there.')

    async def test_transcript_timeout_is_bounded_and_next_turn_recovers(self):
        # Shorten this internal budget to exercise exhaustion without a 31-second test.
        snapshots = await self.run_turn([
            VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=.25),
            SleepFrame(sleep=1.3), Checkpoint(),
            VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=.25),
            transcript('Recovered next turn.'), SleepFrame(sleep=.15), Checkpoint()], wait=.1)
        # A turn with no words gets no reply (2026-12-18: Pipecat's "ask them to repeat" fired when someone stopped her
        # with a cough or "okay"); the next turn is answered as usual.
        self.assertEqual(snapshots[0], [])
        self.assertEqual(self.stops_at_checkpoints[0], 1)  # the empty turn did end, within its budget
        self.assertEqual(len(snapshots[1]), 1)
        self.assertEqual(snapshots[1][0][-1], {'role': 'user', 'content': 'Recovered next turn.'})
