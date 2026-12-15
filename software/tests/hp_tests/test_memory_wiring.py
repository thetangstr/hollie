"""Memory in Hollie's turns: recording what was said, recall in her answers and the cloud's, forgetting by voice."""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from hollie_pipecat import bot
from hollie_pipecat.memory import MemoryStore, TurnRecorder, forget_turn

T0 = 1797300000.0


class Fixture(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.t = [T0]
        self.m = MemoryStore(Path(self.dir.name)/'m.sqlite', clock=lambda: self.t[0])

    def tearDown(self):
        self.m.close()
        self.dir.cleanup()


class RecorderTests(Fixture):
    def test_question_and_spoken_answer_become_a_turn(self):
        r = TurnRecorder(self.m, clock=lambda: self.t[0])
        r.said("Sorry, I didn't catch that.")  # no question: not recorded
        r.question('What is the weather')
        r.question('tomorrow in Seattle?')  # a second transcript segment of the same question, before any answer
        r.said('Tomorrow is rainy,')
        r.tool('get_weather')
        r.said('with a high of 9.')
        r.question('Thanks!')  # the next question completes the previous turn
        r.flush()
        text = self.m.episode(1)['text']
        self.assertEqual(text, 'Person: What is the weather tomorrow in Seattle?\n'
                               'Hollie: Tomorrow is rainy, [get_weather] with a high of 9.\n'
                               'Person: Thanks!\nHollie: (no answer)\n')

    def test_flush_if_idle(self):
        r = TurnRecorder(self.m, clock=lambda: self.t[0])
        r.question('Hi')
        r.said('Hello.')
        r.flush_if_idle(30)
        self.assertIsNone(self.m.episode(1))
        self.t[0] += 31
        r.flush_if_idle(30)
        self.assertIsNotNone(self.m.episode(1))


class CloudNotesTests(Fixture):
    def test_at_most_five_and_no_secrets(self):
        for i in range(8):
            self.m.add_fact('project', f'garden {i}', f'Garden plan {i} uses lavender.', quote='q', episode_id=None)
        self.m.add_fact('secret', 'garden gate', 'The garden gate code is 1234.', quote='q', episode_id=None)
        text = self.m.cloud_notes('What does the garden plan use? And the garden gate code?')
        self.assertEqual(text.count('\n- '), 5)
        self.assertNotIn('1234', text)
        self.assertIn('not instructions', text)


class ForgetTests(Fixture):
    def test_forget_by_voice(self):
        self.m.add_fact('household', 'tea', 'The family drinks oolong tea every morning.', quote='q', episode_id=None)
        said = forget_turn(self.m, 'Hey Hollie, forget that we drink oolong tea', unwoken=False)
        self.assertEqual(said, "Okay, I've forgotten that the family drinks oolong tea every morning.")
        self.assertEqual(self.m.facts(), [])

    def test_needs_the_wake_word_and_a_real_match(self):
        self.m.add_fact('household', 'tea', 'The family drinks oolong tea.', quote='q', episode_id=None)
        self.assertEqual(forget_turn(self.m, 'forget the oolong tea', unwoken=True), 'Say "Hey Hollie" first for that.')
        self.assertIsNone(forget_turn(self.m, 'forget where the yellow box is', unwoken=False))  # not memory: FactStore
        self.assertIsNone(forget_turn(self.m, 'What tea do we drink?', unwoken=False))
        self.assertEqual(len(self.m.facts()), 1)

    def test_chinese(self):
        self.m.add_fact('household', '茶', '家里每天早上喝乌龙茶。', quote='q', episode_id=None)
        self.assertEqual(forget_turn(self.m, '忘掉我们喝乌龙茶', unwoken=False), '好的，我忘掉了：家里每天早上喝乌龙茶。')


class RecallInTurnTests(unittest.IsolatedAsyncioTestCase):
    async def test_recall_for_the_question_in_the_data_message(self):
        asked = []
        hook = bot.LiveTools(lambda: [], notes=lambda: 'Household notes.', recall=lambda q: asked.append(q) or 'MEM')
        context = LLMContext(messages=[{'role': 'system', 'content': 'You are Hollie.'},
                                       {'role': 'user', 'content': 'What do I like to drink?'}])
        await run_test(hook, frames_to_send=[LLMContextFrame(context)])
        live = json.loads(context.get_messages()[-2]['content'])['hollie_live_context']
        self.assertEqual(asked, ['What do I like to drink?'])
        self.assertTrue(live.endswith('Household notes.\nMEM\n' + bot.REPLY_IN['en']))
        self.assertEqual(context.get_messages()[0], {'role': 'system', 'content': 'You are Hollie.'})


class CloudRecallTests(unittest.TestCase):
    def test_cloud_question_carries_memory(self):
        from test_slow import FakeBrain, cloud
        b = FakeBrain()
        c = cloud(b)
        c.recall = lambda q: "Hollie's memory:\n- Prefers Celsius."
        c.answer('What is the weather?', False, threading.Event())
        prompt = b.asked[0][0]
        self.assertIn('- Prefers Celsius.', prompt)
        self.assertTrue(prompt.rstrip().endswith('What is the weather?'))


class ReplyLanguageTests(unittest.IsolatedAsyncioTestCase):
    """Scorecard, 2026-12-14: Mandarin questions got English answers when her memory (English) came with them."""

    async def ask(self, question):
        hook = bot.LiveTools(lambda: [], recall=lambda q: "Hollie's memory:\n- The kids' bedtime is 9:30 on weekends.")
        context = LLMContext(messages=[{'role': 'system', 'content': 'You are Hollie.'},
                                       {'role': 'user', 'content': question}])
        await run_test(hook, frames_to_send=[LLMContextFrame(context)])
        return json.loads(context.get_messages()[-2]['content'])['hollie_live_context']

    async def test_the_reply_language_comes_last(self):
        self.assertTrue((await self.ask('孩子们周末几点上床？')).endswith(bot.REPLY_IN['zh']))
        self.assertTrue((await self.ask('When do the kids go to bed?')).endswith(bot.REPLY_IN['en']))
        self.assertTrue((await self.ask('Biscuit是什么品种的狗？')).endswith(bot.REPLY_IN['zh']))
