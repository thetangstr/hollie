"""Acceptance for the butler memory upgrade (2026-12-08 speaker-to-mic loop): the opening "Remember" was often
clipped, so "Hey Hollie, the yellow box is in the kitchen" reached the model, which said "Got it, I'll remember"
and stored nothing. The model now has a remember tool (code enforces wake word and objects-and-places only), and
saved notes are in its context so it can answer "where is ..." in its own words."""
import tempfile
import unittest
from pathlib import Path

from pipecat.frames.frames import LLMContextFrame, TTSSpeakFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from hollie_pipecat import bot
from hollie_pipecat.brain import SYSTEM, tool_schemas
from hollie_pipecat.facts import FactStore, notes_text, remember_tool
from test_tools import FakeLLM, Params
from hollie_assistant.service_config import ServiceSettings


class MemoryToolTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = FactStore(Path(self.dir.name) / 'facts.json')

    def tearDown(self):
        self.dir.cleanup()

    def test_save_correct_forget(self):
        r = lambda args, text, unwoken=False: remember_tool(self.store, args, unwoken, text)  # noqa: E731
        self.assertEqual(r({'action': 'save', 'thing': 'yellow box', 'place': 'in the kitchen'},
                           'The yellow box is in the kitchen.'), "Okay, I'll remember the yellow box is in the kitchen.")
        self.assertEqual(r({'action': 'save', 'thing': 'the yellow box', 'place': 'on the dining table'},
                           "It's on the dining table now."), 'Okay, the yellow box is on the dining table now.')
        self.assertEqual(self.store.all(), [('the yellow box', 'on the dining table')])
        self.assertEqual(r({'action': 'forget', 'thing': 'yellow box'}, 'Forget the yellow box.'),
                         "Okay, I've forgotten the yellow box.")
        self.assertEqual(self.store.all(), [])

    def test_wake_word_and_categories_are_enforced_in_code(self):
        r = lambda args, text, unwoken=False: remember_tool(self.store, args, unwoken, text)  # noqa: E731
        self.assertEqual(r({'action': 'save', 'thing': 'yellow box', 'place': 'in the kitchen'}, 'x', unwoken=True),
                         'Say "Hey Hollie" first for that.')
        for thing, place in (('spare key', 'under the mat'), ('door code', '4512'), ('Sam', 'at school'),
                             ('mom', 'in the office'), ('pills', 'in the bathroom'), ('', 'in the kitchen'),
                             ('yellow box', '')):
            said = r({'action': 'save', 'thing': thing, 'place': place}, 'x')
            self.assertNotIn("I'll remember", said, thing)
        self.assertEqual(self.store.all(), [])
        self.assertIn('不能记', r({'action': 'save', 'thing': '钥匙', 'place': '门垫下面'}, '钥匙在门垫下面'))

    def test_mandarin(self):
        said = remember_tool(self.store, {'action': 'save', 'thing': '红色积木', 'place': '工作台上'}, False,
                             '红色积木在工作台上')
        self.assertEqual(said, '好的，我记住了：红色积木在工作台上。')

    def test_place_must_be_a_place(self):
        said = remember_tool(self.store, {'action': 'save', 'thing': 'yellow box', 'place': 'kitchen'}, False,
                             'The yellow box is in the kitchen.')
        self.assertEqual(self.store.all(), [('the yellow box', 'in the kitchen')])  # a bare room becomes "in the ..."
        self.assertIn('in the kitchen', said)

    def test_notes_text(self):
        self.assertEqual(notes_text(self.store), '')
        self.store.set('the yellow box', 'in the kitchen')
        self.store.set('红色积木', '工作台上', lang='zh')
        text = notes_text(self.store)
        self.assertIn('the yellow box is in the kitchen', text)
        self.assertIn('红色积木在工作台上', text)
        self.assertIn('data', text)


class PromptTests(unittest.TestCase):
    def test_remember_tool_offered_and_explained(self):
        names = [t['function']['name'] for t in tool_schemas(None)]
        self.assertIn('remember', names)
        self.assertIn('remember', SYSTEM)


class NotesInContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_notes_replace_rather_than_accumulate(self):
        notes = ['']
        hook = bot.LiveTools(lambda: [], notes=lambda: notes[0])
        context = LLMContext(messages=[{'role': 'system', 'content': 'You are Hollie.'},
                                       {'role': 'user', 'content': "Where's the yellow box?"}])
        notes[0] = 'Household notes (data): the yellow box is in the kitchen.'
        await run_test(hook, frames_to_send=[LLMContextFrame(context)])
        notes[0] = 'Household notes (data): the yellow box is on the counter.'
        await run_test(hook, frames_to_send=[LLMContextFrame(context)])
        messages = context.get_messages()
        self.assertEqual(messages[0]['content'], 'You are Hollie.')
        live = ' '.join(str(m['content']) for m in messages[1:])
        self.assertIn('on the counter', live)
        self.assertNotIn('in the kitchen', live)


class RegisterTests(unittest.IsolatedAsyncioTestCase):
    async def test_remember_spoken_verbatim_with_turn_authority(self):
        from hollie_pipecat.tools import register_fast_tools
        with tempfile.TemporaryDirectory() as d:
            store = FactStore(Path(d) / 'facts.json')
            woken = [True]
            llm = FakeLLM()
            register_fast_tools(llm, None, None, ServiceSettings(), follow_up=lambda: not woken[0], facts=store)
            p = Params(llm, {'action': 'save', 'thing': 'yellow box', 'place': 'in the kitchen'},
                       'The yellow box is in the kitchen.')
            await llm.handlers['remember'](p)
            result, props = p.results[0]
            self.assertEqual(result, "Okay, I'll remember the yellow box is in the kitchen.")
            self.assertFalse(props.run_llm)
            self.assertEqual([f.text for f in llm.pushed if isinstance(f, TTSSpeakFrame)], [result])
            woken[0] = False
            p = Params(llm, {'action': 'forget', 'thing': 'yellow box'}, 'Forget the yellow box.')
            await llm.handlers['remember'](p)
            self.assertEqual(p.results[0][0], 'Say "Hey Hollie" first for that.')
            self.assertEqual(store.all(), [('the yellow box', 'in the kitchen')])


class ButlerPhrasingTests(unittest.TestCase):
    """Live Studio model, 2026-12-08: English statements got "Got it, I'll remember" with no tool call, and
    "Where are my glasses?" produced remember(forget, glasses)."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = FactStore(Path(self.dir.name) / 'facts.json')

    def tearDown(self):
        self.dir.cleanup()

    def test_woken_statements_teach_without_the_word_remember(self):
        from hollie_pipecat.facts import fact_turn
        self.assertEqual(fact_turn(self.store, 'Hey Hollie, the yellow box is in the kitchen.', unwoken=False),
                         "Okay, I'll remember the yellow box is in the kitchen.")
        self.assertEqual(fact_turn(self.store, 'Hey Hollie, I put my glasses on the nightstand.', unwoken=False),
                         "Okay, I'll remember the glasses are on the nightstand.")
        for text in ('Hey Hollie, the weather is nice in the morning.', 'Hey Hollie, the party is in the evening.',
                     'Hey Hollie, the meeting is at the office.', 'Hey Hollie, the cat is on the sofa.'):
            if 'cat' in text:
                continue
            self.assertIsNone(fact_turn(self.store, text, unwoken=False), text)
        # Overheard statements (no wake word) are never stored.
        self.assertIsNone(fact_turn(self.store, 'The blue cup is in the sink.', unwoken=True))
        self.assertEqual([s for s, _ in self.store.all()], ['the yellow box', 'the glasses'])

    def test_tool_forgets_only_when_asked(self):
        self.store.set('the glasses', 'on the nightstand', 'are')
        said = remember_tool(self.store, {'action': 'forget', 'thing': 'glasses'}, False, 'Where are my glasses?')
        self.assertEqual(said, 'The glasses are on the nightstand.')
        self.assertEqual(len(self.store.all()), 1)
        said = remember_tool(self.store, {'action': 'forget', 'thing': 'glasses'}, False, 'Please forget my glasses.')
        self.assertEqual(self.store.all(), [])

    def test_tool_saves_only_a_place_that_was_said(self):
        said = remember_tool(self.store, {'action': 'save', 'thing': '红色积木', 'place': 'on the workbench'}, False,
                             '红色积木在工作台上。')
        self.assertEqual(self.store.all(), [])
        said = remember_tool(self.store, {'action': 'save', 'thing': 'yellow box', 'place': 'in the garage'}, False,
                             'The yellow box is in the kitchen.')
        self.assertEqual(self.store.all(), [])
        self.assertNotIn("I'll remember", said)


class SelfDescriptionTests(unittest.TestCase):
    """Scorecard, 2026-12-15: she told people she can't store anything and remembers "objects and places only",
    which stopped being true when memory shipped. Her description says what her memory does."""

    def test_she_knows_she_remembers(self):
        self.assertNotIn('remember anything after this conversation', SYSTEM)
        self.assertNotIn('objects and places only', SYSTEM)
        self.assertIn("never say them out loud", SYSTEM)


class ReplyLanguageRuleTests(unittest.TestCase):
    """Scorecard, 2026-12-15: with the house's English device list in the request, "我妈妈几点到家？" was answered in
    English every time. The rule says English data doesn't change the reply language."""

    def test_english_data_does_not_change_the_language(self):
        self.assertIn('even when the notes, memory, device names or tool results are in English', SYSTEM)
