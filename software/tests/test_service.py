import json
from pathlib import Path
import tempfile
from threading import Event, Thread
import time
import unittest

from hollie_assistant.brain import BrainReply
from hollie_assistant.fast_brain import Decision
from hollie_assistant.calendar import CalendarDay
from hollie_assistant.calendar_speech import local_day
from hollie_assistant.devices import CameraError
from hollie_assistant.service import PHRASES, Hollie, dispatch_capture
from hollie_assistant.service_config import ServiceSettings


class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t


class FakeBrain:
    def __init__(self, replies=None, gate=None):
        self.calls, self.replies, self.gate = [], list(replies or []), gate
        self.frame_existed = None
    def ask(self, question, frame, conversation, cancel):
        self.calls.append((question, frame, conversation))
        if frame is not None: self.frame_existed = frame.exists()
        if self.gate: self.gate.wait(2)
        return self.replies.pop(0) if self.replies else BrainReply(True, 'Fine.', 'c1', '')


class FakeUsage:
    def __init__(self, allows=True): self.ok, self.stale = allows, 0
    def allows(self): return self.ok
    def mark_stale(self): self.stale += 1
    def gemini_min(self): return 80.0


class FakeCalendar:
    def __init__(self): self.calls = []
    def list_range(self, calendar_id, day, days, tz):
        self.calls.append((calendar_id, day, days, tz))
        return CalendarDay(True, calendar_id, 'Family', day.isoformat(), tz, 'now', [], '')


class FakeTTS:
    def __init__(self, block=None): self.spoken, self.block = [], block
    def speak(self, text, cancel):
        self.spoken.append(text)
        if self.block: self.block.wait(2)


class FakeHearing:
    def __init__(self): self.records = []
    def record(self, pcm, text, route): self.records.append((pcm, text, route))


class FakeHollie:
    def __init__(self, text): self.text, self.got, self.idled = text, [], 0
    @property
    def stt(self): return self
    def transcribe(self, pcm): return self.text
    def on_utterance(self, text, heard_at=None, transcribed_at=None, busy_at_wake=False, follow_up=False):
        self.got.append(text)
    def cancel_idle(self): self.idled += 1


class FakeFast:
    def __init__(self, decision=None, opinion='ask_big_brain', on_decide=None):
        self.decision, self.op, self.on_decide, self.asked, self.histories = decision, opinion, on_decide, [], []
    def decide(self, question, history=(), tools=None):
        self.asked.append(question)
        self.histories.append(list(history))
        self.tools = tools
        if self.on_decide: self.on_decide()
        return self.decision
    def opinion(self, question):
        return self.op


class FakeHA:
    def __init__(self, reply): self.reply, self.sent = reply, []
    def converse(self, text):
        self.sent.append(text)
        return self.reply


class FakeHouse:
    def __init__(self, ready=True, said='Turned off the Office Main Lights.', error=False):
        self.ready, self.said, self.error, self.acts = ready, said, error, []
    def tool(self): return {'type': 'function', 'function': {'name': 'control_home', 'parameters': {}}}
    def act(self, args, woken=True):
        from hollie_assistant.house import HouseError
        self.acts.append(args)
        self.woken = woken
        if self.error: raise HouseError('home_unavailable')
        return self.said


class FakeTurnLog:
    def __init__(self): self.lines = []
    def turn(self, **fields): self.lines.append(fields)


class DispatchTests(unittest.TestCase):
    def test_hearing_only_when_enabled(self):
        h, hearing = FakeHollie("what's the capital of france"), FakeHearing()
        dispatch_capture(h, b'\x01\x00', None)
        self.assertEqual(h.got, ["what's the capital of france"])
        dispatch_capture(h, b'\x01\x00', hearing)
        self.assertEqual(hearing.records, [(b'\x01\x00', "what's the capital of france", 'general')])
        self.assertEqual(len(h.got), 2)


class ServiceBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = ServiceSettings(home=Path(self.tmp.name), calendar_id='fam')
        self.s.work_dir.mkdir(parents=True)
        self.clock = Clock()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, brain=None, usage=None, camera=None, calendar='default', tts=None, settings=None, spawn=None, **kw):
        def good_camera(dest): dest.write_bytes(b'jpg'); return dest
        h = Hollie(settings or self.s, stt=None, tts=tts or FakeTTS(), brain=brain or FakeBrain(),
                   calendar=FakeCalendar() if calendar == 'default' else calendar,
                   camera=camera or good_camera, usage=usage or FakeUsage(), clock=self.clock,
                   spawn=spawn or (lambda fn: fn()), **kw)
        return h


class ServiceTests(ServiceBase):
    def test_general_uses_brain_and_follow_up(self):
        brain = FakeBrain([BrainReply(True, 'Canberra.', 'c1', ''), BrainReply(True, 'Yes.', 'c1', ''),
                           BrainReply(True, 'Ok.', 'c2', '')])
        h = self.make(brain)
        self.assertEqual(h.answer('what is the capital of Australia', Event()), 'Canberra.')
        self.clock.t = 20; h.answer('is it big', Event())
        self.clock.t = 60; h.answer('tell me a joke', Event())
        self.assertEqual([c[2] for c in brain.calls], [None, 'c1', None])

    def test_calendar_answers_locally_when_gemini_fails(self):
        brain, cal = FakeBrain([BrainReply(False, '', '', 'failed')]), FakeCalendar()
        h = self.make(brain, calendar=cal)
        text = h.answer('what are our plans tomorrow', Event())
        self.assertEqual(text, "There's nothing on the family calendar tomorrow.")
        self.assertEqual(cal.calls, [('fam', local_day(0, 'America/Los_Angeles'), 14, 'America/Los_Angeles')])
        self.assertEqual(len(brain.calls), 1)

    def test_calendar_unset(self):
        h = self.make(settings=ServiceSettings(home=Path(self.tmp.name)), calendar=None)
        self.assertEqual(h.answer("what's on the calendar", Event()), PHRASES['calendar_unset'])

    def test_vision_grabs_frame_then_deletes_it(self):
        brain = FakeBrain()
        h = self.make(brain)
        h.answer('what am I holding', Event())
        frame = brain.calls[0][1]
        self.assertEqual(frame.parent, self.s.work_dir)
        self.assertTrue(brain.frame_existed)
        self.assertFalse(frame.exists())

    def test_camera_failure(self):
        def bad(dest): raise CameraError('camera_unavailable')
        brain = FakeBrain()
        h = self.make(brain, camera=bad)
        self.assertEqual(h.answer('what do you see', Event()), PHRASES['camera'])
        self.assertEqual(brain.calls, [])

    def test_reserve_blocks_general_and_vision_not_calendar(self):
        h = self.make(usage=FakeUsage(allows=False))
        self.assertEqual(h.answer('tell me a joke', Event()), PHRASES['reserve'])
        self.assertEqual(h.answer('what do you see', Event()), PHRASES['reserve'])
        self.assertIn('family calendar', h.answer("what's on the calendar today", Event()))

    def test_brain_errors_map_to_phrases(self):
        for error, phrase in (('quota', 'quota'), ('auth', 'auth'), ('timeout', 'brain_down'),
                              ('empty', 'brain_down'), ('failed', 'brain_down')):
            with self.subTest(error=error):
                usage = FakeUsage()
                h = self.make(FakeBrain([BrainReply(False, '', '', error)]), usage=usage)
                self.assertEqual(h.answer('tell me a joke', Event()), PHRASES[phrase])
                self.assertEqual(h.status()['last_error'], error)
                self.assertEqual(usage.stale, 1)

    def test_empty_transcript(self):
        brain = FakeBrain()
        h = self.make(brain)
        self.assertEqual(h.answer('you', Event()), PHRASES['didnt_catch'])
        self.assertEqual(brain.calls, [])

    def test_status_and_stop_words(self):
        h = self.make()
        self.assertEqual(h.answer('are you there', Event()), PHRASES['status_ok'])
        self.assertEqual(h.answer('stop', Event()), '')

    def test_second_wake_while_busy(self):
        gate = Event()
        brain, tts = FakeBrain(gate=gate), FakeTTS()
        h = self.make(brain, tts=tts, spawn=lambda fn: Thread(target=fn, daemon=True).start())
        h.on_utterance('tell me a joke')
        for _ in range(100):
            if brain.calls: break
            time.sleep(0.01)
        self.assertTrue(h.busy)
        h.on_utterance('what time is it')
        self.assertEqual(len(brain.calls), 1)
        h.on_utterance('stop')
        gate.set()
        for _ in range(100):
            if not h.busy: break
            time.sleep(0.01)
        self.assertFalse(h.busy)
        self.assertEqual(tts.spoken, [])

    def test_wake_ignored_while_speaking(self):
        block = Event()
        brain, tts = FakeBrain(), FakeTTS(block=block)
        h = self.make(brain, tts=tts, spawn=lambda fn: Thread(target=fn, daemon=True).start())
        h.on_utterance('tell me a joke')
        for _ in range(100):
            if h.state == 'speaking': break
            time.sleep(0.01)
        self.assertEqual(h.state, 'speaking')
        cancel = h.current_cancel
        self.assertFalse(h.on_detection())
        self.assertFalse(cancel.is_set())
        h.on_utterance('tell me another')
        block.set()
        for _ in range(100):
            if not h.busy: break
            time.sleep(0.01)
        self.assertEqual(len(brain.calls), 1)

    def _spoken_once(self):
        h = self.make(tts=FakeTTS())
        self.clock.t = 100.0
        h._turn('tell me a joke', Event())
        return h

    def test_wake_ignored_inside_echo_tail(self):
        h = self._spoken_once()
        self.clock.t = 101.0
        self.assertFalse(h.hears_wake(self.clock()))
        self.assertFalse(h.on_detection())
        self.assertEqual(h.state, 'idle')

    def test_wake_heard_after_tail(self):
        h = self._spoken_once()
        self.clock.t = 102.0
        self.assertTrue(h.hears_wake(self.clock()))
        self.assertTrue(h.on_detection())
        self.assertEqual(h.state, 'listening')

    def test_detection_when_idle_collects(self):
        self.assertTrue(self.make().on_detection())

    def test_listen_request_file(self):
        h = self.make()
        self.assertFalse(h.check_listen_request())
        self.s.state_dir.mkdir(parents=True, exist_ok=True)
        self.s.listen_request.touch()
        self.assertTrue(h.check_listen_request())
        self.assertFalse(self.s.listen_request.exists())
        self.assertFalse(h.check_listen_request())

    def test_listen_cli_touches_request(self):
        from hollie_assistant.service import main
        cfg = Path(self.tmp.name)/'config.json'
        cfg.write_text(json.dumps({'home': self.tmp.name}))
        main(['listen', '--config', str(cfg)])
        self.assertTrue(self.s.listen_request.exists())

    def test_stop_request_file(self):
        h = self.make()
        h.current_cancel = Event()
        self.s.state_dir.mkdir(parents=True, exist_ok=True)
        self.s.stop_request.touch()
        h.check_stop_request()
        self.assertTrue(h.current_cancel.is_set())
        self.assertFalse(self.s.stop_request.exists())

    def test_status_dict_and_file(self):
        h = self.make()
        h.answer('tell me a joke', Event())
        st = h.status()
        self.assertEqual(set(st), {'state', 'updated_at', 'last_route', 'last_error', 'usage_min_percent'})
        h.write_status()
        written = self.s.status_file.read_text()
        self.assertEqual(json.loads(written)['last_route'], 'general')
        self.assertNotIn('joke', written)


class RunForeverStartTests(unittest.TestCase):
    def test_starts_with_hearing_log_on(self):
        import logging, types
        import hollie_assistant.service as svc

        class Stop(Exception): pass
        class Mic:
            def __init__(self, *a, **k): pass
            def chunks(self): raise Stop()
        saved = svc.MicStream, svc.build, svc.signal.signal
        svc.MicStream, svc.build = Mic, lambda s: types.SimpleNamespace(set_state=lambda st: None)
        svc.signal.signal = lambda *a: None
        with tempfile.TemporaryDirectory() as t:
            try:
                with self.assertRaises(Stop):
                    svc.run_forever(ServiceSettings(home=Path(t), debug_hearing=True))
                text = (Path(t)/'state/hollie.log').read_text()
                self.assertIn('hearing_log=on', text)
                self.assertIn('vad=loudness', text)  # no model in the temp home → loudness fallback
            finally:
                svc.MicStream, svc.build, svc.signal.signal = saved
                for h in list(svc.log.handlers): svc.log.removeHandler(h); h.close()


class FastBrainServiceTests(ServiceBase):
    def test_fast_answer_skips_agy(self):
        brain = FakeBrain()
        h = self.make(brain, fast=FakeFast(Decision('answer', 'Canberra.')))
        self.assertEqual(h.answer("what's the capital of australia", Event()), 'Canberra.')
        self.assertEqual(brain.calls, [])
        self.assertEqual(h.last_brain, 'fast')

    def test_handoff_speaks_bridge_then_agy(self):
        brain, tts = FakeBrain(), FakeTTS()
        h = self.make(brain, tts=tts, fast=FakeFast(Decision('handoff', '', 'ask_big_brain')))
        self.assertEqual(h.answer("what's the weather tomorrow", Event()), 'Fine.')
        self.assertEqual(tts.spoken, ["Let me check that with Gemini."])
        self.assertEqual(len(brain.calls), 1)
        self.assertEqual(h.last_brain, 'agy')

    def test_chinese_bridge(self):
        tts = FakeTTS()
        h = self.make(tts=tts, fast=FakeFast(Decision('handoff')))
        h.answer('中国的首都是哪里', Event())
        self.assertEqual(tts.spoken[0], "我问一下Gemini。")

    def test_unavailable_falls_back_without_bridge(self):
        brain, tts = FakeBrain(), FakeTTS()
        h = self.make(brain, tts=tts, fast=FakeFast(Decision('unavailable')))
        self.assertEqual(h.answer('tell me a joke', Event()), 'Fine.')
        self.assertEqual(tts.spoken, [])
        self.assertEqual(len(brain.calls), 1)

    def test_fast_answer_is_speakable(self):
        long_md = '# Title\n' + '**Bold** words here. ' * 45
        h = self.make(fast=FakeFast(Decision('answer', long_md)))
        out = h.answer('tell me about it', Event())
        self.assertLessEqual(len(out), 400)
        self.assertNotIn('*', out)
        self.assertNotIn('#', out)

    def test_cancel_during_fast_brain(self):
        cancel, brain, tts = Event(), FakeBrain(), FakeTTS()
        h = self.make(brain, tts=tts, fast=FakeFast(Decision('handoff'), on_decide=cancel.set))
        self.assertEqual(h.answer('tell me a joke', cancel), '')
        self.assertEqual(brain.calls, [])
        self.assertEqual(tts.spoken, [])

    def test_calendar_route_records_shadow_opinion(self):
        cal, log = FakeCalendar(), FakeTurnLog()
        h = self.make(calendar=cal, fast=FakeFast(opinion='get_calendar'), turn_log=log)
        h.answer("what's on the calendar today", Event())
        self.assertEqual(len(cal.calls), 1)
        self.assertIn({'text': "what's on the calendar today", 'route': 'calendar', 'shadow': 'get_calendar'},
                      [{k: l[k] for k in ('text', 'route', 'shadow')} for l in log.lines if 'shadow' in l])

    def test_turn_writes_one_line_with_timings(self):
        log = FakeTurnLog()
        h = self.make(fast=FakeFast(Decision('answer', 'Canberra.')), turn_log=log)
        self.clock.t = 10.0
        h._turn("what's the capital of australia", Event(), heard_at=9.0)
        line = log.lines[-1]
        self.assertEqual((line['route'], line['brain'], line['answer']), ('general', 'fast', 'Canberra.'))
        self.assertEqual(line['answer_s'], 1.0)
        self.assertIsNone(line['bridge_s'])

    def test_slow_speaks_bridge(self):
        brain, tts = FakeBrain(), FakeTTS()
        h = self.make(brain, tts=tts, fast=FakeFast(Decision('slow')))
        h.answer('tell me a joke', Event())
        self.assertEqual(tts.spoken, ["Let me check that with Gemini."])
        self.assertEqual(len(brain.calls), 1)

    def test_bridge_names_the_big_brain(self):
        tts = FakeTTS()
        s = ServiceSettings(home=Path(self.tmp.name), calendar_id='fam', big_brain_name='Claude')
        h = self.make(tts=tts, settings=s, fast=FakeFast(Decision('handoff')))
        h.answer('tell me a joke', Event())
        self.assertEqual(tts.spoken, ['Let me check that with Claude.'])

    def test_timer_is_local_and_announces(self):
        brain, tts = FakeBrain(), FakeTTS()
        fast = FakeFast(Decision('answer', 'should not be used'))
        h = self.make(brain, tts=tts, fast=fast)
        self.assertEqual(h.answer('Set a timer for 1 minute.', Event()), 'Timer set for 1 minute.')
        self.assertEqual((brain.calls, fast.asked), ([], []))
        self.assertEqual(h.last_brain, 'local')
        self.clock.t += 61
        h.timer.wall = lambda: 10**10
        h.check_timers()
        self.assertEqual(tts.spoken, ['Your 1 minute timer is done.'])
        self.assertFalse(h.busy)
        self.assertEqual(h.state, 'idle')

    def test_timer_announcement_is_a_stoppable_turn(self):
        block = Event()
        tts = FakeTTS(block=block)
        h = self.make(tts=tts, spawn=lambda fn: Thread(target=fn, daemon=True).start())
        h.answer('set a timer for 1 minute', Event())
        h.timer.wall = lambda: 10**10
        h.check_timers()
        for _ in range(100):
            if h.state == 'speaking': break
            time.sleep(0.01)
        self.assertTrue(h.busy)
        self.assertEqual(h.state, 'speaking')
        h.settings.state_dir.mkdir(parents=True, exist_ok=True)
        h.settings.stop_request.touch()
        h.check_stop_request()
        self.assertTrue(h.current_cancel.is_set())
        block.set()
        for _ in range(200):  # let the announcement thread finish writing status before the temp dir goes
            if not h.busy and h.state == 'idle': break
            time.sleep(0.01)

    def test_timer_waits_while_hollie_is_listening(self):
        tts = FakeTTS()
        h = self.make(tts=tts)
        h.answer('set a timer for 1 minute', Event())
        self.clock.t += 61
        h.timer.wall = lambda: 10**10
        h.state = 'listening'
        h.check_timers()
        self.assertEqual(tts.spoken, [])
        h.state = 'idle'
        h.check_timers()
        self.assertEqual(tts.spoken, ['Your 1 minute timer is done.'])

    def test_calendar_questions_go_to_gemini_with_the_events(self):
        class RangeCalendar:
            def __init__(self): self.calls = []
            def list_range(self, calendar_id, start, days, tz):
                from hollie_assistant.calendar import CalendarDay
                self.calls.append((calendar_id, start, days, tz))
                ev = [{'summary': 'Soccer', 'start': '2026-11-21T15:00:00-08:00', 'end': '2026-11-21T16:00:00-08:00',
                       'all_day': False, 'location': ''}]
                return CalendarDay(True, calendar_id, 'Family', start.isoformat(), tz, 'now', ev, '')
        brain, tts, cal = FakeBrain(), FakeTTS(), RangeCalendar()
        h = self.make(brain, tts=tts, calendar=cal, fast=FakeFast(Decision('handoff', '', 'get_calendar')))
        self.assertEqual(h.answer('Are we busy on Saturday?', Event()), 'Fine.')
        self.assertEqual(cal.calls[0][2], 14)
        question = brain.calls[0][0]
        self.assertIn('Sat 2026-11-21 3 PM to 4 PM: Soccer', question)
        self.assertIn('Are we busy on Saturday?', question)
        self.assertEqual(tts.spoken, ['Let me check that with Gemini.'])

    def test_calendar_bridge_starts_before_the_usage_check_and_the_read(self):
        """`agy -p /usage` can take seconds when stale; the house should already be hearing the bridge."""
        seen, box = {}, {}
        class SlowUsage(FakeUsage):
            def allows(inner):
                seen.setdefault('usage', box['h'].bridge_at is not None)
                return True
        class Cal(FakeCalendar):
            def list_range(inner, *a):
                seen.setdefault('read', box['h'].bridge_at is not None)
                return super().list_range(*a)
        tts = FakeTTS()
        box['h'] = h = self.make(FakeBrain(), tts=tts, usage=SlowUsage(), calendar=Cal())
        self.assertEqual(h.answer("what's on the family calendar this weekend", Event()), 'Fine.')
        self.assertEqual(seen, {'usage': True, 'read': True})
        self.assertEqual(tts.spoken, ['Let me check that with Gemini.'])

    def test_follow_up_window_opens_after_an_answer(self):
        h = self.make()
        self.clock.t = 100.0
        h.on_utterance('tell me a joke')  # answered and spoken at t=100
        self.assertEqual(h.follow_up_open(101.0), 0)  # still inside the echo tail
        remaining = h.follow_up_open(102.0)
        self.assertAlmostEqual(remaining, 13.0)
        self.assertEqual(h.state, 'listening')
        self.assertEqual(h.follow_up_open(103.0), 0)  # one capture per window

    def test_follow_up_window_closes_after_15_seconds(self):
        h = self.make()
        self.clock.t = 100.0
        h.on_utterance('tell me a joke')
        self.assertEqual(h.follow_up_open(115.5), 0)
        self.assertEqual(h.state, 'idle')

    def test_no_follow_up_window_when_the_answer_was_stopped(self):
        stop = Event(); stop.set()
        h = self.make()
        self.clock.t = 100.0
        h.busy, h.current_cancel = False, None
        h._turn('tell me a joke', stop)
        self.assertEqual(h.follow_up_open(102.0), 0)

    def test_follow_up_window_can_be_turned_off(self):
        h = self.make(settings=ServiceSettings(home=Path(self.tmp.name), follow_up_listen_s=0))
        self.clock.t = 100.0
        h.on_utterance('tell me a joke')
        self.assertEqual(h.follow_up_open(102.0), 0)

    def test_follow_up_capture_of_noise_stays_silent(self):
        h = FakeHollie('')
        dispatch_capture(h, b'\x01\x00', None, follow_up=True)
        self.assertEqual((h.got, h.idled), ([], 1))

    def test_fast_brain_hears_the_recent_conversation(self):
        fast = FakeFast(Decision('answer', 'Leonardo da Vinci.'))
        h = self.make(fast=fast)
        h.on_utterance('who painted the mona lisa')
        self.clock.t = 10.0
        h.on_utterance('when did he die')
        self.assertEqual(fast.histories, [[], [('who painted the mona lisa', 'Leonardo da Vinci.')]])

    def test_conversation_is_forgotten_after_the_follow_up_time(self):
        fast = FakeFast(Decision('answer', 'Canberra.'))
        h = self.make(fast=fast)
        h.on_utterance('capital of australia')
        self.clock.t = self.s.follow_up_s + 1.0
        h.on_utterance('and new zealand')
        self.assertEqual(fast.histories[1], [])

    def test_only_the_last_three_exchanges_are_kept(self):
        fast = FakeFast(Decision('answer', 'ok'))
        h = self.make(fast=fast)
        for i in range(5):
            self.clock.t = float(i)
            h.on_utterance(f'question {i}')
        self.assertEqual([q for q, a in fast.histories[4]], ['question 1', 'question 2', 'question 3'])

    def test_gemini_gets_earlier_exchanges_on_a_follow_up(self):
        brain = FakeBrain()
        fast = FakeFast(Decision('answer', "It's sunny and 68."))
        h = self.make(brain, fast=fast)
        h.on_utterance("what's the weather like")
        fast.decision = Decision('handoff', '', 'ask_big_brain')
        self.clock.t = 5.0
        h.on_utterance('how about tomorrow')
        question = brain.calls[0][0]
        self.assertIn("what's the weather like", question)
        self.assertIn("It's sunny and 68.", question)
        self.assertTrue(question.endswith('how about tomorrow'))

    def test_look_from_the_fast_brain_takes_a_photo_for_gemini(self):
        brain, tts = FakeBrain(), FakeTTS()
        h = self.make(brain, tts=tts, fast=FakeFast(Decision('handoff', '', 'look')))
        self.assertEqual(h.answer('who just came into the room', Event()), 'Fine.')
        self.assertIsNotNone(brain.calls[0][1])  # a camera frame went with the question
        self.assertEqual(h.last_route, 'vision')
        self.assertEqual(tts.spoken, ['Let me check that with Gemini.'])

    def test_a_fresh_question_after_a_gap_does_not_bring_back_old_ones(self):
        fast = FakeFast(Decision('answer', 'ok'))
        h = self.make(fast=fast)
        h.on_utterance('old question')
        self.clock.t = 600.0
        h.on_utterance('new question')
        self.clock.t = 610.0
        h.on_utterance('follow up')
        self.assertEqual([q for q, a in fast.histories[2]], ['new question'])

    def test_errors_and_empty_turns_are_not_remembered(self):
        fast = FakeFast(Decision('handoff', '', 'ask_big_brain'))
        h = self.make(FakeBrain([BrainReply(False, '', '', 'failed')]), fast=fast)
        h.on_utterance('tell me the news')       # spoken: "I can't reach my brain" style error
        h.on_utterance('')                       # spoken: "Sorry, I didn't catch that."
        self.assertEqual(h.recent(), [])

    def test_follow_up_turns_never_take_a_photo(self):
        brain = FakeBrain()
        h = self.make(brain, fast=FakeFast(Decision('handoff', '', 'look')))
        h.on_utterance("who's that at the door", follow_up=True)
        self.assertIsNone(brain.calls[0][1])
        self.assertNotEqual(h.last_route, 'vision')

    def test_record_only_mode_keeps_the_capture_and_answers_nothing(self):
        class Rec(FakeHollie):
            def record_only(self): return True
        h, kept = Rec('Hey Hollie'), []
        class Hearing:
            def record(self, pcm, text, kind): kept.append(text)
        dispatch_capture(h, b'\x01\x00', Hearing())
        self.assertEqual((kept, h.got, h.idled), (['Hey Hollie'], [], 1))

    def test_record_only_is_a_file_in_the_state_folder(self):
        h = self.make()
        self.assertFalse(h.record_only())
        self.s.state_dir.mkdir(parents=True, exist_ok=True)
        (self.s.state_dir/'record-only').touch()
        self.assertTrue(h.record_only())

    def test_follow_up_hallucinations_stay_silent(self):
        for heard in ('Thank you.', 'Thanks for watching!', 'thank you for watching'):
            with self.subTest(heard=heard):
                h = FakeHollie(heard)
                dispatch_capture(h, b'\x01\x00', None, follow_up=True)
                self.assertEqual((h.got, h.idled), ([], 1))

    def test_thank_you_after_a_wake_word_is_still_answered(self):
        h = FakeHollie('Thank you.')
        dispatch_capture(h, b'\x01\x00', None)
        self.assertEqual(h.got, ['Thank you.'])

    def test_house_commands_go_to_home_assistant(self):
        ha = FakeHA((True, 'Turned off the light'))
        h = self.make(fast=FakeFast(Decision('handoff', '', 'control_home')), ha=ha)
        self.assertEqual(h.answer('turn off the kitchen lights', Event()), 'Turned off the light')
        self.assertEqual(ha.sent, ['turn off the kitchen lights'])
        self.assertEqual((h.last_route, h.last_brain), ('home', 'home_assistant'))

    def test_her_name_and_lead_ins_are_not_sent_to_home_assistant(self):
        for said, sent in (('Hey Hollie, turn on the kitchen lights.', 'turn on the kitchen lights.'),
                           ('Hey Holly, your kitchen lights on.', 'your kitchen lights on.'),
                           ('All right, is the kitchen light on?', 'is the kitchen light on?'),
                           ('Okay Hollie please dim the office lights', 'dim the office lights'),
                           ('all lights off', 'all lights off')):
            with self.subTest(said=said):
                ha = FakeHA((True, 'ok'))
                self.make(fast=FakeFast(Decision('handoff', '', 'control_home')), ha=ha).answer(said, Event())
                self.assertEqual(ha.sent, [sent])

    def test_house_actions_from_the_fast_brain_go_to_the_house(self):
        house = FakeHouse()
        fast = FakeFast(Decision('handoff', '', 'control_home', {'action': 'turn_off', 'devices': ['Office Main Lights']}))
        h = self.make(fast=fast, house=house, ha=FakeHA((True, 'unused')))
        self.assertEqual(h.answer('turn off the office light', Event()), 'Turned off the Office Main Lights.')
        self.assertEqual(house.acts, [{'action': 'turn_off', 'devices': ['Office Main Lights']}])
        self.assertIn(house.tool(), fast.tools)  # the fast brain saw the live device list
        self.assertEqual((h.last_route, h.last_brain), ('home', 'house'))

    def test_house_turns_are_remembered_as_tool_calls(self):
        args = {'action': 'turn_on', 'devices': ['Office Main Lights']}
        fast = FakeFast(Decision('handoff', '', 'control_home', args))
        h = self.make(fast=fast, house=FakeHouse(said='Turned on the Office Main Lights.'))
        h.on_utterance('turn on the office light')
        h.on_utterance('and the kitchen too')
        self.assertEqual(fast.histories[1], [('turn on the office light', 'Turned on the Office Main Lights.',
                                              'control_home', args)])

    def test_never_falls_back_to_the_built_in_assistant_when_the_house_is_set_up(self):
        # the built-in assistant can reach whatever HA exposes (the garage, camera switches); the word list can't catch
        # every phrasing ("the garages", "driveway cam"), so with house control set up it is never used
        for house in (FakeHouse(), FakeHouse(ready=False)):
            with self.subTest(ready=house.ready):
                ha = FakeHA((True, 'Opened the garage'))
                h = self.make(fast=FakeFast(Decision('handoff', '', 'control_home')), house=house, ha=ha)
                said = h.answer('turn off the driveway', Event())  # a camera's name, no blocked word in it
                self.assertEqual(ha.sent, [])
                self.assertIn(said, (PHRASES['home_unclear'], PHRASES['home_loading']))

    def test_house_not_loaded_uses_the_static_tools(self):
        fast = FakeFast(Decision('answer', 'Hi.'))
        self.make(fast=fast, house=FakeHouse(ready=False)).answer('hello', Event())
        self.assertIsNone(fast.tools)

    def test_house_unreachable(self):
        fast = FakeFast(Decision('handoff', '', 'control_home', {'action': 'turn_on', 'devices': ['X']}))
        h = self.make(fast=fast, house=FakeHouse(error=True))
        self.assertEqual(h.answer('lights on', Event()), PHRASES['home_down'])
        self.assertEqual(h.last_error, 'home_unavailable')

    def test_blocked_words_are_refused_even_with_arguments(self):
        house = FakeHouse()
        fast = FakeFast(Decision('handoff', '', 'control_home', {'action': 'turn_on', 'devices': ['Hallway Main Lights']}))
        h = self.make(fast=fast, house=house)
        self.assertEqual(h.answer('open the garage and turn on the hallway lights', Event()), PHRASES['home_blocked'])
        self.assertEqual(house.acts, [])

    def test_follow_up_house_turns_tell_the_house_no_wake_word_was_said(self):
        house = FakeHouse()
        fast = FakeFast(Decision('handoff', '', 'control_home', {'action': 'start'}))
        h = self.make(fast=fast, house=house)
        h.on_utterance('start it', follow_up=True)
        self.assertFalse(house.woken)

    def test_a_fast_answer_that_claims_a_house_action_is_not_spoken(self):
        for claim in ('Turned on the Kitchen Main Lights.', "Okay, I've switched off the lights!", 'Done, the vacuum is cleaning the kitchen.',
                      'Sure, turning off the hallway lights now.'):
            with self.subTest(claim=claim):
                h = self.make(fast=FakeFast(Decision('answer', claim)), house=FakeHouse())
                self.assertEqual(h.answer('and the kitchen too', Event()), PHRASES['home_unclear'])

    def test_ordinary_answers_that_mention_lights_are_spoken(self):
        h = self.make(fast=FakeFast(Decision('answer', 'Lights were invented long before the bulb.')), house=FakeHouse())
        self.assertEqual(h.answer('tell me about lights', Event()), 'Lights were invented long before the bulb.')

    def test_garage_alarms_locks_and_cameras_are_never_sent(self):
        for text in ('open the garage door', 'disarm the alarm', 'unlock the front door', 'turn off the side door camera',
                     'turn off security', 'preheat the oven'):
            with self.subTest(text=text):
                ha = FakeHA((True, 'done'))
                h = self.make(fast=FakeFast(Decision('handoff', '', 'control_home')), ha=ha)
                self.assertEqual(h.answer(text, Event()), PHRASES['home_blocked'])
                self.assertEqual(ha.sent, [])

    def test_house_control_not_set_up(self):
        h = self.make(fast=FakeFast(Decision('handoff', '', 'control_home')))
        self.assertEqual(h.answer('lights on', Event()), PHRASES['home_unset'])

    def test_house_controls_unreachable(self):
        h = self.make(fast=FakeFast(Decision('handoff', '', 'control_home')), ha=FakeHA((False, '')))
        self.assertEqual(h.answer('lights on', Event()), PHRASES['home_down'])
        self.assertEqual(h.last_error, 'home_unavailable')

    def test_home_assistant_not_understanding_is_spoken(self):
        h = self.make(fast=FakeFast(Decision('handoff', '', 'control_home')),
                      ha=FakeHA((False, 'Sorry, I am not aware of any device called porch')))
        self.assertEqual(h.answer('turn on the porch light', Event()), 'Sorry, I am not aware of any device called porch')

    def test_calendar_read_failure_is_never_an_empty_calendar(self):
        class Broken:
            def list_range(self, calendar_id, start, days, tz):
                from hollie_assistant.calendar import CalendarDay
                return CalendarDay(False, calendar_id, 'Family', start.isoformat(), tz, 'now', [], 'calendar_unavailable')
        brain = FakeBrain()
        h = self.make(brain, calendar=Broken())
        self.assertEqual(h.answer("what's on the calendar today", Event()), "I couldn't reach the family calendar just now.")
        self.assertEqual(brain.calls, [])

    def test_stop_said_anywhere_cancels_a_busy_turn(self):
        h = self.make()
        h.busy, h.current_cancel = True, Event()
        h.on_utterance('No, stop!')
        self.assertTrue(h.current_cancel.is_set())

    def test_capture_that_began_while_busy_never_becomes_a_question(self):
        brain = FakeBrain()
        h = self.make(brain)
        h.on_utterance('the capital of australia is canberra', busy_at_wake=True)
        self.assertEqual(brain.calls, [])
        self.assertFalse(h.busy)

    def test_empty_early_only_capture_stays_silent(self):
        from hollie_assistant.service import dispatch_capture
        class H(FakeHollie):
            def __init__(self): super().__init__('')
        h = H()
        dispatch_capture(h, b'\x01\x00', None, early_only=True)
        self.assertEqual((h.got, h.idled), ([], 1))

    def test_calendar_prompt_forbids_web_search(self):
        class RangeCalendar:
            def list_range(self, calendar_id, start, days, tz):
                from hollie_assistant.calendar import CalendarDay
                return CalendarDay(True, calendar_id, 'Family', start.isoformat(), tz, 'now', [], '')
        brain = FakeBrain()
        h = self.make(brain, calendar=RangeCalendar())
        h.answer("what's on the calendar today", Event())
        self.assertIn('Do not search the web', brain.calls[0][0])
        import re
        self.assertRegex(brain.calls[0][0], r'it is now \d{1,2}(:\d\d)? (AM|PM)|it is now (noon|midnight)')

    def test_turn_logs_stage_timings(self):
        log = FakeTurnLog()
        tts = FakeTTS()
        tts.last_first_audio_s = 0.5
        h = self.make(tts=tts, fast=FakeFast(Decision('answer', 'Canberra.')), turn_log=log)
        self.clock.t = 10.0
        h._turn("what's the capital of australia", Event(), heard_at=8.5, transcribed_at=9.5)
        line = log.lines[-1]
        self.assertEqual((line['stt_s'], line['brain_s'], line['voice_s'], line['first_sound_s']), (1.0, 0.5, 0.5, 2.0))


class OnDayTests(unittest.TestCase):
    def test_on_day(self):
        from datetime import date
        from hollie_assistant.service import _on_day
        tz = 'America/Los_Angeles'
        trip = {'all_day': True, 'start': '2026-11-16', 'end': '2026-11-21'}
        self.assertTrue(_on_day(trip, date(2026, 11, 20), tz))
        self.assertFalse(_on_day(trip, date(2026, 11, 21), tz))
        overnight = {'all_day': False, 'start': '2026-11-20T22:00:00-08:00', 'end': '2026-11-21T02:00:00-08:00'}
        self.assertTrue(_on_day(overnight, date(2026, 11, 21), tz))
        self.assertFalse(_on_day(overnight, date(2026, 11, 19), tz))
        utc = {'all_day': False, 'start': '2026-11-21T07:30:00Z', 'end': '2026-11-21T08:30:00Z'}  # 11:30 PM PST on the 20th
        self.assertTrue(_on_day(utc, date(2026, 11, 20), tz))
