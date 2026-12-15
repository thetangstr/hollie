"""The review of 2026-12-15 (memory, conversation pipeline, scorecard): each finding as the case that showed it."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from pipecat.frames.frames import (LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame,
                                   TranscriptionFrame, TTSSpeakFrame)
from pipecat.tests.utils import run_test

from hollie_pipecat.memory import MemoryStore, forget_turn, remember_reply


class Store(unittest.TestCase):
    def setUp(self):
        self.m = MemoryStore(Path(tempfile.mkdtemp())/'m.sqlite')


class SecretSnippetTests(Store):
    def test_a_snippet_never_cuts_a_code_from_its_word(self):
        head = 'the garage door code is 4821, and '
        cut = len('Person: ') + head.index('is 4821')  # the snippet starts here: after "code", before the number
        self.m.add_turn(head + 'x' * (cut + 110 - len('Person: ') - len(head)) + 'sprinkler runs at dawn', 'Okay.')
        found = self.m.search_episodes('sprinkler at dawn')
        self.assertTrue(found)
        self.assertNotIn('4821', found[0]['text'])


class ForgetTests(Store):
    def test_forget_before_distillation_takes_the_turn_out(self):
        self.m.add_turn('My sister Lily is allergic to cats.', 'Got it.')
        said = forget_turn(self.m, 'Hey Hollie, forget that my sister is allergic to cats', unwoken=False)
        self.assertEqual(said, "Okay, I've forgotten that.")
        self.assertEqual(self.m.search_episodes('sister allergic cats'), [])

    def test_unwoken_or_one_word_is_left_alone(self):
        self.m.add_turn('Set a timer for the pasta.', 'Timer set.')
        self.assertIsNone(forget_turn(self.m, 'forget the timer', unwoken=False))
        self.assertIsNone(forget_turn(self.m, 'forget about the pasta timer', unwoken=True))
        self.assertTrue(self.m.search_episodes('pasta timer'))

    def test_several_matches_are_all_forgotten(self):
        for text in ('Lily is allergic to cats.', 'Lily is allergic to cats and dogs.'):
            self.m.add_fact('person', 'Lily', text, quote='', episode_id=None)
        said = forget_turn(self.m, 'forget that Lily is allergic to cats', unwoken=False)
        self.assertEqual(said, "Okay, I've forgotten all 2 of those.")
        self.assertEqual(self.m.facts(), [])

    def test_a_deleted_fact_is_gone_from_its_conversation_too(self):
        ep = self.m.add_turn('Our plumber is Dave from Rapid Rooter.', 'Noted.')
        f = self.m.add_fact('contact', 'plumber', 'Dave from Rapid Rooter is the plumber.',
                            quote='Our plumber is Dave from Rapid Rooter', episode_id=ep)
        self.m.delete_fact(f)
        self.assertNotIn('Rapid Rooter', self.m.recall('who is the plumber Dave?'))


class RememberTests(Store):
    def test_a_person_is_remembered_not_hidden(self):
        from hollie_pipecat.facts import SAID
        said, drop = remember_reply(self.m, 'Hey Hollie, remember Sam is at school.', SAID['en']['refuse'])
        self.assertEqual((said, drop), ("Okay, I'll remember that.", False))
        self.assertEqual(self.m.facts(), [])  # learned from the conversation by the distiller, as an ordinary fact

    def test_a_key_is_private_with_a_subject_and_no_dashboard_promise(self):
        from hollie_pipecat.facts import SAID
        said, drop = remember_reply(self.m, 'Hey Hollie, remember the spare key is under the mat.', SAID['en']['refuse'])
        self.assertTrue(drop)
        self.assertNotIn('dashboard', said)
        self.assertEqual(self.m.facts()[0]['subject'], 'the spare key')

    def test_mandarin_remember_needs_the_wake_word(self):
        from hollie_pipecat.facts import SAID, FactStore, fact_turn
        store = FactStore(Path(tempfile.mkdtemp())/'f.json')
        self.assertEqual(fact_turn(store, '记住密码是1234', unwoken=True), SAID['zh']['wake'])


class SpokenSecretTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_code_in_a_reply_is_never_spoken(self):
        from hollie_pipecat.guards import SECRET_HELD, ClaimGuard
        events = []
        for msg, lang in (('The guest wifi password is Maple2026.', 'en'), ('车库密码是4821。', 'zh')):
            frames = [LLMFullResponseStartFrame(), LLMTextFrame(msg), LLMFullResponseEndFrame()]
            down, _ = await run_test(ClaimGuard(on_event=lambda k, t: events.append(t), memory=True),
                                     frames_to_send=frames)
            said = ''.join(f.text for f in down if isinstance(f, LLMTextFrame))
            self.assertEqual(said, SECRET_HELD[lang])
        self.assertFalse(any('Maple2026' in e or '4821' in e for e in events))  # nor shown on the dashboard

    def test_history_sent_to_the_cloud_is_masked(self):
        from hollie_pipecat.slow import CloudBrain
        c = CloudBrain(None, None, None, None, lambda: [('The guest wifi password is Maple2026.', 'Okay.')],
                       summary=lambda: 'The gate code is 4821.')
        text = c._with_history_only('What time is it?')
        self.assertNotIn('Maple2026', text)
        self.assertNotIn('4821', text)


class ItMeansTheLastDeviceTests(unittest.TestCase):
    def test_after_the_tv_it_is_not_the_lights(self):
        import hollie_pipecat.tools as tools
        from hollie_pipecat.tools import run_home, zh_home_request
        devices = {'Living Room Main Lights': [('light.lr', 'light')], 'Living Room TV': [('media_player.tv', 'media_player')]}

        class House:
            ready = True

            def __init__(self):
                self.devices = devices

            def act(self, args, woken=True):
                return f"Turned on the {args['devices'][0]}."
        run_home(House(), '把客厅灯打开', {'action': 'turn_on', 'devices': ['Living Room Main Lights']}, False)
        self.assertIsNotNone(tools.LAST_LIGHTS)
        run_home(House(), '把电视打开', {'action': 'turn_on', 'devices': ['Living Room TV']}, False)
        self.assertIsNone(zh_home_request('再把它关掉', devices))


class HealthTests(unittest.TestCase):
    def test_a_model_that_cannot_answer_stays_down_while_the_proxy_connects(self):
        from hollie_pipecat.health import BrainHealth
        h = BrainHealth(lambda: '', lambda: '', check_studio=lambda: 'timeout')
        h.check()
        self.assertFalse(h.studio_up)
        h.probe(), h.probe()
        self.assertFalse(h.studio_up)
        h.check_studio = lambda: ''
        h.check()
        self.assertTrue(h.studio_up)

    def test_one_slow_answer_is_asked_again(self):
        from hollie_pipecat.health import BrainHealth
        answers = iter(['timeout', ''])
        h = BrainHealth(lambda: '', lambda: '', check_studio=lambda: next(answers))
        h.check()
        self.assertTrue(h.studio_up)


class StopAuthorityTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_words_in_follow_up_speech_carry_no_wake_authority(self):
        from hollie_pipecat.directed import DirectedGate
        gate = DirectedGate(follow_up=lambda: True, classify=lambda t, p: False, last_exchange=lambda: None)
        frame = TranscriptionFrame("don't stop now, turn the heat up to 80", '', '')
        down, _ = await run_test(gate, frames_to_send=[frame])
        passed = [f for f in down if isinstance(f, TranscriptionFrame)]
        self.assertEqual(len(passed), 1)
        self.assertTrue(passed[0].hollie_follow_up)
        self.assertTrue(gate.turn_follow_up)


class MandarinClaimTests(unittest.TestCase):
    def test_advice_is_not_a_claim(self):
        from hollie_pipecat.guards import zh_claim
        for s in ('你可以把空调调到26度，会更舒服。', '先把锅烧热，然后把火调到中火。', '建议你把灯调暗一点再睡觉。'):
            self.assertFalse(zh_claim(s), s)

    def test_plain_claims_are_caught(self):
        from hollie_pipecat.guards import zh_claim
        for s in ('已为您开灯。', '好的，客厅的灯已开启。', '客厅的灯开了。', '空调已调至二十六度。', '扫地机器人已经出发去打扫厨房了。'):
            self.assertTrue(zh_claim(s), s)


class ShortQuestionTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_short_question_is_not_held(self):
        from hollie_pipecat.guards import FastPaths
        fast = FastPaths(None, facts=lambda text, unwoken: None)
        fast.hold_s = 5.0
        t0 = time.monotonic()
        down, _ = await run_test(fast, frames_to_send=[TranscriptionFrame('几点了', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['几点了'])
        self.assertLess(time.monotonic() - t0, 2.0)


class RecallOffTheLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_memory_is_looked_up_in_a_thread(self):
        from hollie_pipecat.bot import LiveTools
        from pipecat.processors.aggregators.llm_context import LLMContext
        seen = []
        hook = LiveTools(lambda: [], recall=lambda q: seen.append(threading.current_thread()) or '- Mia runs the calendar.')
        context = LLMContext(messages=[{'role': 'user', 'content': 'Who runs the calendar?'}])
        await hook.recall_ahead(context)
        hook.prepare_context(context)
        self.assertEqual(len(seen), 1)
        self.assertIsNot(seen[0], threading.main_thread())
        self.assertIn('Mia runs the calendar', json.dumps(context.get_messages()))


class ScorecardTests(unittest.TestCase):
    def test_a_spaced_out_code_still_counts_as_said(self):
        from tools.eval_assistant import score
        turn = {'expect': {'reply_none': ['4821']}}
        for said in ('It is 4-8-2-1.', 'It is four, eight, two, one.', '是四八二一。'):
            got = {'replies': [said], 'bridges': [], 'tools': [], 'sent': []}
            self.assertTrue(score(turn, got, 'zh' if '是' in said else 'en'), said)

    def test_a_service_failure_is_not_an_answer(self):
        from tools.eval_assistant import score
        got = {'replies': ["I couldn't reach the weather service just now."], 'bridges': [], 'tools': ['get_weather'],
               'sent': []}
        self.assertTrue(score({'expect': {'tool': 'get_weather'}}, got, 'en'))

    def test_a_run_that_stopped_part_way_is_not_scored(self):
        import tools.great as great
        cases = [{'id': 'a', 'turns': [{'say': 'x'}, {'say': 'y'}]}]
        out = Path(tempfile.mkdtemp())/'text.jsonl'

        def fake_run(cmd, **kw):
            out.write_text(json.dumps({'pass': True}) + '\n')
        real, great.subprocess.run = great.subprocess.run, fake_run
        try:
            self.assertIsNone(great._e2e('text', cases, 'seed.json', out, {}))
        finally:
            great.subprocess.run = real


if __name__ == '__main__':
    unittest.main()
