"""Talking over Hollie stops her (owner, 2026-12-18: "I try to interrupt it and it won't let me"). A voice that keeps
going over her for about half a second stops her at once, and the rest of what the person says is heard and becomes
the next turn; a cough doesn't stop her. Her own echo never set off the detector in the December recordings (0 of 44
stretches, measured with the echo canceller on), so the detector, not the transcript, decides."""
import unittest
from unittest.mock import AsyncMock
from pathlib import Path
import wave

from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, InputAudioRawFrame,
                                   InterruptionFrame, STTMetadataFrame, UserStartedSpeakingFrame,
                                   UserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.tests.utils import SleepFrame, run_test

from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.settings import PipecatSettings
from hollie_pipecat.turns import user_aggregator_params
from test_wake_gate import Script, at, heard, loud, send, setup

SAMPLE = Path(__file__).parent.parent/'data/question_16k.wav'
CHUNK = 320  # 20 ms at 16 kHz


def frames(pcm):
    """20 ms chunks at the microphone's pace: Pipecat queues the detector's speech-started signal, so audio sent
    faster than real time would all pass before the signal does."""
    return [x for i in range(0, len(pcm) - CHUNK*2 + 1, CHUNK*2)
            for x in (InputAudioRawFrame(audio=pcm[i:i+CHUNK*2], sample_rate=16000, num_channels=1),
                      SleepFrame(sleep=.02))]


def silence(s):
    return bytes(int(16000*s)*2)


class Watch(FrameProcessor):
    """Where in the microphone stream (seconds of audio seen) each interruption and turn start happened."""

    def __init__(self):
        super().__init__()
        self.audio_s, self.interrupted, self.turns = 0.0, [], []

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            self.audio_s += len(frame.audio) / 32000
        elif isinstance(frame, InterruptionFrame):
            self.interrupted.append(round(self.audio_s, 2))
        elif isinstance(frame, UserStartedSpeakingFrame):
            self.turns.append(round(self.audio_s, 2))
        await self.push_frame(frame, direction)


class TalkOverTests(unittest.IsolatedAsyncioTestCase):
    async def run_over_her(self, pcm):
        """Hollie is speaking; `pcm` is what the microphone hears (after the echo canceller)."""
        s = PipecatSettings(base=ServiceSettings())
        params = user_aggregator_params(s)  # her own detector (boosted Silero) and turn rules
        params.audio_idle_timeout = 0
        params.user_turn_strategies.stop[0]._turn_analyzer.analyze_end_of_turn = AsyncMock(
            return_value=(EndOfTurnState.INCOMPLETE, None))
        agg = LLMContextAggregatorPair(LLMContext(messages=[{'role': 'system', 'content': 'Test'}]),
                                       user_params=params).user()
        watch = Watch()
        await run_test(Pipeline([agg, watch]), frames_to_send=[
            STTMetadataFrame('fake', 1), BotStartedSpeakingFrame(), *frames(pcm), SleepFrame(sleep=.2)])
        return watch

    def speech(self):
        with wave.open(str(SAMPLE)) as w:
            return w.readframes(w.getnframes())

    async def test_talking_over_her_stops_her_within_a_second(self):
        watch = await self.run_over_her(silence(1) + self.speech() + silence(1))
        self.assertTrue(watch.interrupted, 'talking over her never stopped her')
        self.assertTrue(watch.turns, 'talking over her never started a turn')
        onset = 1.0  # the sample's speech starts right away
        self.assertLess(watch.interrupted[0] - onset, 1.0)
        self.assertGreaterEqual(watch.interrupted[0] - onset, 0.4)  # not on the first syllable: see the cough test

    async def test_a_cough_over_her_does_not_stop_her(self):
        speech = self.speech()
        loudest = max(range(0, len(speech) - 9600, 640),
                      key=lambda i: sum(abs(int.from_bytes(speech[j:j+2], 'little', signed=True))
                                        for j in range(i, i + 9600, 64)))
        watch = await self.run_over_her(silence(1) + speech[loudest:loudest + 9600] + silence(1.5))  # 0.3 s burst
        self.assertEqual(watch.interrupted, [])
        self.assertEqual(watch.turns, [])

    async def test_silence_over_her_does_not_stop_her(self):
        watch = await self.run_over_her(silence(3))
        self.assertEqual((watch.interrupted, watch.turns), ([], []))


class GateHearsThemOutTests(unittest.IsolatedAsyncioTestCase):
    async def test_wake_only_keeps_listening_to_the_person_who_stopped_her(self):
        """With follow-up listening off, her stopping used to drop the microphone mid-sentence: only the first half
        second reached speech-to-text."""
        s = Script()
        gate, p = setup(s, 'speaking', follow_up_s=0)
        down, _ = await send(p, [*loud(1, 1.0), at(UserStartedSpeakingFrame(), 1.1), at(BotStoppedSpeakingFrame(), 1.2),
                                 *loud(1, 1.5), *loud(1, 2.5), at(UserStoppedSpeakingFrame(), 3.0), *loud(1, 4.0)])
        self.assertEqual(heard(down), [1.0, 1.5, 2.5])  # the whole sentence, then asleep again
        self.assertTrue(gate.follow_up)  # talking over her is never wake-word authority
        self.assertEqual(gate.state, 'idle')

    async def test_wake_only_still_sleeps_when_nobody_talked_over_her(self):
        s = Script()
        gate, p = setup(s, 'speaking', follow_up_s=0)
        down, _ = await send(p, [at(BotStoppedSpeakingFrame(), 1.0), *loud(1, 1.5)])
        self.assertEqual(heard(down), [])
        self.assertEqual(gate.state, 'idle')



class EndOfHerReplyTests(unittest.IsolatedAsyncioTestCase):
    """Review 2026-12-18: speech that starts in her last half second must be heard out too."""

    async def test_speech_over_her_last_words_starts_a_turn_when_she_stops(self):
        from pipecat.frames.frames import VADUserStartedSpeakingFrame
        from hollie_pipecat.turns import StopWordStartStrategy
        s, started = StopWordStartStrategy(), []

        @s.event_handler('on_user_turn_started')
        async def on_started(strategy, params):
            started.append(params)
        for f in [BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame(),
                  *[InputAudioRawFrame(audio=silence(.02), sample_rate=16000, num_channels=1) for _ in range(5)],
                  BotStoppedSpeakingFrame()]:
            await s.process_frame(f)
        self.assertEqual(len(started), 1)

    async def test_gate_hears_out_speech_detected_before_the_turn_started(self):
        from pipecat.frames.frames import VADUserStartedSpeakingFrame
        s = Script()
        gate, p = setup(s, 'speaking', follow_up_s=0)
        down, _ = await send(p, [at(VADUserStartedSpeakingFrame(), 1.0), at(BotStoppedSpeakingFrame(), 1.1),
                                 at(UserStartedSpeakingFrame(), 1.15), *loud(1, 1.5), at(UserStoppedSpeakingFrame(), 2.0),
                                 *loud(1, 3.0)])
        self.assertEqual(heard(down), [1.5])

    async def test_a_reply_that_asks_something_still_counts_as_a_reply(self):
        s, done = Script(), []
        gate, p = setup(s, 'speaking', follow_up_s=0, on_reply_done=lambda: done.append(1))
        gate.expect_reply(follow_up=True, reply=True)
        await send(p, [at(BotStoppedSpeakingFrame(), 1.0)])
        self.assertEqual((done, gate.state, gate.follow_up), ([1], 'listening', True))
        gate.expect_reply(follow_up=True)  # "Yes?" is not a reply
        await send(p, [at(BotStartedSpeakingFrame(), 2.0), at(BotStoppedSpeakingFrame(), 3.0)])
        self.assertEqual(done, [1])

    async def test_follow_up_window_is_not_shortened(self):
        s = Script()
        gate, p = setup(s, 'speaking', follow_up_s=15)
        await send(p, [at(UserStartedSpeakingFrame(), 1.0), at(BotStoppedSpeakingFrame(), 1.1),
                       at(UserStoppedSpeakingFrame(), 2.0), *loud(1, 5.0)])
        self.assertEqual(gate.state, 'follow_up')
        self.assertGreater(gate.window_ends, 15)


class InterruptionJudgedTests(unittest.IsolatedAsyncioTestCase):
    """What someone says after cutting her off: their own reply, a new request, or the TV (review 2026-12-18)."""

    def gate(self, live_on=False, verdict=True, fails=False):
        from hollie_pipecat.directed import DirectedGate
        from hollie_pipecat.live import LiveMode
        self.asked, self.followed, self.now = [], [], [0.0]

        def interrupted(text, previous):
            self.asked.append(text)
            if fails:
                raise OSError('studio down')
            return verdict

        def follow_up_check(text, previous):
            self.followed.append(text)  # the ordinary follow-up check (says no to other topics)
            return False
        live = LiveMode()
        if live_on:
            live.start()
        live.said.append('Turning the product into the back office is a nice fit for that.')
        return DirectedGate(lambda: True, follow_up_check, lambda: None, live=live, classify_interruption=interrupted,
                            clock=lambda: self.now[0])

    async def run_after(self, g, text, interrupted=True, later=0.0, frames=None):
        """She speaks; someone's turn starts over her (interrupted) or only after she stopped; then `text`."""
        if frames is None:
            frames = ([BotStartedSpeakingFrame(), UserStartedSpeakingFrame(), BotStoppedSpeakingFrame()] if interrupted
                      else [BotStartedSpeakingFrame(), BotStoppedSpeakingFrame(), UserStartedSpeakingFrame()])
        for f in frames:
            await g.process_frame(f, __import__('pipecat.processors.frame_processor', fromlist=['x']).FrameDirection.UPSTREAM)
        self.now[0] = later
        passed = []

        async def push(frame, direction=None):
            passed.append(frame)
        g.push_frame = push
        from pipecat.frames.frames import TranscriptionFrame as T
        await g.process_frame(T(text, '', ''), __import__('pipecat.processors.frame_processor', fromlist=['x']).FrameDirection.DOWNSTREAM)
        return [f for f in passed if isinstance(f, T)]

    async def test_a_new_request_after_cutting_her_off_is_answered(self):
        g = self.gate()
        (frame,) = await self.run_after(g, "Actually, what's the weather tomorrow?")
        self.assertEqual((self.asked, self.followed), (["Actually, what's the weather tomorrow?"], []))
        self.assertTrue(frame.hollie_follow_up)  # never wake-word authority

    async def test_the_tv_over_her_is_not_answered(self):
        self.assertEqual(await self.run_after(self.gate(verdict=False), 'And now, the weather for the weekend.'), [])

    async def test_fillers_and_her_echo_just_leave_her_stopped(self):
        for text in ('Okay, okay.', 'Mm-hm.', 'the back office is a nice fit'):
            g = self.gate()
            self.assertEqual(await self.run_after(g, text), [], text)
            self.assertEqual(self.asked, [], text)

    async def test_live_mode_answers_without_asking_but_still_drops_fillers(self):
        self.assertEqual(len(await self.run_after(self.gate(live_on=True), 'Wait, what about a double rainbow?')), 1)
        self.assertEqual(self.asked, [])
        self.assertEqual(await self.run_after(self.gate(live_on=True), 'Mm-hm.'), [])

    async def test_a_failed_check_answers_the_person_who_stopped_her(self):
        self.assertEqual(len(await self.run_after(self.gate(fails=True), 'No, I meant the kitchen.')), 1)

    async def test_without_speech_over_her_the_follow_up_check_still_judges(self):
        await self.run_after(self.gate(), 'And tomorrow?', interrupted=False)
        self.assertEqual((self.asked, self.followed), ([], ['And tomorrow?']))

    async def test_words_transcribed_before_her_voice_has_stopped_are_kept(self):
        """Mini self test 2026-12-18: the interrupter's transcript came 0.7 s before her BotStopped and was dropped as
        speech over her, so she stopped and said nothing."""
        g = self.gate()
        (frame,) = await self.run_after(g, "Wait. What's the weather tomorrow?",
                                        frames=[BotStartedSpeakingFrame(), UserStartedSpeakingFrame()])
        self.assertEqual(self.asked, ["Wait. What's the weather tomorrow?"])
        self.assertTrue(frame.hollie_follow_up)

    async def test_speech_over_her_without_a_turn_is_still_dropped(self):
        self.assertEqual(await self.run_after(self.gate(), 'And now the news.', frames=[BotStartedSpeakingFrame()]), [])
        self.assertEqual((self.asked, self.followed), ([], []))

    async def test_answering_her_closing_question_as_she_finishes_is_not_an_interruption(self):
        """Review 2026-12-18: "Kitchen." said over the end of "Kitchen or living room?" was dropped as her echo."""
        await self.run_after(self.gate(), 'Kitchen.', interrupted=False)
        self.assertEqual(self.followed, ['Kitchen.'])

    async def test_an_interruption_covers_only_the_next_thing_said(self):
        g = self.gate()
        await self.run_after(g, 'Actually, what about Friday?')
        await self.run_after(g, 'And Saturday?', frames=[])
        self.assertEqual((self.asked, self.followed), (['Actually, what about Friday?'], ['And Saturday?']))

    async def test_an_interruption_is_only_fresh_for_a_while(self):
        await self.run_after(self.gate(), 'And tomorrow?', later=30.0)
        self.assertEqual((self.asked, self.followed), ([], ['And tomorrow?']))



class WaitWordTests(unittest.IsolatedAsyncioTestCase):
    """Owner, 2026-12-18: "for interruptions, it should listen to key words, like stop, wait, hold on". Unlike "stop"
    (asleep until the wake word), "wait" and "hold on" stop her and keep her listening."""

    def test_wait_words(self):
        from hollie_pipecat.turns import is_wait, only_wait
        for text in ('Wait.', 'Hold on, what about Friday?', 'Hang on a sec.', 'One sec.', 'Pause.', '等一下', '等等，那周五呢？',
                     '稍等'):
            self.assertTrue(is_wait(text), text)
        for text in ('What is the waiting time?', 'Hold the door.', '他在等车', 'I paused the movie earlier.'):
            self.assertFalse(is_wait(text), text)
        self.assertTrue(only_wait('Hold on.'))
        self.assertTrue(only_wait('Wait, wait.'))
        self.assertTrue(only_wait('等一下。'))
        self.assertFalse(only_wait('Hold on, what about Friday?'))

    async def strategy_started(self, text, said=()):
        from pipecat.frames.frames import TranscriptionFrame
        from hollie_pipecat.turns import StopWordStartStrategy
        s, started = StopWordStartStrategy(said=lambda: said), []

        @s.event_handler('on_user_turn_started')
        async def on_started(strategy, params):
            started.append(params)
        for f in (BotStartedSpeakingFrame(), TranscriptionFrame(text, '', '')):
            await s.process_frame(f)
        return len(started)

    async def test_a_wait_word_over_her_stops_her(self):
        self.assertEqual(await self.strategy_started('Hold on.'), 1)
        self.assertEqual(await self.strategy_started('等一下'), 1)

    async def test_her_own_wait_coming_back_through_the_echo_does_not(self):
        said = ['Wait times at the clinic are long on Mondays.']
        self.assertEqual(await self.strategy_started('wait times at the clinic', said), 0)

    def gate(self):
        from hollie_pipecat.directed import DirectedGate
        from hollie_pipecat.live import LiveMode
        self.asked, self.waited = [], []
        # follow_up False: her woken answer is still playing (the gate's flag flips only when she stops)
        g = DirectedGate(lambda: False, lambda text, previous: False, lambda: None, live=LiveMode(),
                         classify_interruption=lambda text, previous: self.asked.append(text) or True)
        g.on_wait = lambda: self.waited.append(1)
        return g

    async def say_over_her(self, g, text):
        from pipecat.frames.frames import TranscriptionFrame
        from pipecat.processors.frame_processor import FrameDirection
        await g.process_frame(BotStartedSpeakingFrame(), FrameDirection.UPSTREAM)
        passed = []

        async def push(frame, direction=None):
            passed.append(frame)
        g.push_frame = push
        await g.process_frame(TranscriptionFrame(text, '', ''), FrameDirection.DOWNSTREAM)
        return [f for f in passed if isinstance(f, TranscriptionFrame)]

    async def test_hold_on_alone_keeps_her_listening_without_answering(self):
        g = self.gate()
        self.assertEqual(await self.say_over_her(g, 'Hold on.'), [])
        self.assertEqual((self.waited, self.asked), ([1], []))

    async def test_wait_with_a_question_is_answered(self):
        g = self.gate()
        (frame,) = await self.say_over_her(g, 'Wait, what about Friday?')
        self.assertEqual(self.asked, ['Wait, what about Friday?'])
        self.assertTrue(frame.hollie_follow_up)

    async def test_gate_listens_after_hold_on_once_she_stops(self):
        s = Script()
        gate, p = setup(s, 'speaking', follow_up_s=0)
        gate.hold_on()
        await send(p, [at(BotStoppedSpeakingFrame(), 1.0), *loud(1, 3.0)])
        self.assertEqual((gate.state, gate.follow_up), ('listening', True))

    async def test_gate_listens_after_hold_on_when_she_already_stopped(self):
        s = Script()
        gate, p = setup(s, 'follow_up', follow_up_s=0)
        gate.hold_on()
        down, _ = await send(p, [*loud(1, 3.0)])
        self.assertEqual(heard(down), [3.0])
        self.assertEqual((gate.state, gate.follow_up), ('listening', True))


if __name__ == '__main__':
    unittest.main()
