import unittest

from hollie_assistant.router import Route, route


TABLE = [
    ('', 'empty', 0), (' . ', 'empty', 0), ('you', 'empty', 0),
    ('stop', 'stop', 0), ('Stop.', 'stop', 0), ('cancel', 'stop', 0), ('never mind', 'stop', 0),
    ('nevermind', 'stop', 0), ('be quiet', 'stop', 0), ('stop talking', 'stop', 0),
    ('are you there', 'status', 0), ('are you awake?', 'status', 0), ('status', 'status', 0),
    ("what's on the calendar today", 'calendar', 0), ('what is on our family calendar', 'calendar', 0),
    ("what's my schedule", 'calendar', 0), ('anything on the agenda tomorrow', 'calendar', 1),
    ('what are our plans tomorrow', 'calendar', 1), ("what's happening today", 'calendar', 0),
    ('what do you see', 'vision', 0), ('what can you see', 'vision', 0), ('what am I holding', 'vision', 0),
    ('look at this', 'vision', 0), ("what's this", 'vision', 0), ('what is in front of you', 'vision', 0),
    ('how many fingers am I holding up', 'vision', 0),
    ('what is the capital of Australia', 'general', 0), ('tell me a joke', 'general', 0),
    ('what day is it today', 'general', 0), ('stop sign colors in Japan', 'general', 0),
]


class RouterTests(unittest.TestCase):
    def test_phrase_table(self):
        for text, kind, offset in TABLE:
            with self.subTest(text=text):
                r = route(text)
                self.assertEqual(r.kind, kind)
                if kind == 'calendar':
                    self.assertEqual(r.day_offset, offset)

    def test_question_keeps_original_text(self):
        self.assertEqual(route('  What is the capital of Australia? ').question, 'What is the capital of Australia?')
        self.assertIsInstance(route('stop'), Route)


class ContainsStopTests(unittest.TestCase):
    def test_stop_anywhere(self):
        from hollie_assistant.router import contains_stop
        for t in ['Hey, stop.', 'No, stop!', 'Stop. Stop.', 'okay stop', 'please be quiet Hollie',
                  'let me check that with Gemini stop', 'never mind']:
            self.assertTrue(contains_stop(t), t)
        for t in ['tell me a joke', 'what is the bus stop near the school', 'stopwatch']:
            self.assertFalse(contains_stop(t), t)

class MorePhraseTests(unittest.TestCase):
    def test_more_stop_and_status_phrases(self):
        for t in ['Can you stop talking?', 'Please stop.', 'Stop, please.', 'Be quiet!', 'Quiet please', "That's enough.", 'Shush',
                  'Hollie stop', 'Hey Hollie, stop!', 'Okay Holly, stop talking', 'Hollie stop now']:
            self.assertEqual(route(t).kind, 'stop', t)
        for t in ['Are you there, Hollie?', 'Are you there Holly', 'Hollie, are you there?']:
            self.assertEqual(route(t).kind, 'status', t)
        self.assertEqual(route('Can you stop the timer for the oven?').kind, 'timer')  # not 'stop'

    def test_status_with_a_greeting_in_front(self):  # heard live 2026-11-18: these went to the model, or to Gemini
        for t in ['Hey Holly, are you listening?', 'Hey, Hollie, are you there?', 'OK Holly can you hear me?',
                  'Are you still there?']:
            self.assertEqual(route(t).kind, 'status', t)
        self.assertEqual(route('Are you there yet with the dishes?').kind, 'general')
