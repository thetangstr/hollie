"""Hollie's memory store: episodes of what was said to her, facts distilled from them (2026-12-14)."""
import os
import stat
import tempfile
import unittest
from pathlib import Path

from hollie_pipecat.memory import MemoryStore, is_secret

DAY = 86400.0
T0 = 1797300000.0  # 2026-12-14


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.path = Path(self.dir.name)/'memory.sqlite'
        self.m = MemoryStore(self.path, clock=self.clock, gap_s=900)

    def tearDown(self):
        self.m.close()
        self.dir.cleanup()

    def test_file_is_private(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_turns_group_into_episodes_by_gap(self):
        a = self.m.add_turn('What is the weather?', 'Sunny, 20 degrees.')
        self.clock.t += 60
        b = self.m.add_turn('And tomorrow?', 'Rain.')
        self.clock.t += 1000
        c = self.m.add_turn('Set a timer', 'Done.')
        self.assertEqual(a, b)
        self.assertNotEqual(b, c)
        self.assertEqual([e['id'] for e in self.m.pending()], [a])  # a new episode closed the first; c is still open
        self.clock.t += 1000
        self.m.close_idle()
        self.assertEqual([e['id'] for e in self.m.pending()], [a, c])
        self.assertIn('Person: And tomorrow?\nHollie: Rain.', self.m.pending()[0]['text'])
        self.m.mark_distilled(a)
        self.assertEqual([e['id'] for e in self.m.pending()], [c])

    def fact(self, assertion, kind='preference', subject='Sam', keywords='', **kw):
        ep = self.m.add_turn('x', assertion)
        return self.m.add_fact(kind, subject, assertion, quote=assertion, episode_id=ep, keywords=keywords, **kw)

    def test_search_english_and_chinese(self):
        self.fact('Sam likes short answers, one thing at a time.')
        self.fact('山姆喜欢喝乌龙茶。', subject='山姆')
        self.assertEqual(len(self.m.search_facts('How should you answer me? short')), 1)
        self.assertEqual(len(self.m.search_facts('我喜欢喝什么茶')), 1)

    def test_bilingual_keywords(self):
        self.fact('The spare charger is for the robot vacuum.', kind='household', subject='spare charger',
                  keywords='charger vacuum 充电器 扫地机')
        self.assertEqual(len(self.m.search_facts('备用充电器是干什么的')), 1)

    def test_secrets_never_recalled(self):
        self.fact('The garage code is 4821.', kind='secret', subject='garage code', sensitive=True)
        self.assertEqual(self.m.search_facts('garage code'), [])
        self.assertNotIn('4821', self.m.recall('what is the garage code?'))
        self.assertEqual(len(self.m.search_facts('garage code', include_sensitive=True)), 1)

    def test_episode_snippets_are_redacted(self):
        self.m.add_turn('Remember the garage code is 4821', "I'll keep that.")
        snippets = self.m.search_episodes('the garage code')  # two shared words, not one
        self.assertEqual(len(snippets), 1)
        self.assertNotIn('4821', snippets[0]['text'])
        self.assertIn('[secret]', snippets[0]['text'])

    def test_supersede_keeps_history_and_recall_shows_the_new(self):
        old = self.fact('Jamie leads Acme Growth.', kind='person', subject='Jamie')
        self.clock.t += DAY
        ep = self.m.add_turn('x', 'Jamie now leads Acme Ops.')
        new = self.m.supersede(old, 'Jamie leads Acme Ops.', quote='Jamie now leads Acme Ops.', episode_id=ep)
        rows = {f['id']: f for f in self.m.facts(active_only=False)}
        self.assertEqual(rows[old]['status'], 'superseded')
        self.assertEqual(rows[old]['valid_to'], self.clock.t)
        self.assertEqual(rows[new]['status'], 'active')
        text = self.m.recall('Who leads Acme?')
        self.assertIn('Jamie leads Acme Ops.', text)
        self.assertNotIn('Acme Growth', text)
        self.assertIn('as of 2026-12-1', text)

    def test_retract_hides_it(self):
        f = self.fact('Sam drinks oolong tea.')
        self.m.retract(f)
        self.assertEqual(self.m.search_facts('oolong'), [])

    def test_recall_has_always_on_preferences_and_is_bounded(self):
        self.fact('Call him Sam.', subject='Sam')
        for i in range(60):
            self.fact(f'Project {i} is about gardens and lawns number {i}.', kind='project', subject=f'Project {i}')
        text = self.m.recall('tell me about lawns')
        self.assertIn('Call him Sam.', text)
        self.assertLessEqual(len(text), 1500)
        self.assertIn('data', text.lower())  # framed as data, not instructions

    def test_import_is_idempotent(self):
        e1 = self.m.add_episode('Person: hi\nDonna: hello', T0 - 30 * DAY, T0 - 30 * DAY, source='donna',
                                title='Hello', ext_id='E00001')
        e2 = self.m.add_episode('Person: hi\nDonna: hello', T0 - 30 * DAY, T0 - 30 * DAY, source='donna',
                                title='Hello', ext_id='E00001')
        self.assertEqual(e1, e2)
        f1 = self.m.add_fact('preference', 'Sam', 'Call him Sam.', quote='Call him Sam.', episode_id=e1,
                             source='donna', ext_id='S001')
        f2 = self.m.add_fact('preference', 'Sam', 'Call him Sam.', quote='Call him Sam.', episode_id=e1,
                             source='donna', ext_id='S001')
        self.assertEqual(f1, f2)
        self.assertEqual(len(self.m.facts()), 1)

    def test_imported_episodes_are_never_distilled_again(self):
        self.m.add_episode('Person: hi', T0, T0, source='donna', ext_id='E1')
        self.assertEqual(self.m.pending(), [])

    def test_delete(self):
        f = self.fact('Sam likes tea.')
        self.m.delete_fact(f)
        self.assertEqual(self.m.facts(active_only=False), [])


class SecretTests(unittest.TestCase):
    def test_secrets(self):
        for text in ('The garage code is 4821', 'my PIN is 1234', 'wifi password: hunter2', '密码是 8899',
                     'card number 4111 1111 1111 1111', 'account 123456789012'):
            self.assertTrue(is_secret(text), text)
        for text in ('Call him Sam.', 'The meeting is at 10', 'Acme costs $99 a month', '我家有3个房间'):
            self.assertFalse(is_secret(text), text)
