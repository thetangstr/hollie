import unittest

from pipecat.frames.frames import (InterruptionFrame, LLMContextFrame, LLMFullResponseEndFrame,
                                   LLMFullResponseStartFrame, LLMTextFrame, TranscriptionFrame, TTSSpeakFrame)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from hollie_assistant.service import PHRASES
from hollie_pipecat.guards import ClaimGuard, FastPaths, HistoryWindow, trim_history

SYS = {'role': 'system', 'content': 'You are Hollie.'}


def exchange(i):
    return [{'role': 'user', 'content': f'q{i}'}, {'role': 'assistant', 'content': f'a{i}'}]


def tool_exchange(i):
    return [{'role': 'user', 'content': f'q{i}'},
            {'role': 'assistant', 'content': '', 'tool_calls': [{'id': f'c{i}', 'type': 'function',
                                                                 'function': {'name': 'control_home', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': f'c{i}', 'content': 'Turned on the lights.'}]


class TrimTests(unittest.TestCase):
    def test_keeps_last_three(self):
        msgs = [SYS] + sum((exchange(i) for i in range(5)), [])
        kept = trim_history(msgs, now=10, last_at=5)
        self.assertEqual([m['content'] for m in kept if m['role'] == 'user'], ['q2', 'q3', 'q4'])
        self.assertEqual(kept[0], SYS)

    def test_gap_clears(self):
        msgs = [SYS] + exchange(1)
        self.assertEqual(trim_history(msgs, now=40, last_at=8.9), [SYS])

    def test_tool_messages_stay_paired(self):
        msgs = [SYS] + exchange(0) + tool_exchange(1) + exchange(2) + exchange(3)
        kept = trim_history(msgs, now=1, last_at=0)
        self.assertEqual([m['role'] for m in kept], ['system', 'user', 'assistant', 'tool', 'user', 'assistant',
                                                     'user', 'assistant'])


class HistoryWindowTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_question_kept_after_gap(self):
        now = [100.0]
        w = HistoryWindow(clock=lambda: now[0])
        w.last_at = 50.0  # last answer 50 s ago
        context = LLMContext(messages=[SYS] + exchange(1) + [{'role': 'user', 'content': 'new question'}])
        await run_test(w, frames_to_send=[LLMContextFrame(context)])
        self.assertEqual([m['content'] for m in context.get_messages()], ['You are Hollie.', 'new question'])

    async def test_recent_includes_the_answer_just_given(self):
        # the "said to me?" gate asks for the previous exchange before the next question reaches the LLM
        now = [100.0]
        w = HistoryWindow(clock=lambda: now[0])
        context = LLMContext(messages=[SYS, {'role': 'user', 'content': 'q1'}])
        await run_test(w, frames_to_send=[LLMContextFrame(context)])
        self.assertEqual(w.recent(), [])
        context.add_message({'role': 'assistant', 'content': 'a1'})
        w.last_at = 101.0
        now[0] = 105.0
        self.assertEqual(w.recent(), [('q1', 'a1')])
        now[0] = 140.0  # past the gap: no memory by the back door
        self.assertEqual(w.recent(), [])

    def test_tool_results_are_not_what_hollie_said(self):
        # review 2026-11-18: the raw calendar lines were paired as her answer and could be sent on to the cloud
        from hollie_pipecat.guards import _pairs
        msgs = [{'role': 'user', 'content': "What's on tomorrow?"},
                {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'c1'}]},
                {'role': 'tool', 'tool_call_id': 'c1', 'content': 'Calendar events ... 9:00 Dentist'},
                {'role': 'assistant', 'content': 'You have the dentist at nine.'}]
        self.assertEqual(_pairs(msgs), [("What's on tomorrow?", 'You have the dentist at nine.')])
        self.assertEqual(_pairs(msgs[:3]), [])


class ClaimGuardTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, *texts):
        frames = [LLMFullResponseStartFrame()] + [LLMTextFrame(t) for t in texts] + [LLMFullResponseEndFrame()]
        down, _ = await run_test(ClaimGuard(), frames_to_send=frames)
        return ''.join(f.text for f in down if isinstance(f, LLMTextFrame))

    async def test_claim_replaced(self):
        self.assertEqual(await self.reply('Turned on ', 'the office lights.', ' Anything else?'),
                         PHRASES['home_unclear'])

    async def test_normal_reply_passes(self):
        self.assertEqual(await self.reply('Leonardo ', 'da Vinci painted it.', ' He was Italian.'),
                         'Leonardo da Vinci painted it. He was Italian.')


class FastPathTests(unittest.IsolatedAsyncioTestCase):
    async def run_paths(self, text):
        class T:
            def handle(self, t):
                return 'Timer set for 5 minutes.'
        down, _ = await run_test(FastPaths(T()), frames_to_send=[TranscriptionFrame(text, '', '')])
        return down

    async def test_timer_answered_locally(self):
        down = await self.run_paths('Set a timer for 5 minutes')
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], ['Timer set for 5 minutes.'])
        self.assertFalse(any(isinstance(f, TranscriptionFrame) for f in down))  # the LLM never sees it

    async def test_status(self):
        down = await self.run_paths('Hollie, are you there?')
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], [PHRASES['status_ok']])

    async def test_stop_interrupts_and_says_nothing(self):
        for text in ('Stop.', '别说了'):
            down = await self.run_paths(text)
            self.assertTrue(any(isinstance(f, InterruptionFrame) for f in down), text)
            self.assertFalse(any(isinstance(f, (TTSSpeakFrame, TranscriptionFrame)) for f in down), text)

    async def test_calendar_goes_to_the_llm(self):
        down = await self.run_paths("What's on the calendar tomorrow?")
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ["What's on the calendar tomorrow?"])
