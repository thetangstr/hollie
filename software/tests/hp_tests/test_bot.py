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
            user_agg=Fake('user'), history=HistoryWindow(), tools=bot.LiveTools(lambda: []), watch=watch,
            llm=Fake('llm'), claim=ClaimGuard(), tts=Fake('tts'), transport_out=Fake('out'), tap=SpeakerTap(None),
            assistant_agg=Fake('assistant'))
        names = [type(p).__name__ if not isinstance(p, Fake) else p.name for p in bot.ordered(parts)]
        self.assertEqual(names, ['in', 'recorder', 'WakeGate', 'stt', 'RecordOnly', 'DirectedGate', 'FastPaths', 'user',
                                 'HistoryWindow', 'LiveTools', '_Before', 'llm', '_After', 'ClaimGuard', 'tts', 'out',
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


class KeepWarmTests(unittest.TestCase):
    def test_keep_warm_pings(self):
        clock, pings = FakeClock(), []

        def sleep(s):
            clock.now += s
        bot.keep_warm(lambda: pings.append(clock.now), sleep=sleep, every_s=240, running=lambda: clock.now < 540)
        self.assertEqual(pings, [240, 480])

    def test_ping_failure_keeps_going(self):
        clock, calls = FakeClock(), []

        def ping():
            calls.append(1)
            raise OSError('studio down')
        bot.keep_warm(ping, sleep=lambda s: setattr(clock, 'now', clock.now + s), every_s=240,
                      running=lambda: clock.now < 540)
        self.assertEqual(len(calls), 2)


class ToolSchemaTests(unittest.TestCase):
    def test_openai_dicts_become_function_schemas(self):
        from hollie_pipecat.brain import TOOLS
        schema = bot.to_tools_schema(TOOLS)
        self.assertEqual([f.name for f in schema.standard_tools], ['get_calendar', 'look', 'ask_big_brain'])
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
