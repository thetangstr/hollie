import unittest

from hollie_assistant.brain import preamble
from hollie_assistant.fast_brain import SYSTEM
from hollie_assistant.persona import ABOUT
from hollie_assistant.service_config import ServiceSettings


class PersonaTests(unittest.TestCase):
    def test_the_fast_brain_gets_the_self_description(self):
        self.assertIn(ABOUT, SYSTEM)

    def test_gemini_is_told_it_cannot_change_the_house_itself(self):
        from hollie_assistant.persona import ABOUT_BIG
        text = preamble(ServiceSettings())
        self.assertIn(ABOUT_BIG, text)
        self.assertNotIn('control, in every room', text)
        self.assertIn("couldn't reach the house controls", ABOUT_BIG)

    def test_says_what_she_can_and_cannot_do(self):
        for words in ('timer', 'calendar', 'head camera', 'cannot', 'move', 'arm', 'other rooms',
                      'lights', 'thermostat', 'vacuum', 'garage', 'alarms'):
            self.assertIn(words, ABOUT)
        self.assertNotIn('turn lights or other devices on or off', ABOUT)  # she can now, through Home Assistant

    def test_fast_model_is_told_the_camera_is_only_for_what_is_in_front(self):
        self.assertIn('in front of you', SYSTEM)
