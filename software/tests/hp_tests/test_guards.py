import json
import unittest

from pipecat.frames.frames import (InterruptionFrame, LLMContextFrame, LLMFullResponseEndFrame,
                                   LLMFullResponseStartFrame, LLMTextFrame, TranscriptionFrame, TTSSpeakFrame,
                                   UserStartedSpeakingFrame, UserStoppedSpeakingFrame)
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
        kept = trim_history(msgs, now=10, last_at=5, keep=3)
        self.assertEqual([m['content'] for m in kept if m['role'] == 'user'], ['q2', 'q3', 'q4'])
        self.assertEqual(kept[0], SYS)

    def test_gap_clears(self):
        msgs = [SYS] + exchange(1)
        self.assertEqual(trim_history(msgs, now=40, last_at=8.9, gap_s=30), [SYS])

    def test_tool_messages_stay_paired(self):
        msgs = [SYS] + exchange(0) + tool_exchange(1) + exchange(2) + exchange(3)
        kept = trim_history(msgs, now=1, last_at=0, keep=3)
        self.assertEqual([m['role'] for m in kept], ['system', 'user', 'assistant', 'tool', 'user', 'assistant',
                                                     'user', 'assistant'])


    def test_defaults_keep_a_sustained_conversation(self):
        msgs = [SYS] + sum((exchange(i) for i in range(14)), [])
        self.assertEqual(trim_history(msgs, now=100, last_at=0), msgs)
        msgs += sum((exchange(i) for i in range(14, 27)), [])
        kept = trim_history(msgs, now=100, last_at=0)
        self.assertEqual([m['content'] for m in kept if m['role'] == 'user'],
                         [f'q{i}' for i in range(3, 27)])

    def test_default_idle_expiry_is_fifteen_minutes(self):
        msgs = [SYS] + exchange(1)
        self.assertEqual(trim_history(msgs, now=900, last_at=0), msgs)
        self.assertEqual(trim_history(msgs, now=901, last_at=0), [SYS])

    def test_budget_retains_whole_tool_exchanges(self):
        tail = tool_exchange(2) + exchange(3)
        budget = sum(len(json.dumps(m, ensure_ascii=False)) for m in [SYS] + tail)
        msgs = [SYS] + exchange(0) + tool_exchange(1) + tail
        self.assertEqual(trim_history(msgs, now=1, last_at=0, max_chars=budget), [SYS] + tail)
        too_small = sum(len(json.dumps(m, ensure_ascii=False)) for m in [SYS] + exchange(3)) + 1
        self.assertEqual(trim_history(msgs, now=1, last_at=0, max_chars=too_small), [SYS] + exchange(3))

    def test_budget_never_discards_system_instructions(self):
        self.assertEqual(trim_history([SYS] + exchange(1), now=1, last_at=0, max_chars=1), [SYS])


class HistoryWindowTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_question_kept_after_gap(self):
        now = [100.0]
        w = HistoryWindow(clock=lambda: now[0], gap_s=30)
        w.last_at = 50.0  # last answer 50 s ago
        context = LLMContext(messages=[SYS] + exchange(1) + [{'role': 'user', 'content': 'new question'}])
        await run_test(w, frames_to_send=[LLMContextFrame(context)])
        self.assertEqual([m['content'] for m in context.get_messages()], ['You are Hollie.', 'new question'])

    async def test_recent_includes_the_answer_just_given(self):
        # the "said to me?" gate asks for the previous exchange before the next question reaches the LLM
        now = [100.0]
        w = HistoryWindow(clock=lambda: now[0], gap_s=30)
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


    async def test_ninety_second_question_keeps_context_from_its_start(self):
        from pipecat.processors.frame_processor import FrameDirection
        now = [5.0]
        w = HistoryWindow(clock=lambda: now[0], gap_s=30)
        w.last_at = 0.0
        context = LLMContext(messages=[SYS] + exchange(1))
        w._context = context
        w.push_frame = self._discard_frame
        await w.process_frame(UserStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        now[0] = 95.0
        self.assertEqual(w.recent(), [('q1', 'a1')])
        await w.process_frame(UserStoppedSpeakingFrame(), FrameDirection.UPSTREAM)
        context.add_message({'role': 'user', 'content': 'My ninety-second follow-up'})
        await w.process_frame(LLMContextFrame(context), FrameDirection.DOWNSTREAM)
        self.assertEqual([m['content'] for m in context.get_messages()],
                         ['You are Hollie.', 'q1', 'a1', 'My ninety-second follow-up'])

    async def test_stale_history_expires_before_new_speech_refreshes_activity(self):
        from pipecat.processors.frame_processor import FrameDirection
        now = [31.0]
        w = HistoryWindow(clock=lambda: now[0], gap_s=30)
        w.last_at = 0.0
        context = LLMContext(messages=[SYS] + exchange(1))
        w._context = context
        w.push_frame = self._discard_frame
        await w.process_frame(UserStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        self.assertEqual(w.recent(), [])
        self.assertEqual(context.get_messages(), [SYS])
        context.add_message({'role': 'user', 'content': 'new question'})
        await w.process_frame(LLMContextFrame(context), FrameDirection.DOWNSTREAM)
        self.assertEqual([m['content'] for m in context.get_messages()], ['You are Hollie.', 'new question'])

    async def test_dispatch_reserves_budget_for_current_question(self):
        w = HistoryWindow(clock=lambda: 1.0, max_chars=100)
        w.last_at = 0.0
        current = {'role': 'user', 'content': 'A deliberately long current question ' * 10}
        context = LLMContext(messages=[SYS] + tool_exchange(1) + [current])
        await run_test(w, frames_to_send=[LLMContextFrame(context)])
        self.assertEqual(context.get_messages(), [SYS, current])

    async def test_recent_uses_the_same_character_budget(self):
        budget = sum(len(json.dumps(m, ensure_ascii=False)) for m in [SYS] + exchange(2))
        w = HistoryWindow(clock=lambda: 1.0, max_chars=budget)
        w.last_at = 0.0
        w._context = LLMContext(messages=[SYS] + exchange(1) + exchange(2))
        self.assertEqual(w.recent(), [('q2', 'a2')])

    @staticmethod
    async def _discard_frame(frame, direction=None):
        pass

    async def test_developer_role_normalized_to_user(self):
        w = HistoryWindow(clock=lambda: 100.0)
        w.last_at = 95.0
        context = LLMContext(messages=[SYS, {'role': 'user', 'content': 'q1'}, {'role': 'assistant', 'content': 'Yes?'},
                                       {'role': 'developer', 'content': 'Ask them to repeat.'}])
        await run_test(w, frames_to_send=[LLMContextFrame(context)])
        self.assertEqual([m['role'] for m in context.get_messages()], ['system', 'user', 'assistant', 'user'])


class ClaimGuardTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, *texts):
        frames = [LLMFullResponseStartFrame()] + [LLMTextFrame(t) for t in texts] + [LLMFullResponseEndFrame()]
        down, _ = await run_test(ClaimGuard(), frames_to_send=frames)
        return ''.join(f.text for f in down if isinstance(f, LLMTextFrame))

    async def test_claim_replaced(self):
        self.assertEqual(await self.reply('Turned on ', 'the office lights.', ' Anything else?'),
                         PHRASES['home_unclear'])

    async def test_unexecuted_vacuum_promises_are_not_spoken(self):
        for parts in (("Got it, I'll send the S7 Max Ultra ", 'to clean the kids bathroom.'),
                      ('I’ll send the Roborock to clean the office.',),
                      ("I'm going to start the vacuum.",),
                      ("I'll clean the office with the robot vacuum.",),
                      ("I'll vacuum the office.",), ("I'll clean the kids bathroom.",),
                      ("I'll start it now.",), ("I'll send it there.",),
                      ('Let me vacuum the office.',), ('Let me clean the kids bathroom.',),
                      ('Sending the vacuum to the kitchen now.',),
                      ('The Roborock is on its way to the kitchen.',), ("I've sent it to the kitchen.",)):
            self.assertEqual(await self.reply(*parts), PHRASES['home_unclear'], parts)

    async def test_explaining_vacuum_capability_is_not_an_action_claim(self):
        msg = 'I can send the Roborock to clean a named area through the house controls.'
        self.assertEqual(await self.reply(msg), msg)

    async def test_normal_reply_passes(self):
        self.assertEqual(await self.reply('Leonardo ', 'da Vinci painted it.', ' He was Italian.'),
                         'Leonardo da Vinci painted it. He was Italian.')

    async def test_arm_training_wording_not_blocked_as_house_claim(self):
        msg = "For arm training, you'll want to start by picking a spot with steady indoor light and setting up the cart and arm positions."
        self.assertEqual(await self.reply(msg), msg)
        stop_msg = 'Stopping the recording with Escape saves your episodes.'
        self.assertEqual(await self.reply(stop_msg), stop_msg)


class FastPathTests(unittest.IsolatedAsyncioTestCase):
    async def test_clear_vacuum_request_is_handled_without_the_model(self):
        async def vacuum(text, follow_up):
            return 'Robot motion is locked.' if 'Roborock' in text else None
        down, _ = await run_test(FastPaths(None, vacuum=vacuum), frames_to_send=[
            TranscriptionFrame('Hey Holly, send the Roborock to clean the kids bathroom.', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], ['Robot motion is locked.'])
        self.assertFalse(any(isinstance(f, TranscriptionFrame) for f in down))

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

    async def test_health_check_fast_path(self):
        class T:
            def handle(self, t):
                return 'Timer'
        seen = []
        fp = FastPaths(T(), status=lambda lang: (seen.append(lang), f'status:{lang}')[1])
        down, _ = await run_test(fp, frames_to_send=[
            TranscriptionFrame('Hey Hollie, health check.', '', ''),
            TranscriptionFrame('状态检查', '', ''),
            TranscriptionFrame('How are you?', '', ''),
        ])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], ['status:en', 'status:zh'])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['How are you?'])
        self.assertEqual(seen, ['en', 'zh'])

    async def test_stop_interrupts_and_says_nothing(self):
        for text in ('Stop.', '别说了', 'Hollie stop', 'Hey Hollie, stop!', 'Hollie stop now'):
            down = await self.run_paths(text)
            self.assertTrue(any(isinstance(f, InterruptionFrame) for f in down), text)
            self.assertFalse(any(isinstance(f, (TTSSpeakFrame, TranscriptionFrame)) for f in down), text)

    async def test_stop_phrase_while_speaking_interrupts(self):
        from pipecat.frames.frames import BotStartedSpeakingFrame, BotStoppedSpeakingFrame
        from pipecat.tests.utils import SleepFrame

        class T:
            def handle(self, t):
                return 'Timer'
        down, _ = await run_test(FastPaths(T()), frames_to_send=[
            BotStartedSpeakingFrame(), SleepFrame(sleep=0.01),
            TranscriptionFrame('Hey Hollie, please stop talking now.', '', ''), SleepFrame(sleep=0.01),
            BotStoppedSpeakingFrame(),
        ])
        self.assertTrue(any(isinstance(f, InterruptionFrame) for f in down))
        self.assertFalse(any(isinstance(f, TranscriptionFrame) for f in down))

    async def test_calendar_goes_to_the_llm(self):
        down = await self.run_paths("What's on the calendar tomorrow?")
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ["What's on the calendar tomorrow?"])


class RecipeTimerTests(unittest.TestCase):
    """Scorecard, 2026-12-15: "How do I boil an egg?" was blocked as a house claim for "set your timer"."""

    def test_a_timer_in_instructions_is_not_a_house_claim(self):
        from hollie_assistant.service import CLAIM
        for text in ('Drop the egg into boiling water and set your timer for about 6 minutes.',
                     'Set the timer for ten minutes and let it simmer.', 'Then set the kitchen timer for 8 minutes.',
                     "Check where you keep it written down, or ask whoever set it up."):
            self.assertIsNone(CLAIM.search(text), text)

    def test_house_claims_still_count(self):
        from hollie_assistant.service import CLAIM
        for text in ('I set the thermostat to 70.', "I've set your lights to 50 percent.", 'Set the Office Main Lights to 40 percent.',
                     'I turned off the kitchen lights.', "I've set the timer for 10 minutes.",
                     'I set a timer for you.'):  # review, 2026-12-15
            self.assertIsNotNone(CLAIM.search(text), text)
