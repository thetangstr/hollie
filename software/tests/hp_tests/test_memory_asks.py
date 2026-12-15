"""Questions written for each fact, so other words and the other language find it (2026-12-14).

The scorecard's memory line: Mandarin questions about English facts and paraphrases ("outreach candidates on the
list") missed facts that shared no word with the question. Each fact now carries questions a person might ask about
it, in English and Mandarin, with other spellings of names (Mia / 米亚), written by the MacBook model once.
"""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hollie_pipecat.distill import ASKS_PROMPT, enrich
from hollie_pipecat.memory import MemoryStore


class AsksTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)/'m.sqlite'
        self.m = MemoryStore(self.path)

    def tearDown(self):
        self.m.close()
        self.dir.cleanup()

    def test_a_question_written_for_the_fact_finds_it(self):
        f = self.m.add_fact('contact', 'Mia', 'Mia coordinates the family calendar.', quote='', episode_id=None)
        self.assertEqual(self.m.search_facts('米亚在家里负责什么？'), [])
        self.m.set_asks(f, "What does Mia do at home?\n米亚在家里负责什么？\n谁管家里的日程？")
        self.assertEqual([x['id'] for x in self.m.search_facts('米亚负责什么事情？')], [f])

    def test_plurals_match(self):
        f = self.m.add_fact('project', 'outreach', 'Riley is an outreach candidate.', quote='', episode_id=None)
        self.assertEqual([x['id'] for x in self.m.search_facts('Any outreach candidates?')], [f])

    def test_old_store_gains_the_column(self):
        self.m.close()
        db = sqlite3.connect(self.path)
        db.execute('ALTER TABLE facts DROP COLUMN asks')
        db.commit()
        db.close()
        self.m = MemoryStore(self.path)
        f = self.m.add_fact('household', 'trash', 'Trash goes out Sunday.', quote='', episode_id=None)
        self.m.set_asks(f, 'When is trash day?')
        self.assertEqual(self.m.fact(f)['asks'], 'When is trash day?')

    def test_enrich(self):
        a = self.m.add_fact('household', 'trash', 'Trash goes out Sunday.', quote='', episode_id=None)
        self.m.add_fact('secret', 'garage code', 'The garage code is 4821.', quote='', episode_id=None)
        seen = []

        def ask(messages):
            seen.append(messages)
            return '1. When is trash day?\n- 垃圾哪天倒？\n\n周日要倒垃圾吗？'
        self.assertEqual(enrich(self.m, ask), 1)  # never a secret
        self.assertEqual(seen[0][0]['content'], ASKS_PROMPT)
        self.assertEqual(self.m.fact(a)['asks'], 'When is trash day?\n垃圾哪天倒？\n周日要倒垃圾吗？')
        self.assertEqual(enrich(self.m, ask), 0)  # once

    def test_enrich_failure_leaves_it_for_later(self):
        self.m.add_fact('household', 'trash', 'Trash goes out Sunday.', quote='', episode_id=None)

        def ask(messages):
            raise TimeoutError()
        self.assertEqual(enrich(self.m, ask), 0)
        self.assertEqual(enrich(self.m, lambda m: 'When is trash day?'), 1)
