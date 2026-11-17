import unittest

from hollie_assistant.brain import preamble
from hollie_assistant.fast_brain import SYSTEM
from hollie_assistant.persona import ABOUT
from hollie_assistant.service_config import ServiceSettings


class PersonaTests(unittest.TestCase):
    def test_both_brains_get_the_same_self_description(self):
        self.assertIn(ABOUT, SYSTEM)
        self.assertIn(ABOUT, preamble(ServiceSettings()))

    def test_says_what_she_can_and_cannot_do(self):
        for words in ('timer', 'calendar', 'head camera', 'cannot', 'move', 'arm', 'other rooms',
                      'lights', 'thermostat', 'vacuum', 'garage', 'alarms'):
            self.assertIn(words, ABOUT)
        self.assertNotIn('turn lights or other devices on or off', ABOUT)  # she can now, through Home Assistant

    def test_fast_model_is_told_the_camera_is_only_for_what_is_in_front(self):
        self.assertIn('in front of you', SYSTEM)
