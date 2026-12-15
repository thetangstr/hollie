import unittest

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, FunctionCallInProgressFrame,
                                   FunctionCallResultFrame, InputAudioRawFrame,
                                   InterruptionFrame, OutputAudioRawFrame, UserStartedSpeakingFrame,
                                   UserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.tests.utils import SleepFrame, run_test

from hollie_pipecat.wake_gate import WakeGate

CHUNK_S = 0.02
CHUNK = b'\x00\x00' * int(16000 * CHUNK_S)


class Script:
    """Test time: each frame carries `t`; the Stamper sets the clock to it just before the gate sees the frame."""

    def __init__(self, wake_at=()):
        self.now, self.wake_at = 0.0, list(wake_at)

    def clock(self):
        return self.now

    def detect(self, chunk):
        return any(abs(self.now - w) < CHUNK_S / 2 for w in self.wake_at)


class Stamper(FrameProcessor):
    def __init__(self, script):
        super().__init__()
        self.script = script

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if hasattr(frame, 't'):
            self.script.now = frame.t
        await self.push_frame(frame, direction)


def at(frame, t):
    frame.t = t
    return frame


def audio(n, start=0.0):
    return [at(InputAudioRawFrame(audio=CHUNK, sample_rate=16000, num_channels=1), round(start + i * CHUNK_S, 6))
            for i in range(n)]


LOUD = b'\x10\x10' * int(16000 * CHUNK_S)


def loud(n, start):
    return [at(InputAudioRawFrame(audio=LOUD, sample_rate=16000, num_channels=1), round(start + i * CHUNK_S, 6))
            for i in range(n)]


def heard(frames):
    """Times of the audio that came through as it was (held audio comes through as silence)."""
    return sorted(f.t for f in frames if isinstance(f, InputAudioRawFrame) and f.audio == LOUD)


class Call(FrameProcessor):
    """Runs frame.call(), in step with the stream (the "said to me?" gate calling WakeGate.hold())."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if hasattr(frame, 'call'):
            frame.call()
        await self.push_frame(frame, direction)


def calling(frame, call):
    frame.call = call
    return frame


def setup(script, state='idle', **kw):
    script.chimes = []
    gate = WakeGate(script.detect, clock=script.clock, on_wake=lambda: script.chimes.append(script.now), **kw)
    gate.state = state
    return gate, Pipeline([Stamper(script), gate])


async def send(p, frames):
    """One frame at a time, so the Stamper's clock and the gate agree on when each frame happened."""
    paced = [x for f in frames for x in (f, SleepFrame(sleep=0.01))]
    return await run_test(p, frames_to_send=paced)


def times(frames):
    return sorted(f.t for f in frames if isinstance(f, InputAudioRawFrame))


class WakeGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_deliberate_ninety_second_question_is_not_silenced(self):
        from hollie_assistant.service_config import ServiceSettings
        from hollie_pipecat.settings import PipecatSettings
        s = Script()
        gate, p = setup(s, 'listening', turn_cap_s=PipecatSettings(base=ServiceSettings()).turn_cap_s)
        down, _ = await send(p, [at(UserStartedSpeakingFrame(), 1), *loud(1, 46), *loud(1, 91)])
        self.assertEqual(heard(down), [46, 91])

    async def test_clarification_keeps_unwoken_tool_authority(self):
        s = Script()
        gate, p = setup(s, 'follow_up')
        gate.follow_up = True
        gate.expect_reply(follow_up=True)
        await send(p, [at(BotStartedSpeakingFrame(), 0), at(BotStoppedSpeakingFrame(), 1)])
        self.assertTrue(gate.follow_up)

    async def test_new_wake_replaces_pending_clarification_authority(self):
        s = Script(wake_at=[1.5])
        gate, p = setup(s, 'follow_up')
        gate.expect_reply(follow_up=True)
        await send(p, [at(BotStartedSpeakingFrame(), 1), *loud(1, 1.5),
                       at(BotStoppedSpeakingFrame(), 2)])
        self.assertFalse(gate.follow_up)

    async def test_new_wake_cancels_pending_answers_even_when_not_speaking(self):
        for state in ('idle', 'listening', 'follow_up'):
            s = Script(wake_at=[0.04])
            gate, p = setup(s, state)
            down, _ = await send(p, audio(5))
            self.assertTrue(any(isinstance(f, InterruptionFrame) for f in down), state)

    async def test_idle_drops_audio(self):
        s = Script()
        gate, p = setup(s)
        down, _ = await send(p, audio(50))
        self.assertEqual(times(down), [])

    async def test_wake_passes_pre_roll_and_speech(self):
        s = Script(wake_at=[1.0])
        gate, p = setup(s, pre_roll_s=0.5)
        down, _ = await send(p, audio(100))  # 0.00 .. 1.98 s
        passed = times(down)
        self.assertAlmostEqual(passed[0], 0.52, places=2)  # the 0.5 s before (and including) the wake chunk
        self.assertAlmostEqual(passed[-1], 1.98, places=2)
        self.assertEqual(s.chimes, [1.0])  # the chime plays outside the pipeline: it isn't Hollie speaking
        self.assertFalse([f for f in down if isinstance(f, OutputAudioRawFrame)])
        self.assertEqual(gate.state, 'listening')
        self.assertFalse(gate.follow_up)

    async def test_woken_with_nothing_said_goes_back_to_idle(self):  # a false wake must not leave her listening
        s = Script(wake_at=[1.0])
        gate, p = setup(s, listen_s=8.0)
        down, _ = await send(p, audio(500))  # 0 .. 9.98 s
        self.assertAlmostEqual(times(down)[-1], 9.0, places=1)
        self.assertEqual(gate.state, 'idle')

    async def test_woken_stays_listening_while_the_question_is_answered(self):
        s = Script(wake_at=[1.0])
        gate, p = setup(s, listen_s=8.0)
        await send(p, audio(100) + [at(UserStartedSpeakingFrame(), 2.0)] + audio(450, 2.0)
                   + [at(UserStoppedSpeakingFrame(), 11.0)] + audio(100, 11.0))  # a 9 s question, then 2 s of thinking
        self.assertEqual(gate.state, 'listening')

    async def test_room_speech_while_she_thinks_is_not_heard(self):  # seen live: it cancelled her answer
        s = Script()
        gate, p = setup(s, state='listening', hold_s=8.0)
        gate.listen_ends = 100.0
        p = Pipeline([Stamper(s), Call(), gate])
        frames = loud(50, 0.0)                                             # her question: heard
        frames[-1] = calling(frames[-1], gate.hold)                         # ... accepted at 0.98 s
        frames += loud(50, 1.0)                                             # the room talks while she thinks
        frames += [at(BotStartedSpeakingFrame(), 2.0)] + loud(50, 2.0)      # she speaks: "stop" must get through
        down, _ = await send(p, frames)
        got = heard(down)
        self.assertEqual(len([t for t in got if t < 0.98]), 49)
        self.assertEqual([t for t in got if 0.98 <= t < 2.0], [])  # from the moment it was accepted
        self.assertEqual(len([t for t in got if t >= 2.0]), 50)
        self.assertEqual(len([f for f in down if isinstance(f, InputAudioRawFrame)]), 150)  # silence, not a gap

    async def test_hold_ends_by_itself(self):  # no answer came: she must not stay deaf
        s = Script()
        gate, p = setup(s, state='follow_up', hold_s=2.0)
        gate.window_ends = 100.0
        gate.hold()
        down, _ = await send(p, loud(150, 0.0))
        self.assertAlmostEqual(heard(down)[0], 2.0, places=1)

    async def test_held_while_a_slow_tool_runs(self):  # the bridge line ends, Gemini is still working
        s = Script()
        gate, p = setup(s, state='follow_up', hold_s=1.0, follow_up_s=30.0)
        gate.window_ends = 100.0
        frames = ([at(FunctionCallInProgressFrame(function_name='ask_big_brain', tool_call_id='c1', arguments={}), 0.0)]
                  + loud(150, 0.0)
                  + [at(FunctionCallResultFrame(function_name='ask_big_brain', tool_call_id='c1', arguments={},
                                                result='x'), 3.0),
                     at(BotStartedSpeakingFrame(), 3.5), at(BotStoppedSpeakingFrame(), 4.0)] + loud(50, 4.0))
        down, _ = await send(p, frames)
        self.assertAlmostEqual(heard(down)[0], 4.0, places=1)

    async def test_wake_word_ends_the_hold(self):
        s = Script(wake_at=[1.0])
        gate, p = setup(s, state='listening', hold_s=8.0)
        gate.listen_ends = 100.0
        gate.hold()
        down, _ = await send(p, loud(100, 0.0))
        self.assertAlmostEqual(heard(down)[0], 1.0, places=1)

    async def test_follow_up_opens_after_bot_stops(self):
        s = Script()
        gate, p = setup(s, 'listening', follow_up_s=15.0, echo_tail_s=1.5)
        frames = (audio(1) + [at(BotStartedSpeakingFrame(), 2.0)] + audio(2, start=10.0)
                  + [at(BotStoppedSpeakingFrame(), 22.0)] + audio(5, start=38.40) + audio(5, start=38.60))
        down, _ = await send(p, frames)
        self.assertEqual(times(down), [0.0, 10.0, 10.02, 38.40, 38.42, 38.44, 38.46, 38.48])  # window ends 38.5
        self.assertEqual(gate.state, 'idle')

    async def test_window_stays_open_while_user_speaks(self):
        s = Script()
        gate, p = setup(s, 'speaking', follow_up_s=15.0, echo_tail_s=1.5)
        frames = ([at(BotStoppedSpeakingFrame(), 0.0), at(UserStartedSpeakingFrame(), 16.0)] + audio(3, start=17.0)
                  + [at(UserStoppedSpeakingFrame(), 18.0)] + audio(1, start=18.1))
        down, _ = await send(p, frames)
        self.assertEqual(times(down), [17.0, 17.02, 17.04])
        self.assertEqual(gate.state, 'idle')

    async def test_turn_in_window_is_follow_up(self):
        s = Script()
        gate, p = setup(s, 'speaking')
        frames = [at(BotStoppedSpeakingFrame(), 0.0)] + audio(3, start=1.0) + [at(UserStartedSpeakingFrame(), 1.1)]
        await send(p, frames)
        self.assertTrue(gate.follow_up)

    async def test_no_follow_up_window_when_zero(self):
        s = Script()
        gate, p = setup(s, 'listening', follow_up_s=0)
        down, _ = await send(p, [at(BotStoppedSpeakingFrame(), 0.0)] + audio(3, start=0.1))
        self.assertEqual(times(down), [])

    async def test_wake_while_speaking_interrupts(self):
        s = Script(wake_at=[0.04])
        gate, p = setup(s, 'speaking')
        down, _ = await send(p, audio(5))
        self.assertTrue(any(isinstance(f, InterruptionFrame) for f in down))
        self.assertEqual(gate.state, 'listening')
        self.assertFalse(gate.follow_up)

    async def test_wake_over_her_speech_stays_woken_when_she_falls_silent(self):  # review: it became a follow-up
        s = Script(wake_at=[0.04])
        gate, p = setup(s, 'speaking')
        await send(p, audio(5) + [at(BotStoppedSpeakingFrame(), 0.2)] + audio(5, 0.2))
        self.assertEqual(gate.state, 'listening')
        self.assertFalse(gate.follow_up)

    async def test_hold_does_not_outlast_her_speech(self):  # review: the follow-up window started deaf
        s = Script()
        gate, p = setup(s, 'speaking', hold_s=8.0)
        gate.hold()
        down, _ = await send(p, [at(BotStoppedSpeakingFrame(), 0.0)] + loud(20, 2.0))
        self.assertEqual(len(heard(down)), 20)

    async def test_turn_cap_feeds_silence(self):  # a TV talking nonstop must not hold the turn open
        s = Script()
        gate, p = setup(s, 'listening', turn_cap_s=30.0)
        loud = b'\x10\x27' * 320
        frames = [at(UserStartedSpeakingFrame(), 0.0)]
        frames += [at(InputAudioRawFrame(audio=loud, sample_rate=16000, num_channels=1), t) for t in (29.9, 30.1)]
        down, _ = await send(p, frames)
        audio_out = [f.audio for f in down if isinstance(f, InputAudioRawFrame)]
        self.assertEqual(audio_out[0], loud)
        self.assertEqual(audio_out[1], b'\x00\x00' * 320)

    async def test_follow_up_known_before_the_turn_is_announced(self):  # the "for me?" gate reads it per transcript
        s = Script(wake_at=[5.0])
        gate, p = setup(s, 'speaking')
        await send(p, [at(BotStoppedSpeakingFrame(), 0.0)] + audio(1, start=1.0))
        self.assertTrue(gate.follow_up)
        await send(p, audio(1, start=5.0))  # "Hey Hollie" again
        self.assertFalse(gate.follow_up)

    async def test_listen_request_acts_like_the_wake_word(self):  # record-only sessions and checks use it
        s = Script()
        gate, p = setup(s)
        gate.request_listen()
        down, _ = await send(p, audio(3, start=1.0))
        self.assertEqual(times(down), [1.0, 1.02, 1.04])
        self.assertEqual(gate.state, 'listening')
        self.assertFalse(gate.follow_up)

    async def test_burst_detections_chime_once(self):
        # openWakeWord often fires every 80 ms across one "Hey Hollie": play one chime and pass the audio through
        s = Script(wake_at=[1.0, 1.08, 1.16, 1.24, 3.10])
        gate, p = setup(s, refractory_s=2.0)
        down, _ = await send(p, audio(15, start=1.0) + audio(2, start=3.10))
        self.assertEqual(s.chimes, [1.0, 3.10])
        self.assertIn(1.08, times(down))
        self.assertIn(1.16, times(down))

    async def test_expect_reply_reopens_listening_without_follow_up(self):
        s = Script()
        gate, p = setup(s, 'follow_up')
        gate.follow_up = True
        gate.expect_reply()
        await send(p, [at(BotStartedSpeakingFrame(), 0.0), at(BotStoppedSpeakingFrame(), 0.5)])
        self.assertEqual(gate.state, 'listening')
        self.assertFalse(gate.follow_up)

    async def test_five_minute_turn_is_heard_to_the_configured_boundary(self):
        from hollie_assistant.service_config import ServiceSettings
        from hollie_pipecat.settings import PipecatSettings
        s = Script()
        gate, p = setup(s, 'listening', turn_cap_s=PipecatSettings(base=ServiceSettings()).turn_cap_s)
        pcm = b'\x10\x27' * 320
        frames = [at(UserStartedSpeakingFrame(), 0.0)]
        frames += [at(InputAudioRawFrame(audio=pcm, sample_rate=16000, num_channels=1), t)
                   for t in (121, 240, 299.9, 300.1)]
        down, _ = await send(p, frames)
        delivered = [f.audio for f in down if isinstance(f, InputAudioRawFrame)]
        self.assertEqual(delivered[:3], [pcm]*3)
        self.assertEqual(delivered[3], bytes(len(pcm)))


class CloseWindowTests(unittest.TestCase):
    def test_closes_only_the_follow_up_window(self):
        gate = WakeGate(lambda chunk: False)
        for state, after in (('follow_up', 'idle'), ('listening', 'listening'), ('speaking', 'speaking'), ('idle', 'idle')):
            gate.state = state
            gate.close_window()
            self.assertEqual(gate.state, after, state)


class CloseWindowMidSpeechTests(unittest.IsolatedAsyncioTestCase):
    """2026-12-11 (live, twice): speech in the follow-up window was judged not for her while the person was still
    talking; close_window() went idle at once, the gate stopped passing audio, speech detection never heard the end of
    the utterance and stayed "speaking", and every later wake word went unheard until a restart. The window may only
    close once the person has stopped speaking: until then the audio keeps flowing."""

    async def test_audio_flows_until_the_person_stops(self):
        script = Script()
        gate = WakeGate(script.detect, clock=script.clock, follow_up_s=15)
        gate.state, gate.follow_up, gate.window_ends = 'follow_up', True, 100.0
        p = Pipeline([Stamper(script), Call(), gate])
        frames = [at(UserStartedSpeakingFrame(), 0.0), *audio(5, 0.0),
                  calling(at(InputAudioRawFrame(audio=CHUNK, sample_rate=16000, num_channels=1), 0.2),
                          gate.close_window),
                  *audio(5, 0.3), at(UserStoppedSpeakingFrame(), 0.5), *audio(3, 0.6)]
        down, _ = await send(p, frames)
        passed = times(down)
        self.assertIn(0.38, passed)          # after close_window, while still speaking: passed on
        self.assertNotIn(0.62, passed)       # after the person stopped: the window is closed
        self.assertEqual(gate.state, 'idle')


class TraceTests(unittest.IsolatedAsyncioTestCase):
    """2026-12-11: twice she heard the wake word and then nothing; the trace says where the audio stopped."""

    async def test_counts_what_passed_what_was_silenced_and_speech_detection(self):
        from pipecat.frames.frames import VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
        s = Script()
        gate, p = setup(s, 'listening')
        gate.listen_ends = 100
        await send(p, [*loud(3, 1)])
        gate.hold()
        await send(p, [*loud(2, 1.1)])
        await gate.process_frame(VADUserStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        await gate.process_frame(VADUserStoppedSpeakingFrame(), FrameDirection.UPSTREAM)
        t = gate.trace
        self.assertEqual((t['passed'], t['silenced'], t['vad_start'], t['vad_stop']), (5, 2, 1, 1))
        self.assertGreater(t['peak'], 0)


class UnheardTests(unittest.IsolatedAsyncioTestCase):
    """2026-12-12: woken five times, nothing heard after any of them, and she said nothing. A listening window that
    closes with no question accepted is reported once, with the loudest sound after the wake word and chime (1.2 s)
    and whether speech detection fired. Accepted means sent to the model (hold) or answered "Yes?" (expect_reply);
    detection alone isn't (the wake word's own transcript, a cough, the chime's echo)."""

    def gate(self, s):
        s.unheard = []
        gate, _ = setup(s, listen_s=2.0, on_unheard=lambda peak, detected: s.unheard.append((peak, detected)))
        return gate, Pipeline([Stamper(s), Call(), gate])

    async def test_quiet_window_is_reported(self):
        s = Script(wake_at=[1.0])
        gate, p = self.gate(s)
        await send(p, loud(10, 1.0) + audio(120, 1.2))  # the wake word's own loudness is not counted
        self.assertEqual(s.unheard, [(0, False)])
        self.assertEqual(gate.state, 'idle')

    async def test_loud_room_without_speech_reports_its_peak(self):
        s = Script(wake_at=[1.0])
        gate, p = self.gate(s)
        await send(p, loud(1, 1.0) + audio(70, 1.02) + loud(5, 2.5) + audio(70, 2.6))
        self.assertEqual(s.unheard, [(0x1010, False)])

    async def test_detection_without_a_question_is_still_reported(self):
        from pipecat.frames.frames import VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
        s = Script(wake_at=[1.0])
        gate, p = self.gate(s)
        await send(p, loud(1, 1.0) + [at(VADUserStartedSpeakingFrame(), 1.5), at(VADUserStoppedSpeakingFrame(), 1.8)]
                   + audio(150, 1.9))
        self.assertEqual(s.unheard, [(0, True)])

    async def test_accepted_question_is_not_unheard(self):
        s = Script(wake_at=[1.0])
        gate, p = self.gate(s)
        await send(p, loud(1, 1.0) + [calling(at(InputAudioRawFrame(audio=CHUNK, sample_rate=16000, num_channels=1),
                                                  1.6), gate.hold)] + audio(500, 1.7))
        self.assertEqual(s.unheard, [])

    async def test_asked_yes_is_not_unheard(self):
        s = Script(wake_at=[1.0])
        gate, p = self.gate(s)
        await send(p, loud(1, 1.0) + [calling(at(InputAudioRawFrame(audio=CHUNK, sample_rate=16000, num_channels=1),
                                                  1.6), gate.expect_reply)] + audio(150, 1.7))
        self.assertEqual(s.unheard, [])

    async def test_fast_path_answer_is_not_unheard(self):
        # "Hey Hollie, stop" with nothing playing: handled, nothing said, must not be met with "didn't catch that"
        s = Script(wake_at=[1.0])
        gate, p = self.gate(s)
        await send(p, loud(1, 1.0) + [calling(at(InputAudioRawFrame(audio=CHUNK, sample_rate=16000, num_channels=1),
                                                  1.6), gate.answered)] + audio(150, 1.7))
        self.assertEqual(s.unheard, [])


class StopTests(unittest.IsolatedAsyncioTestCase):
    """2026-12-12: "Hey Hollie, stop" stopped her, but the woken window stayed open and the room talk after it became
    the next question, so she started talking again. A stop puts her back to sleep until the next wake word."""

    def gate(self, s, state='idle'):
        s.unheard = []
        gate, _ = setup(s, state, follow_up_s=45.0, on_unheard=lambda peak, detected: s.unheard.append(peak))
        return gate, Pipeline([Stamper(s), Call(), gate])

    async def test_stop_closes_the_woken_window(self):
        s = Script(wake_at=[1.0])
        gate, p = self.gate(s)
        down, _ = await send(p, loud(1, 1.0) + [calling(at(UserStoppedSpeakingFrame(), 2.0), gate.stopped)]
                             + loud(5, 3.0))
        self.assertEqual([t for t in heard(down) if t > 2.0], [])
        self.assertEqual(gate.state, 'idle')
        self.assertEqual(s.unheard, [])  # a stop was heard: no "didn't catch that"

    async def test_stop_while_she_talks_opens_no_follow_up_or_clarification(self):
        s = Script()
        gate, p = self.gate(s, 'speaking')
        gate.expect_reply(follow_up=False)
        down, _ = await send(p, [calling(at(UserStoppedSpeakingFrame(), 0.5), gate.stopped),
                                 at(BotStoppedSpeakingFrame(), 0.6)] + loud(5, 1.0))
        self.assertEqual(heard(down), [])
        self.assertEqual(gate.state, 'idle')

    async def test_stop_button_interrupts_her_and_she_sleeps(self):
        s = Script()
        gate, p = self.gate(s, 'speaking')
        gate.request_stop()  # from the dashboard thread: acted on with the next microphone frame
        down, _ = await send(p, audio(1, 0.5) + [at(BotStoppedSpeakingFrame(), 0.6)] + loud(5, 1.0))
        self.assertTrue(any(isinstance(f, InterruptionFrame) for f in down))
        self.assertEqual(heard(down), [])
        self.assertEqual(gate.state, 'idle')


class ReplyDoneTests(unittest.IsolatedAsyncioTestCase):
    """The backup brain's notice is said once, after her next reply (2026-12-14)."""

    async def test_reply_done_fires_after_her_reply(self):
        s, done = Script(), []
        gate, p = setup(s, 'speaking', on_reply_done=lambda: done.append(1))
        await send(p, [at(BotStoppedSpeakingFrame(), 0.5)])
        self.assertEqual(done, [1])

    async def test_not_after_a_clarifying_question(self):
        s, done = Script(), []
        gate, p = setup(s, 'speaking', on_reply_done=lambda: done.append(1))
        gate.expect_reply(follow_up=False)
        await send(p, [at(BotStoppedSpeakingFrame(), 0.5)])
        self.assertEqual(done, [])
