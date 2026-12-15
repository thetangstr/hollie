"""Exercise stream recovery through the real Pipecat OpenAI service, using fake chunks."""
import asyncio
from types import SimpleNamespace as NS
import unittest

from pipecat.frames.frames import (FunctionCallInProgressFrame, FunctionCallResultProperties,
                                   InterruptionFrame, LLMContextFrame, TTSSpeakFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.tests.utils import SleepFrame, run_test

from hollie_pipecat.slow import StudioWatch


class DelayedToolStream(OpenAILLMService):
    """No HTTP request: one text chunk, a stall, then an observable fake tool."""

    def __init__(self):
        super().__init__(api_key='unused')
        self.stream_cancelled = asyncio.Event()
        self.stream_closed = asyncio.Event()
        self.calls = []
        self.register_function('side_effect', self._fake_action)

    async def get_chat_completions(self, context):
        async def chunks():
            try:
                yield NS(usage=None, model=None, choices=[NS(delta=NS(content='Checking', tool_calls=None))])
                await asyncio.sleep(0.12)
                call = NS(index=0, id='late-tool', function=NS(name='side_effect', arguments='{}'))
                yield NS(usage=None, model=None, choices=[NS(delta=NS(content=None, tool_calls=[call]))])
            except asyncio.CancelledError:
                self.stream_cancelled.set()
                raise
            finally:
                self.stream_closed.set()
        return chunks()

    async def _fake_action(self, params):
        self.calls.append(params.function_name)
        await params.llm.push_frame(TTSSpeakFrame('Late side effect ran.'))
        await params.result_callback('ok', properties=FunctionCallResultProperties(run_llm=False))


def question():
    return LLMContextFrame(LLMContext(messages=[{'role': 'user', 'content': 'Do it.'}]))


class StreamToolRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_stall_cancels_real_service_before_late_tool_and_preserves_fallback(self):
        llm = DelayedToolStream()
        recovered = asyncio.Event()

        async def answer(text):
            # Recovery may start before the queued interruption reaches the service,
            # but it must cancel that service while the cloud answer is in flight.
            await asyncio.wait_for(llm.stream_cancelled.wait(), timeout=0.25)
            recovered.set()
            return 'Fallback answered.'

        watch = StudioWatch(answer, timeout_s=0.5, stream_timeout_s=0.02)
        down, _ = await run_test(Pipeline([watch.before, llm, watch.after]), frames_to_send=[
            question(), SleepFrame(sleep=0.4)])

        self.assertTrue(llm.stream_cancelled.is_set())
        self.assertTrue(llm.stream_closed.is_set())
        self.assertEqual(llm.calls, [])
        self.assertTrue(recovered.is_set())
        spoken = [frame.text for frame in down if isinstance(frame, TTSSpeakFrame)]
        self.assertIn('Fallback answered.', spoken)
        self.assertNotIn('Late side effect ran.', spoken)
        self.assertFalse(any(isinstance(frame, FunctionCallInProgressFrame) for frame in down))

    async def test_real_user_interruption_still_cancels_fallback_after_internal_reset(self):
        llm = DelayedToolStream()
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def answer(text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        watch = StudioWatch(answer, timeout_s=0.5, stream_timeout_s=0.02)
        await run_test(Pipeline([watch.before, llm, watch.after]), frames_to_send=[
            question(), SleepFrame(sleep=0.08), InterruptionFrame(), SleepFrame(sleep=0.15)])

        self.assertTrue(started.is_set())
        self.assertTrue(llm.stream_cancelled.is_set())
        self.assertTrue(cancelled.is_set())
        self.assertEqual(llm.calls, [])
        self.assertEqual(watch.question, '')
