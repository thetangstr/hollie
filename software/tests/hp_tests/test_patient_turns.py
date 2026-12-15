import unittest
from unittest.mock import AsyncMock
from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.frames.frames import STTMetadataFrame,VADUserStartedSpeakingFrame,VADUserStoppedSpeakingFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.tests.utils import SleepFrame,run_test
from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.settings import PipecatSettings
from hollie_pipecat.turns import user_aggregator_params
from test_long_turn import Observe,Checkpoint,transcript

class PatientTurnTests(unittest.IsolatedAsyncioTestCase):
    async def run_patient(self,frames):
        s=PipecatSettings(base=ServiceSettings())
        s.turn_min_silence_s=.01
        s.turn_long_silence_s=.25
        s.turn_long_after_s=.04
        params=user_aggregator_params(s)
        params.audio_idle_timeout=0
        params.user_turn_strategies.stop[0]._turn_analyzer.analyze_end_of_turn=AsyncMock(return_value=(EndOfTurnState.COMPLETE,None))
        observer=Observe()
        agg=LLMContextAggregatorPair(LLMContext(messages=[{'role':'system','content':'Test'}]),user_params=params).user()
        await run_test(Pipeline([agg,observer]),frames_to_send=[STTMetadataFrame('fake',30),*frames])
        return observer.checkpoints

    async def test_long_thinking_pause_does_not_answer_before_resumed_speech(self):
        result=await self.run_patient([
            VADUserStartedSpeakingFrame(),SleepFrame(sleep=.06),VADUserStoppedSpeakingFrame(stop_secs=.01),
            transcript('The first detail is amber castle.'),SleepFrame(sleep=.08),Checkpoint(),
            VADUserStartedSpeakingFrame(),VADUserStoppedSpeakingFrame(stop_secs=.01),
            transcript('And the final detail is silver lantern.'),SleepFrame(sleep=.3),Checkpoint()])
        self.assertEqual(result[0],[])
        self.assertEqual(len(result[1]),1)
        self.assertEqual(result[1][0][-1]['content'],
                         'The first detail is amber castle. And the final detail is silver lantern.')

    async def test_short_question_uses_short_pause(self):
        result=await self.run_patient([VADUserStartedSpeakingFrame(),VADUserStoppedSpeakingFrame(stop_secs=.01),
                                      transcript('Hello.'),SleepFrame(sleep=.08),Checkpoint()])
        self.assertEqual(len(result[0]),1)


class TextDoneTests(unittest.IsolatedAsyncioTestCase):
    """Eval 2026-12-08: Smart Turn judged many Mandarin questions unfinished ("今天几号？", "一年有多少天？"), so Hollie
    waited the 6 s fallback before answering (first reply ~7 s vs ~1.5 s in English). A finished-looking final
    transcript now ends the turn after a short silence; a trailing fragment still waits."""

    async def run_unsure(self, text, wait):
        s = PipecatSettings(base=ServiceSettings())
        s.turn_min_silence_s = .01
        s.turn_text_done_s = .05
        params = user_aggregator_params(s)
        params.audio_idle_timeout = 0
        stop = params.user_turn_strategies.stop[0]
        stop._turn_analyzer.analyze_end_of_turn = AsyncMock(return_value=(EndOfTurnState.INCOMPLETE, None))
        observer = Observe()
        agg = LLMContextAggregatorPair(LLMContext(messages=[{'role': 'system', 'content': 'Test'}]), user_params=params).user()
        await run_test(Pipeline([agg, observer]), frames_to_send=[
            STTMetadataFrame('fake', 30), VADUserStartedSpeakingFrame(), VADUserStoppedSpeakingFrame(stop_secs=.01),
            transcript(text), SleepFrame(sleep=wait), Checkpoint()])
        return observer.checkpoints[0]

    async def test_finished_question_ends_the_turn(self):
        for text in ('今天几号？', '一年有多少天?', '把客厅的灯打开。', 'What day is it today?'):
            self.assertEqual(len(await self.run_unsure(text, .2)), 1, text)

    async def test_trailing_fragment_keeps_waiting(self):
        for text in ('So you should...', '把客厅的灯，', 'I need you to', '然后……', 'So I was thinking.'):
            self.assertEqual(await self.run_unsure(text, .2), [], text)
