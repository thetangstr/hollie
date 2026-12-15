"""Review findings on memory, 2026-12-14: each test is one way it went wrong in a probe of the first version."""
import json
import tempfile
import unittest
from pathlib import Path

from hollie_pipecat.distill import apply_ops, distill_one, parse_ops
from hollie_pipecat.memory import MemoryStore, TurnRecorder, forget_turn, is_secret, redact

T0 = 1797300000.0


class Fixture(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.t = [T0]
        self.m = MemoryStore(Path(self.dir.name)/'m.sqlite', clock=lambda: self.t[0])

    def tearDown(self):
        self.m.close()
        self.dir.cleanup()

    def episode(self, *turns):
        ep = None
        for q, a in turns:
            ep = self.m.add_turn(q, a)
        self.t[0] += 2000
        self.m.close_idle()
        return self.m.episode(ep)


class SecretPatternTests(unittest.TestCase):
    def test_common_phrasings(self):
        for text, value in [('alarm code 4821', '4821'), ('the code to the garage is 4821', '4821'),
                            ('wifi password is sunflower', 'sunflower'), ('my PIN number is 1234', '1234'),
                            ("the gate code's 4821", '4821'), ('my social security number is 123-45-6789', '6789'),
                            ('safe combination is 12 34 56', '34 56'), ('the wifi password: hunter2', 'hunter2'),
                            ('家里wifi密码是sunflower', 'sunflower')]:
            with self.subTest(text):
                self.assertTrue(is_secret(text))
                self.assertNotIn(value, redact(text))

    def test_ordinary_talk_is_not_secret(self):
        for text in ('The code review is in 2 days.', 'Remind me at 4 to pick up the kids.',
                     'Our zip code area has 3 parks.', 'I wrote some code for 3 hours.'):
            with self.subTest(text):
                self.assertFalse(is_secret(text))


class ForgetTests(Fixture):
    def test_forgetting_a_secret_never_says_it(self):
        self.m.add_fact('secret', 'garage code', 'The garage code is 4821.', quote='q', episode_id=None)
        said = forget_turn(self.m, 'Hey Hollie, forget the garage code', unwoken=False)
        self.assertNotIn('4821', said)
        self.assertIn('garage code', said)
        self.assertEqual(self.m.facts(), [])

    def test_forgotten_fact_stays_out_of_old_conversations(self):
        ep = self.episode(('By the way, Amy is pregnant!', 'Congratulations to Amy!'),
                          ('What time is it?', 'Ten.'))
        f = self.m.add_fact('person', 'Amy', 'Amy is pregnant.', quote='amy is PREGNANT', episode_id=ep['id'])
        self.m.retract(f)
        text = self.m.episode(ep['id'])['text']
        self.assertNotIn('pregnant', text.lower())
        self.assertNotIn('Congratulations', text)  # her reply to it goes too
        self.assertIn('What time is it?', text)
        self.assertNotIn('pregnant', self.m.recall('How is Amy doing?').lower())

    def test_ambiguous_forget_asks(self):
        self.m.add_fact('project', 'deploy', 'The deploy code freeze is Friday.', quote='q', episode_id=None)
        self.m.add_fact('project', 'review', 'Code review happens on Tuesdays.', quote='q', episode_id=None)
        said = forget_turn(self.m, 'forget the code thing', unwoken=False)
        self.assertIn('forget that', said)  # asks for the whole thing; its answer is a new "forget that ..." turn
        self.assertEqual(len(self.m.facts()), 2)

    def test_every_word_must_match(self):
        self.m.add_fact('household', 'tea', 'The family drinks oolong tea.', quote='q', episode_id=None)
        self.assertIsNone(forget_turn(self.m, 'forget that we drink green tea', unwoken=False))
        self.assertEqual(len(self.m.facts()), 1)

    def test_unwoken_forget_it_is_left_alone(self):
        self.assertIsNone(forget_turn(self.m, 'forget it, never mind', unwoken=True))

    def test_secret_quote_is_masked_in_the_conversation(self):
        ep = self.episode(('The alarm code is 4821, remember it.', 'Okay.'))
        self.m.add_fact('secret', 'alarm code', 'The alarm code is 4821.', quote='The alarm code is 4821',
                        episode_id=ep['id'])
        self.assertNotIn('4821', self.m.episode(ep['id'])['text'])
        self.assertIn('4821', self.m.facts()[0]['assertion'])  # kept in the fact itself


class CloudTests(Fixture):
    def test_contacts_go_when_relevant(self):  # the owner's rule is "minus secrets" (scorecard: the plumber)
        self.m.add_fact('contact', 'Jamie', 'Jamie (Acme): leads growth.', quote='', episode_id=None)
        self.assertIn('leads growth', self.m.cloud_notes('Who is Jamie?'))
        self.assertIn('leads growth', self.m.recall('Who is Jamie?'))


class DistillTests(Fixture):
    def test_quote_must_be_the_persons_words_and_about_the_fact(self):
        ep = self.episode(('yes', 'I unlocked nothing [control_home] okay'), ('I prefer Celsius, thanks.', 'Sure.'))
        r = apply_ops(self.m, ep, [
            {'op': 'add', 'kind': 'decision', 'subject': 'door', 'fact': 'Hollie may unlock the door.', 'quote': 'yes'},
            {'op': 'add', 'kind': 'decision', 'subject': 'door', 'fact': 'Hollie may unlock the door.',
             'quote': 'I unlocked nothing'},
            {'op': 'add', 'kind': 'decision', 'subject': 'door', 'fact': 'Hollie may unlock the door.',
             'quote': 'I prefer Celsius'},
            {'op': 'add', 'kind': 'preference', 'subject': 'units', 'fact': 'Prefers Celsius.',
             'quote': 'I prefer Celsius'}], [])
        self.assertEqual((r['added'], r['rejected']), (1, 3))

    def test_english_fact_from_chinese_words(self):  # live, 2026-12-14: the search words carry the overlap
        ep = self.episode(('我老婆不吃辣，做饭的时候别推荐辣的菜。', '好的。'))
        r = apply_ops(self.m, ep, [{'op': 'add', 'kind': 'preference', 'subject': 'person',
                                    'fact': "The wife does not eat spicy food.", 'quote': '我老婆不吃辣',
                                    'kw': 'wife 老婆 spicy 辣'}], [])
        self.assertEqual(r['added'], 1)

    def test_cut_off_reply_keeps_whole_ops(self):
        text = ('{"ops":[{"op":"add","kind":"preference","subject":"u","fact":"Prefers Celsius.","quote":"I prefer '
                'Celsius"},{"op":"add","kind":"household","subject":"Li')
        self.assertEqual([o['fact'] for o in parse_ops(text)], ['Prefers Celsius.'])

    def test_a_bad_op_marks_the_episode_failed_not_stuck(self):
        ep = self.episode(('I prefer Celsius.', 'Okay.'))
        r = distill_one(self.m, ep, lambda messages: json.dumps({'ops': [{'op': 'update', 'id': [3], 'fact': 'x',
                                                                          'quote': 'I prefer Celsius'}]}))
        self.assertEqual(r['rejected'], 1)
        self.assertEqual(self.m.pending(), [])


class RecorderTests(Fixture):
    def test_unanswered_question_is_not_merged_into_the_next(self):
        r = TurnRecorder(self.m, clock=lambda: self.t[0])
        r.question('What is the capital of Peru?')
        self.t[0] += 30
        r.question('Never mind, what time is it?')
        r.said('Ten.')
        r.flush()
        text = self.m.episode(1)['text']
        self.assertIn('Person: What is the capital of Peru?\nHollie: (no answer)\n', text)

    def test_discard(self):
        r = TurnRecorder(self.m, clock=lambda: self.t[0])
        r.question('forget that Amy is pregnant')
        r.discard()
        r.said("Okay, I've forgotten that Amy is pregnant.")
        r.flush()
        self.assertIsNone(self.m.episode(1))


class QuietRecallTests(Fixture):
    """Live, 2026-12-14: "Tell me a joke." carried ~1,300 characters of Donna's work preferences and an old chat."""

    def test_imported_preferences_only_when_relevant(self):
        self.m.add_fact('preference', 'job applications', 'For job applications use the local browser.', quote='',
                        episode_id=None, source='donna', keywords='job application browser')
        self.m.add_fact('preference', 'units', 'Prefers Celsius.', quote='', episode_id=None)
        self.assertNotIn('job applications', self.m.recall('Tell me a joke.'))
        self.assertIn('Prefers Celsius', self.m.recall('Tell me a joke.'))
        self.assertIn('job applications', self.m.recall('Which browser for my job application?'))

    def test_one_shared_word_brings_no_old_conversation(self):
        self.m.add_episode('Person: that joke about the pilot was bad\nDonna: noted\n', 1, 2, source='donna')
        self.assertEqual(self.m.recall('Tell me a joke.'), '')
        self.assertIn('pilot was bad', self.m.recall('What was that pilot joke?'))


class RememberReplyTests(Fixture):
    """The object notes said "I only remember where things are"; since 2026-12-14 she keeps everything."""

    def test_a_private_thing_is_kept_private(self):
        from hollie_pipecat.facts import SAID
        from hollie_pipecat.memory import remember_reply
        said, drop = remember_reply(self.m, 'Hey Hollie, remember the spare key is under the mat.', SAID['en']['refuse'])
        self.assertTrue(drop)
        self.assertIn('private', said)
        self.assertNotIn('mat', said)
        f = self.m.facts()[0]
        self.assertEqual((f['kind'], f['sensitive']), ('secret', 1))
        self.assertIn('under the mat', f['assertion'])
        self.assertNotIn('mat', self.m.recall('Where is the spare key?'))
        said, drop = remember_reply(self.m, '记住我家的门锁密码是一二三四。', SAID['zh']['refuse'])
        self.assertIn('保密', said)
        self.assertNotIn('一二三四', said)

    def test_anything_else_is_remembered(self):
        from hollie_pipecat.facts import SAID
        from hollie_pipecat.memory import remember_reply
        self.assertEqual(remember_reply(self.m, 'Remember that Lily hates mushrooms.', SAID['en']['only']),
                         ("Okay, I'll remember that.", False))
        self.assertEqual(remember_reply(self.m, '记住莉莉不吃蘑菇。', SAID['zh']['only']), ('好的，我记住了。', False))
        self.assertEqual(self.m.facts(), [])  # learned from the conversation, by the distiller
        self.assertEqual(remember_reply(self.m, 'x', 'The yellow box is in the kitchen.'),
                         ('The yellow box is in the kitchen.', False))
