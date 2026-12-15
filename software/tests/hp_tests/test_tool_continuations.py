"""Tool results take the SDK's upstream route before the next model request."""
import copy
import json
from types import SimpleNamespace as NS
import unittest

from pipecat.frames.frames import LLMContextFrame, TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMAssistantAggregator
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.tests.utils import SleepFrame, run_test

from hollie_pipecat import bot
from hollie_pipecat.guards import HistoryWindow
from hollie_pipecat.slow import StudioWatch


class ToolResultStream(OpenAILLMService):
    """Keep real SDK function/result handling; replace only HTTP streaming."""

    def __init__(self, result):
        super().__init__(api_key='unused')
        self.result = result
        self.requests = []
        self.register_function('calendar_fixture', self.calendar_fixture)

    async def calendar_fixture(self, params):
        await params.result_callback(self.result)

    async def get_chat_completions(self, context):
        self.requests.append(copy.deepcopy(context.get_messages()))
        first = len(self.requests) == 1

        async def chunks():
            if first:
                call = NS(index=0, id='fixture-call', function=NS(name='calendar_fixture', arguments='{}'))
                delta = NS(content=None, tool_calls=[call])
            else:
                delta = NS(content='The calendar result is available.', tool_calls=None)
            yield NS(usage=None, model=None, choices=[NS(delta=delta)])
        return chunks()


class ToolContinuationTests(unittest.IsolatedAsyncioTestCase):
    async def run_tool(self, result, *, request_bytes=2600):
        history = HistoryWindow(clock=lambda: 1, max_bytes=2000, summary_max_chars=160)
        history.last_at = 0
        tools = bot.LiveTools(lambda: [], max_request_bytes=request_bytes)
        watch = StudioWatch(lambda _: None, timeout_s=10)
        llm = ToolResultStream(result)
        context = LLMContext(messages=[
            {'role': 'system', 'content': 'Synthetic conversation.'},
            {'role': 'user', 'content': 'old project anchor ' + '旧' * 200},
            {'role': 'assistant', 'content': 'Remembered.'},
            {'role': 'user', 'content': '查询日历'}])
        boundary = bot.ToolContinuationBoundary(history, tools)
        pipeline = Pipeline([history, tools, watch.before, llm, watch.after, boundary,
                             LLMAssistantAggregator(context)])
        down, _ = await run_test(pipeline, frames_to_send=[LLMContextFrame(context), SleepFrame(sleep=.2)])
        watch.cancel()
        return history, llm, down

    async def test_upstream_tool_result_rolls_history_before_actual_sdk_request(self):
        history, llm, _ = await self.run_tool('会议' * 200)
        self.assertEqual(len(llm.requests), 2)
        continued = llm.requests[1]
        self.assertLessEqual(len(json.dumps(continued, ensure_ascii=False).encode('utf-8')), 2000)
        self.assertIn('old project anchor', history.summary())
        self.assertEqual(continued[-3]['content'], '查询日历')
        self.assertEqual(continued[-2]['tool_calls'][0]['id'], 'fixture-call')
        self.assertEqual(continued[-1]['tool_call_id'], 'fixture-call')

    async def test_oversized_upstream_current_exchange_stops_before_second_request(self):
        _, llm, down = await self.run_tool('会议' * 1000)
        self.assertEqual(len(llm.requests), 1)
        self.assertTrue(any(isinstance(frame, TTSSpeakFrame) for frame in down))

