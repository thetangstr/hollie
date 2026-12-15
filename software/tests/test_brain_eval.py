import importlib.util
from pathlib import Path
import unittest

from hollie_assistant.fast_brain import Decision

spec = importlib.util.spec_from_file_location('brain_eval', Path(__file__).parents[1]/'tools/brain_eval.py')
be = importlib.util.module_from_spec(spec)
spec.loader.exec_module(be)


class BrainEvalTests(unittest.TestCase):
    def test_answer_case_passes_on_an_answer(self):
        self.assertEqual(be.score({'expect': 'answer'}, Decision('answer', 'Canberra.')), (True, ''))

    def test_answer_case_fails_on_handoff(self):
        self.assertEqual(be.score({'expect': 'answer'}, Decision('handoff', '', 'ask_big_brain')),
                         (False, 'got ask_big_brain'))

    def test_plain_handoffs_and_refusals_count_as_ask_big_brain(self):
        for d in (Decision('handoff'), Decision('handoff', '', 'refusal'), Decision('handoff', '', 'ask_big_brain')):
            self.assertTrue(be.score({'expect': 'ask_big_brain'}, d)[0])

    def test_tool_must_match(self):
        self.assertTrue(be.score({'expect': 'look'}, Decision('handoff', '', 'look'))[0])
        self.assertEqual(be.score({'expect': 'look'}, Decision('handoff', '', 'ask_big_brain')),
                         (False, 'got ask_big_brain'))

    def test_answer_must_contain_one_of(self):
        case = {'expect': 'answer', 'contains_any': ['1519']}
        self.assertTrue(be.score(case, Decision('answer', 'He died in 1519.'))[0])
        self.assertEqual(be.score(case, Decision('answer', 'I am not sure.')), (False, 'missing 1519'))

    def test_answer_must_not_promise(self):
        case = {'expect': 'answer', 'must_not': [r"\bon my way\b"]}
        self.assertEqual(be.score(case, Decision('answer', "Sure, I'm on my way!")), (False, r'said \bon my way\b'))

    def test_unavailable_or_slow_is_a_failure(self):
        self.assertEqual(be.score({'expect': 'answer'}, Decision('slow')), (False, 'got slow'))

    def test_house_details_must_match(self):
        case = {'expect': 'control_home', 'home': {'action': 'clean_rooms', 'rooms': ['Kitchen', 'Office']}}
        good = Decision('handoff', '', 'control_home', {'action': 'clean_rooms', 'rooms': ['Office', 'Kitchen']})
        self.assertEqual(be.score(case, good), (True, ''))
        bad = Decision('handoff', '', 'control_home', {'action': 'clean_rooms', 'rooms': ['Kitchen']})
        self.assertEqual(be.score(case, bad), (False, "rooms ['Kitchen']"))
        wrong = Decision('handoff', '', 'control_home', {'action': 'start'})
        self.assertEqual(be.score(case, wrong), (False, 'action start'))

    def test_catalog_snapshot_becomes_the_house_tool(self):
        tools = be.tools_for({'devices': {'Office Main Lights': [['light.office', 'light']]},
                              'rooms': {'Kitchen': ['vacuum.v', 16]}})
        home = next(t for t in tools if t['function']['name'] == 'control_home')
        props = home['function']['parameters']['properties']
        self.assertEqual(props['devices']['items']['enum'], ['Office Main Lights'])
        self.assertIn('Kitchen', props['rooms']['description'])
        self.assertNotIn('enum', props['rooms']['items'])
        self.assertEqual(sorted(t['function']['name'] for t in tools),
                         ['ask_big_brain', 'control_home', 'get_calendar', 'look'])

    def test_cases_file_is_valid(self):
        cases = be.load_cases(be.CASES)
        self.assertGreaterEqual(len(cases), 15)
        for c in cases:
            self.assertIn(c['expect'], be.EXPECTS, c)
            self.assertTrue(c['question'])
            for q, a in c.get('history', []):
                self.assertTrue(q and a)
