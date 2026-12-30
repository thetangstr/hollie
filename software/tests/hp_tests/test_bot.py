import unittest

from pipecat.processors.frame_processor import FrameProcessor

from hollie_pipecat import bot
from hollie_pipecat.directed import DirectedGate
from hollie_pipecat.echo import SpeakerTap
from hollie_pipecat.guards import ClaimGuard, FastPaths, HistoryWindow
from hollie_pipecat.slow import StudioWatch
from hollie_pipecat.turnlog import RecordOnly
from hollie_pipecat.wake_gate import WakeGate


class Fake(FrameProcessor):
    def __init__(self, name):
        super().__init__(name=name)


class PipelineOrderTests(unittest.TestCase):
    def test_pipeline_order(self):
        watch = StudioWatch(lambda q: None)
        parts = bot.Parts(
            transport_in=Fake('in'), recorder=Fake('recorder'), gate=WakeGate(lambda c: False), stt=Fake('stt'),
            record_only=RecordOnly('/nonexistent', None, active=lambda: False),
            directed=DirectedGate(lambda: False, lambda t, p: True, lambda: None), fast_paths=FastPaths(None),
            user_agg=Fake('user'), history=HistoryWindow(), answers=Fake('answers'),
            tools=bot.LiveTools(lambda: []), watch=watch,
            llm=Fake('llm'), claim=ClaimGuard(), tts=Fake('tts'), transport_out=Fake('out'), tap=SpeakerTap(None),
            assistant_agg=Fake('assistant'))
        names = [type(p).__name__ if not isinstance(p, Fake) else p.name for p in bot.ordered(parts)]
        self.assertEqual(names, ['in', 'recorder', 'WakeGate', 'stt', 'RecordOnly', 'DirectedGate', 'FastPaths', 'user',
                                 'HistoryWindow', 'answers', 'LiveTools', '_Before', 'llm', '_After', 'ClaimGuard', 'tts', 'out',
                                 'SpeakerTap', 'assistant'])


class AnswerHoldTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_aggregated_question_holds_audio(self):
        from pipecat.frames.frames import LLMContextFrame, TranscriptionFrame
        from pipecat.processors.aggregators.llm_context import LLMContext
        from pipecat.tests.utils import run_test
        held = []
        hook = bot.LiveTools(lambda: [], on_turn=lambda: held.append(True))
        context = LLMContext(messages=[{'role': 'user', 'content': 'Complete question'}])
        await run_test(hook, frames_to_send=[TranscriptionFrame('First part', '', ''),
                                           TranscriptionFrame('and the rest', '', ''), LLMContextFrame(context)])
        self.assertEqual(held, [True])

    async def test_tool_result_context_is_not_a_new_question(self):
        from pipecat.frames.frames import LLMContextFrame
        from pipecat.processors.aggregators.llm_context import LLMContext
        from pipecat.tests.utils import run_test
        held = []
        hook = bot.LiveTools(lambda: [], on_turn=lambda: held.append(True))
        context = LLMContext(messages=[{'role': 'user', 'content': 'Question'},
                                       {'role': 'tool', 'content': 'Result', 'tool_call_id': 'c1'}])
        await run_test(hook, frames_to_send=[LLMContextFrame(context)])
        self.assertEqual(held, [])

    async def test_oversized_multibyte_request_gets_local_feedback_without_model_or_hold(self):
        from pipecat.frames.frames import LLMContextFrame, TTSSpeakFrame
        from pipecat.processors.aggregators.llm_context import LLMContext
        from pipecat.tests.utils import run_test
        held=[]
        hook=bot.LiveTools(lambda: [],on_turn=lambda:held.append(True),max_request_bytes=200)
        context=LLMContext(messages=[{'role':'user','content':'中文'*100}])
        down,_=await run_test(hook,frames_to_send=[LLMContextFrame(context)])
        self.assertFalse(any(isinstance(f,LLMContextFrame) for f in down))
        self.assertTrue(any(isinstance(f,TTSSpeakFrame) for f in down))
        self.assertEqual(held,[])


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class WatchdogTests(unittest.TestCase):
    def test_watchdog_exits_on_stall(self):
        clock, exits = FakeClock(), []
        w = bot.Watchdog(clock=clock, device_id=lambda: 7, exit=exits.append, stall_s=5)
        w.heard()
        clock.now = 4.9
        w.check()
        self.assertEqual(exits, [])
        clock.now = 5.1
        w.check()
        self.assertEqual(exits, [75])

    def test_watchdog_exits_on_device_change(self):
        device, exits = [7], []
        w = bot.Watchdog(clock=FakeClock(), device_id=lambda: device[0], exit=exits.append)
        w.heard()
        w.check()
        device[0] = 9
        w.check()
        self.assertEqual(exits, [75])


class WarmBrainTests(unittest.IsolatedAsyncioTestCase):
    async def run_warm(self, infer):
        clock = FakeClock()

        async def sleep(s):
            clock.now += s
        await bot.warm_brain(infer, sleep=sleep, first_s=5, every_s=240, running=lambda: clock.now < 500)
        return clock

    async def test_warms_at_start_and_every_few_minutes(self):
        at = []
        clock = FakeClock()

        async def sleep(s):
            clock.now += s

        async def infer():
            at.append(clock.now)
        await bot.warm_brain(infer, sleep=sleep, first_s=5, every_s=240, running=lambda: clock.now < 500)
        self.assertEqual(at, [5, 245, 485])

    async def test_failure_keeps_going(self):
        calls = []

        async def infer():
            calls.append(1)
            raise OSError('studio down')
        await self.run_warm(infer)
        self.assertEqual(len(calls), 3)

    def test_warm_context_is_the_real_prompt(self):
        from hollie_pipecat.brain import SYSTEM
        context = bot.warm_context(None)
        self.assertEqual(context.get_messages()[0], {'role': 'system', 'content': SYSTEM})
        self.assertEqual([f.name for f in context.tools.standard_tools],
                         ['get_calendar', 'add_calendar_event', 'get_weather', 'shopping_list', 'house_check',
                          'daily_briefing', 'arm_training_help', 'get_status', 'control_arm', 'look', 'remember',
                          'ask_big_brain'])


class LogPolicyTests(unittest.TestCase):
    def record(self, name, level, message='the family said something'):
        return {'name': name, 'level': type('L', (), {'no': level})(), 'message': message}

    def test_normal_mode_keeps_words_out(self):  # review: the level was fixed at start; some warnings carry words
        keep, fmt = bot.log_policy(lambda: False)
        self.assertFalse(keep(self.record('pipecat.services.openai.base_llm', 10)))
        self.assertTrue(keep(self.record('pipecat.services.openai.base_llm', 30)))
        self.assertNotIn('{message}', fmt(self.record('pipecat.services.openai.base_llm', 30)))
        self.assertIn('{message}', fmt(self.record('hollie_pipecat.stt', 30)))

    def test_test_sessions_log_everything_and_it_can_change_while_running(self):
        on = [True]
        keep, fmt = bot.log_policy(lambda: on[0])
        rec = self.record('pipecat.services.openai.base_llm', 10)
        self.assertTrue(keep(rec))
        self.assertIn('{message}', fmt(rec))
        on[0] = False
        self.assertFalse(keep(rec))


class ToolSchemaTests(unittest.TestCase):
    def test_openai_dicts_become_function_schemas(self):
        from hollie_pipecat.brain import TOOLS
        schema = bot.to_tools_schema(TOOLS)
        self.assertEqual([f.name for f in schema.standard_tools],
                         ['get_calendar', 'add_calendar_event', 'get_weather', 'shopping_list', 'house_check',
                          'daily_briefing', 'arm_training_help', 'get_status', 'control_arm', 'look', 'remember',
                          'ask_big_brain'])
        self.assertEqual(schema.standard_tools[0].required, ['start'])


class WatchdogStartTests(unittest.TestCase):
    def test_no_audio_ever_also_restarts(self):
        clock, exits = FakeClock(), []
        w = bot.Watchdog(clock=clock, device_id=lambda: 7, exit=exits.append, stall_s=5, start_grace_s=20)
        clock.now = 19
        w.check()
        self.assertEqual(exits, [])
        clock.now = 21
        w.check()
        self.assertEqual(exits, [75])


class ChimeTests(unittest.TestCase):
    def test_chime_is_played_but_not_cancelled(self):
        # Written to the echo reference, the chime was misaligned with afplay's real start and the canceller then
        # suppressed the first words of the question (measured 2026-11-17). Silero doesn't take a chime for speech.
        ran = []
        bot.play_chime(popen=lambda argv, **kw: ran.append(argv))
        self.assertEqual(ran, [['/usr/bin/afplay', bot.CHIME]])


class SpeakerKeepAliveTests(unittest.TestCase):
    def test_keepalive_pcm_is_minus_50_dbfs(self):
        import numpy as np
        pcm = bot.keepalive_pcm(24000)
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float64) / 32768.0
        rms_db = 20 * np.log10(np.sqrt(np.mean(samples ** 2)))
        self.assertTrue(-53 < rms_db < -47, rms_db)

    def test_speaker_keepalive_opens_and_closes_stream(self):
        events = []

        class FakeStream:
            def __init__(self, cb):
                self.cb = cb

            def start_stream(self):
                events.append('start')

            def stop_stream(self):
                events.append('stop')

            def close(self):
                events.append('close')

        class FakePA:
            def get_format_from_width(self, w):
                return w

            def open(self, **kw):
                events.append(('open', kw['rate'], kw['channels'], kw['output']))
                self.stream = FakeStream(kw['stream_callback'])
                return self.stream

        pa = FakePA()
        ka = bot.SpeakerKeepAlive(pa, rate=24000)
        data, flag = pa.stream.cb(None, 2048, None, 0)
        self.assertEqual(len(data), 4096)
        ka.close()
        self.assertEqual(events, [('open', 24000, 1, True), 'start', 'stop', 'close'])

    def test_needs_keepalive_skips_mac_mini_speakers(self):
        class PA:
            def __init__(self, name):
                self._name = name

            def get_default_output_device_info(self):
                return {'name': self._name}
        self.assertFalse(bot._needs_keepalive(PA('Mac mini Speakers')))
        self.assertTrue(bot._needs_keepalive(PA('External Headphones')))


class PulseTests(unittest.IsolatedAsyncioTestCase):
    async def test_pulse_reports_audio_rms(self):
        import numpy as np
        seen = []
        w = bot.Watchdog(clock=FakeClock(), device_id=lambda: 1, exit=lambda c: None)
        p = bot.Pulse(None, w, on_audio=lambda rms, ovf, chunks: seen.append((rms, ovf, chunks)))
        pcm = (np.ones(320, dtype=np.int16) * 1200).tobytes()
        out = await p.filter(pcm)
        self.assertEqual(out, pcm)
        self.assertEqual(seen, [(1200, 0, 1)])



class WatchdogDeafTests(unittest.TestCase):
    """2026-12-11: after a restart one copy of Hollie heard the wake word but nothing after it (a step between the
    wake gate and speech detection had hung); a restart fixed it. Two wakes in a row with no speech detected after
    either restart her, once the second wake's listening time is over."""

    def setUp(self):
        self.clock, self.exits = FakeClock(), []
        self.w = bot.Watchdog(clock=self.clock, device_id=lambda: 7, exit=self.exits.append, stall_s=5, deaf_s=10)

    def tick(self, t):
        self.clock.now = t
        self.w.heard()
        self.w.check()

    def test_two_unheard_wakes_restart(self):
        self.tick(1); self.w.woke()
        self.tick(12); self.w.woke()
        self.tick(21)
        self.assertEqual(self.exits, [])
        self.tick(22.5)
        self.assertEqual(self.exits, [75])

    def test_speech_after_a_wake_resets(self):
        self.tick(1); self.w.woke()
        self.tick(3); self.w.speech()
        self.tick(12); self.w.woke()
        self.tick(40)
        self.assertEqual(self.exits, [])

    def test_quiet_unheard_wakes_are_not_deafness(self):
        # 2026-12-12: a person across the room was too quiet for speech detection; restarting her didn't help
        self.tick(1); self.w.woke()
        self.tick(9); self.w.unheard(peak=500, detected=False)
        self.tick(12); self.w.woke()
        self.tick(20); self.w.unheard(peak=500, detected=False)
        self.tick(40)
        self.assertEqual(self.exits, [])

    def test_loud_unheard_wakes_still_restart(self):
        self.tick(1); self.w.woke()
        self.tick(9); self.w.unheard(peak=3000, detected=False)
        self.tick(12); self.w.woke()
        self.tick(20); self.w.unheard(peak=3000, detected=False)
        self.tick(22.5)
        self.assertEqual(self.exits, [75])

    def test_loud_sound_that_detection_caught_is_not_deafness(self):
        self.tick(1); self.w.woke()
        self.tick(9); self.w.unheard(peak=3000, detected=True)  # dishes: detected, no question
        self.tick(12); self.w.woke()
        self.tick(20); self.w.unheard(peak=3000, detected=True)
        self.tick(40)
        self.assertEqual(self.exits, [])

    def test_one_unheard_wake_is_fine(self):
        self.tick(1); self.w.woke()
        self.tick(60)
        self.assertEqual(self.exits, [])


class StudioProbeTests(unittest.TestCase):
    """The 30 s check of the main brain only asks whether the MacBook is reachable (review 2026-12-14: a chat request
    every 30 s could queue behind her answers and evict her cached prompt). The hourly check asks a real question."""

    def test_reachable(self):
        seen = []

        class Conn:
            def close(self): seen.append('closed')
        self.assertEqual(bot.studio_probe('http://mac:18080', connect=lambda addr, timeout: seen.append((addr, timeout))
                                          or Conn()), '')
        self.assertEqual(seen, [(('mac', 18080), 3.0), 'closed'])

    def test_refused_is_down(self):
        def refuse(addr, timeout):
            raise ConnectionRefusedError()
        self.assertEqual(bot.studio_probe('http://mac:18080', connect=refuse), 'down')

    def test_asleep_is_timeout(self):
        def hang(addr, timeout):
            raise TimeoutError()
        self.assertEqual(bot.studio_probe('http://mac:18080', connect=hang), 'timeout')


class StudioAnswerProbeTests(unittest.TestCase):
    def probe(self, outcome):
        import logging
        from urllib.error import URLError
        sent = []

        class Reply:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{}'

        def opener(req, timeout):
            sent.append((req, timeout))
            if outcome == 'ok':
                return Reply()
            raise URLError('refused') if outcome == 'refused' else TimeoutError()
        with self.assertLogs('hollie_pipecat', level='DEBUG') as cm:
            logging.getLogger('hollie_pipecat').debug('probe test')
            result = bot.studio_answer_probe('http://mac:18080', 'secret-token', opener=opener)
        self.assertFalse(any('secret-token' in line for line in cm.output))
        return result, sent

    def test_ok(self):
        import json
        result, sent = self.probe('ok')
        self.assertEqual(result, '')
        req, timeout = sent[0]
        self.assertEqual((req.full_url, req.get_method(), timeout),
                         ('http://mac:18080/v1/chat/completions', 'POST', 20.0))
        self.assertEqual(json.loads(req.data)['max_tokens'], 1)

    def test_refused_is_down(self):
        self.assertEqual(self.probe('refused')[0], 'down')

    def test_hang_is_timeout(self):
        self.assertEqual(self.probe('hang')[0], 'timeout')
