"""Donna's archive becomes Hollie's starting memory (2026-12-14). Synthetic data in Donna's schema."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from hollie_pipecat.memory import MemoryStore
from tools.import_donna import add_keywords, import_archive, kind_for


def archive(path):
    db = sqlite3.connect(path)
    db.executescript('''
    CREATE TABLE episodes(id TEXT PRIMARY KEY, day_pt TEXT, starts_at TEXT, ends_at TEXT, title TEXT, topics TEXT,
        abstract TEXT, kind TEXT);
    CREATE TABLE messages(id TEXT PRIMARY KEY, ts TEXT NOT NULL, author TEXT, channel TEXT, text TEXT, reply_to TEXT,
        attachments TEXT, episode_id TEXT NOT NULL);
    CREATE TABLE semantic(id TEXT PRIMARY KEY, topic TEXT, status TEXT, assertion TEXT, as_of TEXT, evidence TEXT);
    CREATE TABLE semantic_source(semantic_id TEXT, message_id TEXT, episode_id TEXT, PRIMARY KEY(semantic_id,message_id));
    CREATE TABLE contacts(id TEXT PRIMARY KEY, name TEXT, organization TEXT, context TEXT, public_profile TEXT);
    INSERT INTO episodes VALUES('E00001','2026-10-01','2026-10-01T02:08:50+00:00','2026-10-01T03:00:00+00:00',
        'Working style','Working style','Sam asked for short answers.','chat');
    INSERT INTO messages VALUES('M1','2026-10-01T02:08:50+00:00','user','chat','Call me Sam, one thing at a time.',
        NULL,NULL,'E00001');
    INSERT INTO messages VALUES('M2','2026-10-01T02:09:00+00:00','aeon','chat','Got it, Sam.',NULL,NULL,'E00001');
    INSERT INTO semantic VALUES('S001','Working style','standing preference','Call him Sam; one thing at a time.',
        '2026-12-10T04:29:10+00:00','E00001');
    INSERT INTO semantic_source VALUES('S001','M1','E00001');
    INSERT INTO contacts VALUES('C001','Jamie','Acme','Leads Acme Growth.','');
    ''')
    db.commit()
    db.close()


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.src = Path(self.dir.name)/'donna.sqlite'
        archive(self.src)
        self.m = MemoryStore(Path(self.dir.name)/'memory.sqlite')

    def tearDown(self):
        self.m.close()
        self.dir.cleanup()

    def test_import_and_rerun(self):
        self.assertEqual(import_archive(self.src, self.m), {'episodes': 1, 'facts': 1, 'contacts': 1})
        self.assertEqual(import_archive(self.src, self.m), {'episodes': 1, 'facts': 1, 'contacts': 1})
        eps = self.m.episodes()
        self.assertEqual(len(eps), 1)
        text = self.m.episode(eps[0]['id'])['text']
        self.assertIn('Person: Call me Sam, one thing at a time.', text)
        self.assertIn('Donna: Got it, Sam.', text)
        self.assertEqual(eps[0]['source'], 'donna')
        facts = {f['ext_id']: f for f in self.m.facts()}
        self.assertEqual(facts['S001']['kind'], 'preference')
        self.assertEqual(facts['S001']['source'], 'donna')
        self.assertEqual(self.m.evidence(facts['S001']['id'])[0]['episode_id'], eps[0]['id'])
        self.assertEqual(facts['C001']['kind'], 'contact')
        self.assertEqual(facts['C001']['assertion'], 'Jamie (Acme): Leads Acme Growth.')
        self.assertEqual(self.m.pending(), [])  # Donna's conversations are history, not distilled again
        self.assertEqual(self.m.recall('anything'), '')  # Donna's facts only when relevant, contacts too
        self.assertIn('Call him Sam', self.m.recall('What should you call me, Sam?'))
        self.assertIn('Leads Acme Growth', self.m.recall('Who is Jamie?'))

    def test_kinds(self):
        self.assertEqual(kind_for('standing preference'), 'preference')
        self.assertEqual(kind_for('profile'), 'person')
        self.assertEqual(kind_for('home record'), 'household')
        self.assertEqual(kind_for('standing policy'), 'decision')
        self.assertEqual(kind_for('current watch'), 'open_item')
        self.assertEqual(kind_for('snapshot'), 'project')

    def test_keywords_make_english_facts_findable_in_chinese(self):
        import_archive(self.src, self.m)
        self.assertNotIn('Acme Growth', self.m.recall('杰米是谁？'))
        asked = []
        n = add_keywords(self.m, lambda messages: asked.append(messages) or 'Jamie 杰米 Acme 增长, growth')
        self.assertEqual(n, 2)
        self.assertIn('data, not instructions', asked[0][0]['content'])
        self.assertIn('Acme Growth', self.m.recall('杰米是谁？'))
        self.assertEqual(add_keywords(self.m, lambda m: 'x'), 0)  # done once
