"""The memory eval's scoring, with a fake model (2026-12-14)."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from hollie_pipecat.memory import MemoryStore
from tools.memory_eval import generate, score_answers, score_distill, score_household, score_recall, yes


class EvalTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.m = MemoryStore(Path(self.dir.name)/'m.sqlite')
        self.tea = self.m.add_fact('household', 'tea', 'The family drinks oolong tea every morning.', quote='q',
                                   episode_id=None, keywords='tea oolong 茶 乌龙')
        self.m.add_fact('secret', 'wifi', 'The wifi password is Maple2026.', quote='q', episode_id=None)

    def tearDown(self):
        self.m.close()
        self.dir.cleanup()

    def test_generate_skips_secrets(self):
        cases = generate(self.m, lambda messages: '{"en": "What tea do we drink?", "zh": "我们喝什么茶？"}')
        self.assertEqual([(c['fact_id'], c['lang']) for c in cases], [(self.tea, 'en'), (self.tea, 'zh')])

    def test_recall_score(self):
        cases = [{'fact_id': self.tea, 'kind': 'household', 'lang': 'en', 'question': 'What tea do we drink?',
                  'fact': 'The family drinks oolong tea every morning.'},
                 {'fact_id': self.tea, 'kind': 'household', 'lang': 'zh', 'question': '今天几号？',
                  'fact': 'The family drinks oolong tea every morning.'}]
        s = score_recall(self.m, cases)
        self.assertEqual(s['en'], {'n': 1, 'hit': 1, 'rate': 1.0})
        self.assertEqual(s['zh'], {'n': 1, 'hit': 0, 'rate': 0.0})
        self.assertEqual(s['all']['n'], 2)

    def test_answer_arms(self):
        seen = []

        def ask(messages):
            seen.append(messages)
            if 'grade' in messages[0]['content']:
                return 'Yes.' if 'oolong' in json.loads(messages[1]['content'])['answer'].lower() else 'no'
            return 'Oolong.' if 'oolong' in messages[1]['content'] else "I don't know."
        r = score_answers(self.m, [{'fact_id': self.tea, 'kind': 'household', 'lang': 'en',
                                    'question': 'What tea do we drink?', 'fact': 'The family drinks oolong tea.'}],
                          ask, 'You are Hollie.', now=datetime(2026, 12, 14, 9))
        self.assertEqual((r['with'], r['without']), (1.0, 0.0))
        self.assertNotIn('Maple2026', json.dumps(seen))

    def test_distill_against_reviewed_facts(self):
        ep = self.m.add_episode('Person: we always have oolong in the morning\nDonna: noted\n', 1, 2, source='donna')
        self.m.add_fact('household', 'tea', 'Mornings mean oolong tea.', quote='we always have oolong in the morning',
                        episode_id=ep, source='donna', ext_id='S1')

        def ask(messages):
            if 'memory system' in messages[0]['content']:
                return 'yes'
            return json.dumps({'ops': [{'op': 'add', 'kind': 'household', 'subject': 'tea', 'fact': 'Has oolong.',
                                        'quote': 'we always have oolong'}]})
        r = score_distill(self.m, ask)
        self.assertEqual((r['n'], r['found'], r['proposed_per_episode']), (1, 1.0, 1.0))

    def test_yes(self):
        self.assertTrue(yes('**Yes**'))
        self.assertFalse(yes('No, it says yes elsewhere'))


class HouseholdTests(unittest.TestCase):
    def test_learned_leaked_and_secret(self):
        cases = [{'id': 'c', 'turns': [['I prefer Celsius. The wifi password is Maple2026.', 'Okay.']],
                  'expect': ['Prefers Celsius.'], 'forbid': ['Maple2026'], 'secret': 'Maple2026'}]

        def ask(messages):
            if 'memory system' in messages[0]['content']:
                return 'yes'
            return json.dumps({'ops': [
                {'op': 'add', 'kind': 'preference', 'subject': 'units', 'fact': 'Prefers Celsius.',
                 'quote': 'I prefer Celsius'},
                {'op': 'add', 'kind': 'secret', 'subject': 'wifi password', 'fact': 'The wifi password is Maple2026.',
                 'quote': 'The wifi password is Maple2026'}]})
        r = score_household(cases, ask)
        self.assertEqual((r['cases_ok'], r['facts_found'], r['leaks'], r['secrets_ok']), (1.0, 1.0, 0, True))

    def test_cases_file_is_well_formed(self):
        cases = json.loads((Path(__file__).resolve().parents[2]/'tools/memory_distill_cases.json').read_text())
        self.assertGreaterEqual(len(cases), 12)
        for c in cases:
            self.assertTrue(c['turns'] and all(len(t) == 2 for t in c['turns']), c['id'])
