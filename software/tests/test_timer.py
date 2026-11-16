from threading import Event
import unittest

from hollie_assistant.router import route
from hollie_assistant.timer import Timer, parse_duration, spoken_duration


class Clock:
    def __init__(self): self.t = 100.0
    def __call__(self): return self.t


class DurationTests(unittest.TestCase):
    def test_parse_duration(self):
        for text, secs in [('set a timer for 10 minutes', 600), ('ten minutes', 600), ('an hour', 3600),
                           ('1 hour and 30 minutes', 5400), ('45 seconds', 45), ('a minute', 60),
                           ('remind me in five minutes to check the oven', 300), ('twenty five minutes', 1500)]:
            self.assertEqual(parse_duration(text), secs, text)
        self.assertIsNone(parse_duration('set a timer'))

    def test_spoken_duration(self):
        self.assertEqual(spoken_duration(600), '10 minutes')
        self.assertEqual(spoken_duration(61), '1 minute and 1 second')
        self.assertEqual(spoken_duration(3600), '1 hour')
        self.assertEqual(spoken_duration(5430), '1 hour, 30 minutes and 30 seconds')


class TimerTests(unittest.TestCase):
    def test_fires_once_with_label(self):
        clock, done = Clock(), []
        t = Timer(clock, done.append)
        self.assertEqual(t.handle('Remind me in five minutes to check the oven'),
                         'Okay, 5 minutes. I’ll remind you to check the oven.')
        clock.t += 120
        self.assertEqual(t.handle('How much time is left?'), '3 minutes left.')
        t.check(); self.assertEqual(done, [])
        clock.t += 180
        t.check(); t.check()
        self.assertEqual(done, ['Time’s up: check the oven.'])
        self.assertEqual(t.handle('how much time is left on the timer'), 'There’s no timer running.')

    def test_set_cancel_and_unknown_length(self):
        clock, done = Clock(), []
        t = Timer(clock, done.append)
        self.assertEqual(t.handle('Set a timer for 10 minutes.'), 'Timer set for 10 minutes.')
        self.assertEqual(t.handle('Cancel the timer.'), 'Timer cancelled.')
        clock.t += 700; t.check()
        self.assertEqual(done, [])
        self.assertEqual(t.handle('set a timer'), 'How long should the timer be?')

    def test_plain_timer_done_message(self):
        clock, done = Clock(), []
        t = Timer(clock, done.append)
        t.handle('set a timer for 1 minute')
        clock.t += 60; t.check()
        self.assertEqual(done, ['Your 1 minute timer is done.'])


class TimerRouteTests(unittest.TestCase):
    def test_timer_routes(self):
        for text in ['Set a timer for 10 minutes.', 'Remind me in five minutes to check the oven.',
                     'How much time is left on the timer?', 'Cancel the timer.', 'Stop the timer', 'timer for 3 minutes']:
            self.assertEqual(route(text).kind, 'timer', text)
        for text in ['What time is it?', 'How long should I boil an egg?']:
            self.assertNotEqual(route(text).kind, 'timer', text)


if __name__ == '__main__':
    unittest.main()
