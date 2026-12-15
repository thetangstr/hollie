import unittest

from hollie_assistant.usage import UsageGate, parse_usage

FIXTURE = ("Gemini Models\tWeekly Limit Remaining\t100%\t2026-11-23T04:16:37Z\n"
           "Gemini Models\tFive Hour Limit Remaining\t100%\t2026-11-16T09:16:37Z\n"
           "Claude and GPT models\tWeekly Limit Remaining\t100%\t2026-11-23T04:16:37Z\n")


def usage(five, weekly=100, other=100):
    return (f"Gemini Models\tWeekly Limit Remaining\t{weekly}%\tx\n"
            f"Gemini Models\tFive Hour Limit Remaining\t{five}%\tx\n"
            f"Claude and GPT models\tWeekly Limit Remaining\t{other}%\tx\n")


class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t


class UsageTests(unittest.TestCase):
    def gate(self, outputs, clock=None):
        self.calls = 0
        def run():
            self.calls += 1
            out = outputs[min(self.calls, len(outputs)) - 1]
            if isinstance(out, Exception): raise out
            return out
        return UsageGate(run, reserve=20.0, max_age_s=600, clock=clock or Clock())

    def test_parse_fixture(self):
        self.assertEqual(parse_usage(FIXTURE), {
            'Gemini Models/Weekly Limit Remaining': 100.0,
            'Gemini Models/Five Hour Limit Remaining': 100.0,
            'Claude and GPT models/Weekly Limit Remaining': 100.0})

    def test_reserve_boundary(self):
        self.assertTrue(self.gate([usage(21)]).allows())
        self.assertFalse(self.gate([usage(20)]).allows())
        self.assertFalse(self.gate([usage(90, weekly=15)]).allows())
        self.assertTrue(self.gate([usage(90, other=5)]).allows())

    def test_refresh_when_stale(self):
        clock = Clock()
        g = self.gate([usage(50)], clock)
        g.allows(); self.assertEqual(self.calls, 1)
        clock.t = 599; g.allows(); self.assertEqual(self.calls, 1)
        clock.t = 601; g.allows(); self.assertEqual(self.calls, 2)
        g.mark_stale(); g.allows(); self.assertEqual(self.calls, 3)

    def test_failed_refresh_keeps_last(self):
        g = self.gate([usage(50), RuntimeError('agy down')])
        self.assertTrue(g.allows())
        g.mark_stale()
        self.assertTrue(g.allows())
        self.assertEqual(g.gemini_min(), 50.0)

    def test_reserve_per_pool(self):  # Gemini down to its reserve, the Claude pool untouched
        g = self.gate([usage(90, weekly=6, other=100)])
        self.assertFalse(g.allows())
        self.assertTrue(g.allows('Claude and GPT models'))
        self.assertFalse(self.gate([usage(90, weekly=6, other=10)]).allows('Claude and GPT models'))

    def test_unknown_usage_allows(self):
        g = self.gate([RuntimeError('agy down')])
        self.assertTrue(g.allows())
        self.assertIsNone(g.gemini_min())
