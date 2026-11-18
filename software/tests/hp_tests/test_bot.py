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
        self.assertEqual([f.name for f in context.tools.standard_tools], ['get_calendar', 'get_weather', 'look', 'ask_big_brain'])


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
        self.assertEqual([f.name for f in schema.standard_tools], ['get_calendar', 'get_weather', 'look', 'ask_big_brain'])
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

