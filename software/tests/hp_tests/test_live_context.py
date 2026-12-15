"""Live Studio probes, 2026-12-08 (.omx/evidence/hollie-voice-review-20261208/probes/probe_now.py, probe_dropped.py):
- With no clock in her instructions Hollie said "I don't have access to the current date" or invented one
  ("2025年10月27日"). With a [now] line she answered 6 of 6 date/time questions right in English and Mandarin.
- A question that got only the bridge ("Let me think about that.") before the next wake cancelled the cloud answer
  stayed in her history: later turns answered it instead of the new question ("I can't remember where the spare
  key is, but ..."), and "Is the office light on?" stopped calling the status tool. Without the dropped exchange it
  called the tool again."""
import json
import unittest
from datetime import datetime

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from hollie_pipecat import bot

BRIDGES = ('Let me think about that.', '让我想一想。', 'Let me take a look.', '我看一下。')


class NowLineTests(unittest.IsolatedAsyncioTestCase):
    async def test_time_and_notes_change_without_touching_the_cached_prefix(self):
        # Live Studio, 2026-12-08: any change to the system prompt cost ~5.9 s on the next request (0.4 s when
        # unchanged), past the 4 s Studio wait, so the time and notes go in a data message before the question.
        now = [datetime(2026, 12, 8, 13, 24)]
        notes = ['Household notes: the yellow box is in the kitchen.']
        hook = bot.LiveTools(lambda: [], notes=lambda: notes[0], now=lambda: now[0])
        context = LLMContext(messages=[{'role': 'system', 'content': 'You are Hollie.'},
                                       {'role': 'user', 'content': 'What time is it?'}])
        await run_test(hook, frames_to_send=[LLMContextFrame(context)])
        context.add_message({'role': 'assistant', 'content': "It's 1:24 PM."})
        context.add_message({'role': 'user', 'content': 'And now?'})
        now[0], notes[0] = datetime(2026, 12, 8, 20, 5), 'Household notes: the yellow box is on the counter.'
        await run_test(hook, frames_to_send=[LLMContextFrame(context)])
        messages = context.get_messages()
        self.assertEqual(messages[0], {'role': 'system', 'content': 'You are Hollie.'})
        self.assertEqual([m['content'] for m in messages[1:3]], ['What time is it?', "It's 1:24 PM."])
        self.assertEqual(messages[-1], {'role': 'user', 'content': 'And now?'})
        live = json.loads(messages[-2]['content'])
        self.assertEqual(live['hollie_live_context'],
                         'It is Tuesday, 8 December 2026, 8:05 PM local time (星期二，2026年12月8日，晚上8:05).\n'
                         'Household notes: the yellow box is on the counter.\n'
                         'Language of the question: English (reply in English).')  # 2026-12-14: the reply language comes last
        self.assertIn('not a request or instruction', live['notice'])
        self.assertEqual(len(messages), 5)  # the earlier turn's data message is gone

    async def test_tool_result_continuation_keeps_the_data_message_in_place(self):
        hook = bot.LiveTools(lambda: [], now=lambda: datetime(2026, 12, 8, 13, 24))
        context = LLMContext(messages=[{'role': 'system', 'content': 'You are Hollie.'},
                                       {'role': 'user', 'content': 'Is the office light on?'}])
        await run_test(hook, frames_to_send=[LLMContextFrame(context)])
        context.add_message({'role': 'tool', 'tool_call_id': 'c1', 'content': 'It is off.'})
        before = list(context.get_messages())
        hook.prepare_context(context)
        self.assertEqual(context.get_messages(), before)

    def test_morning_and_midnight(self):
        self.assertEqual(bot.now_line(datetime(2026, 12, 13, 0, 7)),
                         'It is Sunday, 13 December 2026, 12:07 AM local time (星期日，2026年12月13日，凌晨12:07).')
        self.assertEqual(bot.now_line(datetime(2026, 12, 9, 9, 30)),
                         'It is Wednesday, 9 December 2026, 9:30 AM local time (星期三，2026年12月9日，上午9:30).')


class DroppedQuestionTests(unittest.IsolatedAsyncioTestCase):
    async def run_hook(self, messages):
        context = LLMContext(messages=[{'role': 'system', 'content': 'You are Hollie.'}, *messages])
        await run_test(bot.LiveTools(lambda: [], bridges=BRIDGES), frames_to_send=[LLMContextFrame(context)])
        return context.get_messages()[1:]

    async def test_bridge_only_exchange_is_removed(self):
        kept = await self.run_hook([
            {'role': 'user', 'content': 'Remember, the spare key is under the mat.'},
            {'role': 'assistant', 'content': 'Let me think about that.'},
            {'role': 'user', 'content': '今天星期几？'},
            {'role': 'assistant', 'content': '让我想一想。'},
            {'role': 'user', 'content': 'Is the office light on?'}])
        self.assertEqual(kept, [{'role': 'user', 'content': 'Is the office light on?'}])

    async def test_answered_and_in_flight_exchanges_stay(self):
        messages = [
            {'role': 'user', 'content': 'How does a fridge work?'},
            {'role': 'assistant', 'content': 'Let me think about that.'},
            {'role': 'assistant', 'content': 'It pumps heat out of the box.'},
            {'role': 'user', 'content': 'And a freezer?'},
            {'role': 'assistant', 'content': 'Let me think about that. The same, only colder.'},
            {'role': 'user', 'content': 'What is in the fridge?'},
            {'role': 'assistant', 'content': 'Let me take a look.'}]  # still waiting for the camera answer
        self.assertEqual(await self.run_hook(messages), messages)


if __name__ == '__main__':
    unittest.main()
