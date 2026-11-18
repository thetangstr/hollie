import unittest

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, FunctionCallInProgressFrame,
                                   FunctionCallResultFrame, InputAudioRawFrame,
                                   InterruptionFrame, OutputAudioRawFrame, UserStartedSpeakingFrame,
                                   UserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.frame_processor import FrameProcessor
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
