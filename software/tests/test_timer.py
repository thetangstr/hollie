import json
from pathlib import Path
import tempfile
import unittest

from hollie_assistant.router import route
from hollie_assistant.timer import Timer, parse_duration, spoken_duration


class Clock:
    def __init__(self): self.t = 100.0
    def __call__(self): return self.t


class Wall:
    def __init__(self): self.t = 1_800_000_000.0
    def __call__(self): return self.t


class DurationTests(unittest.TestCase):
    def test_parse_duration(self):
        for text, secs in [('set a timer for 10 minutes', 600), ('ten minutes', 600), ('an hour', 3600),
                           ('1 hour and 30 minutes', 5400), ('45 seconds', 45), ('a minute', 60),
                           ('remind me in five minutes to check the oven', 300), ('twenty five minutes', 1500),
                           ('Set a 5-minute timer.', 300), ('a ten-minute timer', 600), ('half an hour', 1800),
                           ('an hour and a half', 5400), ('1.5 hours', 5400), ('seventy five minutes', 4500),
                           ('two and a half minutes', 150)]:
            self.assertEqual(parse_duration(text), secs, text)
        for text in ['set a timer', 'eggminutes', 'one point five']:
            self.assertIsNone(parse_duration(text), text)

    def test_spoken_duration(self):
        self.assertEqual(spoken_duration(600), '10 minutes')
        self.assertEqual(spoken_duration(61), '1 minute and 1 second')
        self.assertEqual(spoken_duration(3600), '1 hour')
        self.assertEqual(spoken_duration(5430), '1 hour, 30 minutes and 30 seconds')


class TimerTests(unittest.TestCase):
    def make(self, path=None):
        self.clock, self.wall = Clock(), Wall()
        return Timer(self.clock, path=path, wall=self.wall)

    def test_fires_once_with_label(self):
        t = self.make()
        self.assertEqual(t.handle('Remind me in five minutes to check the oven'),
                         'Okay, 5 minutes. I’ll remind you to check the oven.')
        self.clock.t += 120; self.wall.t += 120
        self.assertEqual(t.handle('How much time is left?'), '3 minutes left.')
        self.assertIsNone(t.due_message())
        self.clock.t += 180; self.wall.t += 180
        self.assertEqual(t.due_message(), 'Time’s up: check the oven.')
        self.assertIsNone(t.due_message())
        self.assertEqual(t.handle('how much time is left on the timer'), 'There’s no timer running.')

    def test_set_cancel_and_unknown_length(self):
        t = self.make()
        self.assertEqual(t.handle('Set a timer for 10 minutes.'), 'Timer set for 10 minutes.')
        self.assertEqual(t.handle('Cancel the timer.'), 'Timer cancelled.')
        self.clock.t += 700
        self.assertIsNone(t.due_message())
        self.assertEqual(t.handle('set a timer'), 'How long should the timer be?')

    def test_words_like_stop_or_off_in_a_label_do_not_cancel(self):
        t = self.make()
        self.assertEqual(t.handle('Set a timer for 10 minutes to turn off the oven'), 'Timer set for 10 minutes.')
        self.assertEqual(t.handle('Remind me in 5 minutes to stop the laundry'),
                         'Replacing your 10 minute timer. Okay, 5 minutes. I’ll remind you to stop the laundry.')

    def test_plain_timer_done_message(self):
        t = self.make()
        t.handle('set a timer for 1 minute')
        self.clock.t += 60; self.wall.t += 60
        self.assertEqual(t.due_message(), 'Your 1 minute timer is done.')

    def test_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'timer.json'
            t = self.make(path)
            t.handle('Remind me in 10 minutes to check the oven')
            self.assertTrue(path.exists())
            wall = self.wall.t
            later = Timer(Clock(), path=path, wall=lambda: wall + 120)  # restarted 2 minutes later
            self.assertEqual(later.handle('how much time is left'), '8 minutes left.')
            missed = Timer(Clock(), path=path, wall=lambda: wall + 900)  # restarted after it should have fired
            self.assertEqual(missed.due_message(), 'Time’s up: check the oven.')
            self.assertFalse(path.exists())


class TimerRouteTests(unittest.TestCase):
    def test_timer_routes(self):
        for text in ['Set a timer for 10 minutes.', 'Remind me in five minutes to check the oven.',
                     'How much time is left on the timer?', 'Cancel the timer.', 'Stop the timer', 'timer for 3 minutes',
                     'Set a 5-minute timer.']:
            self.assertEqual(route(text).kind, 'timer', text)
        for text in ['What time is it?', 'How long should I boil an egg?']:
            self.assertNotEqual(route(text).kind, 'timer', text)


if __name__ == '__main__':
    unittest.main()


class MandarinTimerTests(unittest.TestCase):
    """Eval 2026-12-08: "十分钟后提醒我关火。" went to the model (which said it couldn't) and "幫我set一個3分鐘的 timer"
    got "How long should the timer be?". Mandarin timers run on the same fast path and are answered in Mandarin."""

    def make(self):
        self.wall = Wall()
        return Timer(Clock(), wall=self.wall)

    def test_mandarin_durations(self):
        for text, secs in [('设一个五分钟的计时器', 300), ('十分钟后提醒我关火', 600), ('幫我set一個3分鐘的 timer', 180),
                           ('定时二十五分钟', 1500), ('半小时后叫我', 1800), ('一个半小时', 5400), ('两分钟', 120),
                           ('四十五秒', 45), ('一小时三十分钟', 5400), ('十二分钟', 720), ('一分半', 90)]:
            self.assertEqual(parse_duration(text), secs, text)

    def test_mandarin_routes_to_the_timer(self):
        for text in ('设一个五分钟的计时器。', '十分钟后提醒我关火。', '幫我set一個3分鐘的 timer', '倒计时三分钟',
                     '计时器还剩多少时间？', '取消计时器'):
            self.assertEqual(route(text).kind, 'timer', text)
        for text in ('今天几号？', '五分钟能走到学校吗？', '记住红色积木在工作台上。'):
            self.assertNotEqual(route(text).kind, 'timer', text)

    def test_mandarin_replies(self):
        t = self.make()
        self.assertEqual(t.handle('十分钟后提醒我关火。'), '好的，10分钟后提醒你关火。')
        self.wall.t += 120
        self.assertEqual(t.handle('计时器还剩多少时间？'), '还剩8分钟。')
        self.assertEqual(t.handle('设一个五分钟的计时器。'), '已替换你的10分钟计时器。好的，5分钟计时开始。')
        self.wall.t += 300
        self.assertEqual(t.due_message(), '5分钟计时到了。')
        self.assertEqual(t.handle('取消计时器'), '现在没有计时器。')
        self.assertEqual(t.handle('设个计时器'), '要计时多久？')
        t.handle('十分钟后提醒我关火')
        self.wall.t += 600
        self.assertEqual(t.due_message(), '时间到了：关火。')


class MandarinTimerFalseMatchTests(unittest.TestCase):
    """Review 2026-12-08: 计时/定时 matched inside 估计时间, 确定时间, 设计时 and "定时把灯关掉"."""

    def test_ordinary_speech_is_not_a_timer(self):
        for text in ('我估计时间来不及了，取消吧', '我们确定时间了吗？', '定时把灯关掉', '设计时要注意什么？', '一定时间内完成',
                     '统计时长', '固定时间吃饭'):
            self.assertNotEqual(route(text).kind, 'timer', text)

    def test_real_timers_still_route(self):
        for text in ('计时五分钟', '定时二十五分钟', '五分钟的计时', '倒计时三分钟', '定个时，十分钟', '取消计时器',
                     '设一个五分钟的计时器。', '十分钟后提醒我关火。', '计时器还剩多少时间？'):
            self.assertEqual(route(text).kind, 'timer', text)


class NamedTimerTests(unittest.TestCase):
    """Review, 2026-12-15: naming the running timer while cancelling or asking replaced it with a new one."""

    def test_naming_the_timer_cancels_or_asks_it(self):
        for cancel, ask in (('Cancel the five minute timer.', 'How long is left on the 10 minute timer?'),
                            ('取消五分钟的计时器', '十分钟的计时器还剩多少')):
            t = Timer(Clock(), wall=Wall())
            t.handle('Set a timer for 10 minutes.')
            self.assertNotIn('Replac', t.handle(ask))
            self.assertNotIn('替换', t.handle(ask))
            self.assertIsNotNone(t.ends_at)
            self.assertIn(t.handle(cancel), ('Timer cancelled.', '计时器取消了。'))
            self.assertIsNone(t.ends_at)

    def test_a_timer_to_turn_something_off_is_still_set(self):
        t = Timer(Clock(), wall=Wall())
        self.assertIn('10 minutes', t.handle('Set a timer for 10 minutes to turn off the oven.'))
        self.assertIsNotNone(t.ends_at)
        t = Timer(Clock(), wall=Wall())
        self.assertIn('10分钟', t.handle('十分钟后提醒我关掉烤箱'))
        self.assertIsNotNone(t.ends_at)
