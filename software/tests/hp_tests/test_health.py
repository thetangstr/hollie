"""Both brains' health (2026-12-14: Antigravity was signed out on the Mini and nothing said so)."""
import unittest

from hollie_pipecat.health import NOTICE, BrainHealth, NoticeTurns


class Probe:
    def __init__(self, *results):
        self.results = list(results)

    def __call__(self):
        r = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(r, BaseException):
            raise r
        return r


class HealthTests(unittest.TestCase):
    def test_one_failed_probe_is_not_down(self):
        h = BrainHealth(Probe('timeout'), Probe(''))
        h.probe()
        self.assertTrue(h.studio_up)
        h.probe()
        self.assertFalse(h.studio_up)
        self.assertEqual(h.studio_error, 'timeout')

    def test_one_good_probe_brings_it_back(self):
        h = BrainHealth(Probe('down', 'down', ''), Probe(''))
        h.probe(), h.probe()
        self.assertFalse(h.studio_up)
        h.probe()
        self.assertTrue(h.studio_up)
        self.assertEqual(h.studio_error, '')

    def test_exception_counts_as_failure(self):
        h = BrainHealth(Probe(TimeoutError()), Probe(''))
        h.probe(), h.probe()
        self.assertFalse(h.studio_up)
        self.assertEqual(h.studio_error, 'TimeoutError')

    def test_check_runs_both(self):
        h = BrainHealth(Probe(''), Probe('auth'))
        h.check()
        self.assertTrue(h.studio_up)
        self.assertFalse(h.cloud_up)
        self.assertEqual(h.state(), {'studio': 'up', 'studio_error': '', 'cloud': 'down', 'cloud_error': 'auth'})

    def test_quota_is_down_too(self):
        h = BrainHealth(Probe(''), Probe('quota'))
        h.check()
        self.assertFalse(h.cloud_up)

    def test_notice_once_per_outage(self):
        h = BrainHealth(Probe('down', 'down', 'down', '', 'down', 'down'), Probe(''))
        h.probe(), h.probe()
        self.assertEqual(h.take_notice('en'), NOTICE['studio']['en'])
        self.assertIsNone(h.take_notice('en'))
        h.probe()
        self.assertIsNone(h.take_notice('en'))
        h.probe()  # back up
        self.assertIsNone(h.take_notice('en'))
        h.probe(), h.probe()
        self.assertEqual(h.take_notice('en'), NOTICE['studio']['en'])

    def test_both_down_has_its_own_line(self):  # review: "using my backup" + "backup isn't working" contradicted
        h = BrainHealth(Probe('down'), Probe('auth'))
        h.check(), h.check()
        self.assertEqual(h.take_notice('zh'), NOTICE['both']['zh'])
        self.assertIsNone(h.take_notice('zh'))

    def test_cloud_then_studio(self):
        h = BrainHealth(Probe('', 'down', 'down'), Probe('auth'))
        h.check()
        self.assertEqual(h.take_notice('en'), NOTICE['cloud']['en'])
        h.probe(), h.probe()
        self.assertEqual(h.take_notice('en'), NOTICE['both']['en'])  # now nothing answers

    def test_real_cloud_answer_clears_it(self):  # review: one failed hourly check muted the backup for an hour
        h = BrainHealth(Probe(''), Probe('timeout'))
        h.check()
        self.assertFalse(h.cloud_up)
        h.saw_cloud_ok()
        self.assertTrue(h.cloud_up)
        self.assertEqual(h.state()['cloud_error'], '')

    def test_hourly_check_uses_the_real_question(self):
        reach, ask = Probe(''), Probe('timeout')
        h = BrainHealth(reach, Probe(''), check_studio=ask)
        h.check(), h.check()
        self.assertFalse(h.studio_up)
        self.assertEqual(h.studio_error, 'timeout')


class NoticeTurnsTests(unittest.TestCase):
    """Review 2026-12-14: the notice came after the bridge line, after a timer alarm and after "didn't catch that".
    It is said only after the whole answer to a woken question."""

    def test_after_a_woken_answer_only(self):
        n = NoticeTurns()
        self.assertFalse(n.reply_done(idle=True))  # a timer alarm or an apology: no question was asked
        n.turn_started(woken=True)
        self.assertFalse(n.reply_done(idle=False))  # the bridge: the cloud answer is still coming
        self.assertTrue(n.reply_done(idle=True))
        self.assertFalse(n.reply_done(idle=True))  # once per question

    def test_not_after_follow_up_speech(self):
        n = NoticeTurns()
        n.turn_started(woken=False)
        self.assertFalse(n.reply_done(idle=True))

    def test_copy(self):
        self.assertEqual(NOTICE['both']['en'], "Heads up: both my brains are offline right now, so I can't answer "
                                               "questions. Timers and stop still work.")
        self.assertEqual(NOTICE['studio']['en'], "Heads up: my main brain is offline, so I'm using my backup and "
                                                 "can't control the house right now.")
        self.assertEqual(NOTICE['cloud']['en'], "Heads up: my backup brain isn't working, so if my main brain goes "
                                                "offline I won't be able to answer.")
