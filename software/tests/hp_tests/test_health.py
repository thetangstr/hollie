"""Both brains' health (2026-12-14: Antigravity was signed out on the Mini and nothing said so)."""
import unittest

from hollie_pipecat.health import (NOTICE, BrainHealth, NoticeTurns, architecture_report,
                                   health_report, is_health_request)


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


class HealthReportTests(unittest.TestCase):
    def test_matches_explicit_health_and_status_requests(self):
        for phrase in (
            'status', 'Hollie, status check', 'Hey Hollie, health check', 'run a health check',
            "what's your status?", 'check your status please', 'system status', 'diagnostics',
            'are you healthy?', 'are your brains online?', 'is your main brain working?',
            'which brain are you using right now?',
            '状态', '状态检查', '系统状态', '健康检查', '自检', '做个自检',
            '你现在状态怎么样？', '主脑在线吗？', '你现在用哪个大脑？',
        ):
            self.assertTrue(is_health_request(phrase), phrase)

    def test_does_not_intercept_small_talk_or_other_status_queries(self):
        for phrase in (
            'how are you?', 'how are you doing?', 'are you there?', 'are you listening?',
            'are you okay?', "what's up?", '你好吗', '你在吗',
            "what's the status of the vacuum?", 'status of the deebot',
            'arm training status', 'what is the weather?',
        ):
            self.assertFalse(is_health_request(phrase), phrase)

    def test_report_all_up_en_and_zh(self):
        h = BrainHealth(Probe(''), Probe(''))
        house = type('H', (), {'ready': True, 'devices': {'Kitchen': [], 'Living': []}})()
        en = health_report(h, house=house, calendar=object(), wake_connected=True, uptime_s=7200, lang='en')
        self.assertIn('Both my main brain and backup brain are online.', en)
        self.assertIn('home control is connected with 2 devices', en.lower())
        self.assertIn('calendar is ready', en)
        self.assertIn('up for 2 hours', en)

        zh = health_report(h, house=house, calendar=object(), wake_connected=True, uptime_s=7200, lang='zh')
        self.assertIn('主脑和备用大脑都在线', zh)
        self.assertIn('共2个设备', zh)
        self.assertIn('日历已连接', zh)
        self.assertIn('已运行2小时', zh)

    def test_report_studio_down_and_both_down(self):
        h = BrainHealth(Probe('timeout'), Probe(''))
        h.probe(), h.probe()
        house = type('H', (), {'ready': True, 'devices': {'Kitchen': []}})()
        en = health_report(h, house=house, wake_connected=False, lang='en')
        self.assertIn('main brain is offline', en)
        self.assertIn('backup brain', en)
        self.assertIn("can't control the house", en)
        self.assertIn('wake word detection is disconnected', en)

        h2 = BrainHealth(Probe('down'), Probe('auth'))
        h2.check(), h2.check()
        both_en = health_report(h2, lang='en')
        self.assertIn('Both my main brain and backup brain are offline', both_en)
        both_zh = health_report(h2, lang='zh')
        self.assertIn('主脑和备用大脑现在都离线了', both_zh)

    def test_report_two_details_grammar(self):
        h = BrainHealth(Probe(''), Probe(''))
        house = type('H', (), {'ready': True, 'devices': {'A': []}})()
        en = health_report(h, house=house, calendar=object(), lang='en')
        self.assertNotIn(',  and', en)
        self.assertIn('with 1 device and calendar is ready.', en)

    def test_architecture_report_names_models_and_machines(self):
        en = architecture_report(stt_model='mlx-community/Qwen3-ASR-0.6B-8bit', lang='en')
        for token in ('M1 Mac mini', 'Pipecat', 'Qwen3-ASR-0.6B-8bit', 'Kokoro', 'Qwen3.5-9B', 'Gemini', 'SO-ARM101'):
            self.assertIn(token, en)
        zh = architecture_report(stt_model='mlx-community/Qwen3-ASR-0.6B-8bit', lang='zh')
        for token in ('M1 Mac mini', 'Pipecat', 'Qwen3-ASR-0.6B-8bit', 'Kokoro', 'Qwen3.5-9B', 'Gemini', 'SO-ARM101'):
            self.assertIn(token, zh)
