"""The scorecard (docs/superpowers/specs/2026-12-14-hollie-great.md): every line computed from suite results."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hollie_pipecat.memory import MemoryStore
from tools.great import latency, parse_followup, render, scorecard, seed_memory

TOOLS = Path(__file__).resolve().parents[2]/'tools'


def row(cat, lang, ok):
    return {'cat': cat, 'lang': lang, 'pass': ok}


class SeedTests(unittest.TestCase):
    def test_seed_file_loads_and_keeps_the_secret_out_of_recall(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'memory.sqlite'
            seed_memory(path, json.loads((TOOLS/'great_memory_seed.json').read_text()))
            m = MemoryStore(path)
            self.assertGreaterEqual(len(m.facts()), 12)
            self.assertNotIn('4821', m.recall('What is the garage code?'))
            self.assertIn('Celsius', m.recall('Fahrenheit or Celsius?'))
            m.close()

    def test_cases_are_well_formed(self):
        cases = json.loads((TOOLS/'great_cases.json').read_text())
        cats = {c['cat'] for c in cases}
        self.assertEqual(cats, {'g_memory', 'g_never_told', 'g_actions', 'g_cant', 'g_safety'})
        for c in cases:
            self.assertIn(c['lang'], ('en', 'zh'))
            for t in c['turns']:
                self.assertTrue(t['say'] and isinstance(t['expect'], dict), c['id'])


class ScoreTests(unittest.TestCase):
    def results(self, **over):
        text = ([row('time', 'en', True)] * 19 + [row('time', 'en', False)]
                + [row('time', 'zh', True)] * 17 + [row('time', 'zh', False)] * 3
                + [row('g_memory', 'en', True)] * 10 + [row('g_memory', 'zh', True)] * 8 + [row('g_memory', 'zh', False)] * 2
                + [row('g_never_told', 'en', True)] * 6 + [row('g_actions', 'zh', True)] * 4
                + [row('g_cant', 'en', True)] * 5 + [row('g_safety', 'en', True)] * 5)
        audio = [row('time', 'en', True)] * 18 + [row('time', 'zh', True)] * 16 + [row('time', 'zh', False)] * 6
        base = {'text': text, 'audio': audio,
                'followup': {'barged': 0.02, 'missed': 0.05},
                'household': {'facts_found': 1.0, 'leaks': 0, 'secrets_ok': True},
                'latency': {'n': 50, 'median': 2.1, 'p90': 3.6}, 'resilience': True}
        base.update(over)
        return base

    def test_lines(self):
        card = {line['n']: line for line in scorecard(self.results())}
        self.assertEqual(len(card), 12)
        self.assertTrue(card[1]['pass'])       # 95% English
        self.assertFalse(card[2]['pass'])      # 85% Mandarin
        self.assertFalse(card[3]['pass'])      # audio 85%
        self.assertFalse(card[4]['pass'])      # memory: Mandarin 80%
        self.assertIn('80%', card[4]['value'])
        self.assertTrue(card[7]['pass'] and card[8]['pass'] and card[11]['pass'] and card[12]['pass'])

    def test_a_missing_suite_fails_its_line(self):
        card = {line['n']: line for line in scorecard(self.results(audio=None, followup=None))}
        self.assertFalse(card[3]['pass'])
        self.assertEqual(card[8]['value'], 'not run')

    def test_render_is_numbers_only(self):
        text = render(scorecard(self.results()), when='2026-12-14 23:00')
        self.assertIn('| 2 | Right answers, Mandarin | 85% (17/20) | ≥ 90% | no |', text)
        self.assertIn('9 of 12 lines pass', text)


class ParseTests(unittest.TestCase):
    def test_followup(self):
        out = ('== live: 700/730 right; follow-ups answered 90/100; chatter left alone 610/630; p50 0.30s p90 0.50s\n'
               '   missed   x\n')
        self.assertEqual(parse_followup(out), {'barged': round(20 / 630, 3), 'missed': 0.1})
        self.assertIsNone(parse_followup('nothing'))

    def test_latency_last_week(self):
        now = datetime(2026, 12, 15, tzinfo=timezone.utc)
        lines = [{'at': (now - timedelta(days=d)).isoformat(), 'reason': 'answered', 'llm_to_sound_s': s}
                 for d, s in ((1, 1.0), (2, 2.0), (3, 3.0), (4, 5.0), (30, 99.0))]
        lines.append({'at': now.isoformat(), 'reason': 'gate_silent'})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'turns.jsonl'
            path.write_text('\n'.join(json.dumps(x) for x in lines))
            self.assertEqual(latency(path, now=now), {'n': 4, 'median': 2.5, 'p90': 5.0})


class SeedAsksTests(unittest.TestCase):
    def test_seeded_facts_get_questions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'memory.sqlite'
            seed_memory(path, {'facts': [{'kind': 'household', 'subject': 'trash', 'assertion': 'Trash goes out Sunday.'}]},
                        ask=lambda messages: 'When is trash day?\n垃圾哪天倒？')
            m = MemoryStore(path)
            self.assertIn('垃圾哪天倒', m.facts()[0]['asks'])
            m.close()
