"""Live mode (2026-12-11): "let's talk" starts a back-and-forth without the wake word; talking over Hollie in that
mode interrupts her and becomes the next turn. Outside live mode nothing changes (TV over her voice is ignored)."""
import unittest
from unittest.mock import AsyncMock

from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, InterruptionFrame,
                                   STTMetadataFrame, TranscriptionFrame, TTSSpeakFrame, VADUserStartedSpeakingFrame,
                                   VADUserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.tests.utils import SleepFrame, run_test

from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.directed import DirectedGate
from hollie_pipecat.guards import FastPaths
from hollie_pipecat.live import ENDED, STARTED, LiveMode, barge_in, is_end, is_start
from hollie_pipecat.settings import PipecatSettings
from hollie_pipecat.turns import StopWordStartStrategy, user_aggregator_params
from hollie_pipecat.wake_gate import WakeGate
from test_long_turn import Checkpoint, Observe, transcript


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def never(text, previous):
    raise AssertionError('classify should not be called in live mode')


class PhraseTests(unittest.TestCase):
    def test_start(self):
        for text in ("Let's talk.", "Hey Hollie, let's chat.", 'Can we have a conversation?', '我们聊聊吧。',
                     '陪我聊聊天', '聊天模式'):
            self.assertTrue(is_start(text), text)
        for text in ("Let's talk about the weather tomorrow.", 'What did you talk about?', 'Talk to you later.',
                     '他们在聊天', '我们聊聊明天的计划吧', '你能陪我聊聊天气吗', '咱们聊聊这个电影怎么样', '聊天模式怎么关',
                     '聊'):  # review 2026-12-11: unanchored Chinese phrases started live mode mid-question
            self.assertFalse(is_start(text), text)

    def test_end(self):
        for text in ('Bye.', 'Okay, bye-bye!', "That's all.", "We're done.", 'Goodbye Hollie.', '再见。', '拜拜',
                     '不聊了', '好了，就这样吧。'):
            self.assertTrue(is_end(text), text)
        for text in ('Say bye to grandma for me.', 'Is that all there is?', '再见到他的时候告诉我'):
            self.assertFalse(is_end(text), text)


class LiveModeTests(unittest.TestCase):
    def test_idle_ends_it(self):
        clock = Clock()
        live = LiveMode(idle_s=60, clock=clock)
        self.assertFalse(live.active)
        live.start()
        clock.t = 59
        self.assertTrue(live.active)
        live.touch()
        clock.t = 118
        self.assertTrue(live.active)
        clock.t = 120
        self.assertFalse(live.active)
        clock.t = 121
        live.touch()  # activity after it timed out does not restart it
        self.assertFalse(live.active)

    def test_hard_cap(self):
        # review 2026-12-11: a TV she keeps answering would touch() it forever
        clock = Clock()
        live = LiveMode(idle_s=60, max_s=600, clock=clock)
        live.start()
        for t in range(30, 600, 30):
            clock.t = t
            live.touch()
            self.assertTrue(live.active, t)
        clock.t = 600
        self.assertFalse(live.active)

    def test_end(self):
        live = LiveMode()
        live.start()
        live.end()
        self.assertFalse(live.active)


class BargeInTests(unittest.TestCase):
    def test_substantive_speech(self):
        for text in ('Wait, what about a double rainbow?', 'No, the other one.', '等一下', '不对，是明天。'):
            self.assertTrue(barge_in(text, []), text)

    def test_too_short_or_noise(self):
        for text in ('Hmm.', 'Okay.', '嗯', '', '...'):
            self.assertFalse(barge_in(text, []), text)

    def test_her_own_words_are_echo(self):
        said = ['A rainbow forms when sunlight meets raindrops in the air.',
                'As light enters each drop it slows and bends.']
        for text in ('sunlight meets raindrops in the air', 'As light enters each drop, it slows.'):
            self.assertFalse(barge_in(text, said), text)
        self.assertTrue(barge_in('Wait, what about a double rainbow?', said))
        self.assertFalse(barge_in('彩虹是阳光', ['彩虹是阳光照到雨滴上形成的。']))
        # review 2026-12-11: single shared characters made real Chinese replies look like her echo
        self.assertTrue(barge_in('不是这个', ['这是因为光不会直接穿过去。']))  # 不, 是, 这 each appear in hers


class StartStrategyTests(unittest.IsolatedAsyncioTestCase):
    async def started(self, frames):
        s = StopWordStartStrategy()
        started, resets = [], []

        @s.event_handler('on_user_turn_started')
        async def on_started(strategy, params):
            started.append(params)

        @s.event_handler('on_reset_aggregation')
        async def on_reset(strategy):
            resets.append(1)

        for f in frames:
            await s.process_frame(f)
        return len(started), len(resets)

    async def test_barge_in_transcript_starts_a_turn(self):
        frame = TranscriptionFrame('Wait, what about a double rainbow?', '', '')
        frame.hollie_barge_in = True
        self.assertEqual(await self.started([BotStartedSpeakingFrame(), frame]), (1, 0))

    async def test_barge_in_arriving_after_she_stopped_still_starts_a_turn(self):
        # review 2026-12-11: her stop reaches the aggregator before the gate; the text was glued onto a later turn
        frame = TranscriptionFrame('Wait, what about a double rainbow?', '', '')
        frame.hollie_barge_in = True
        self.assertEqual(await self.started([BotStartedSpeakingFrame(), BotStoppedSpeakingFrame(), frame]), (1, 0))

    async def test_unmarked_speech_over_her_is_still_dropped(self):
        # (not "Wait, ...": since 2026-12-18 "wait" and "hold on" stop her, like "stop")
        frame = TranscriptionFrame('And what about a double rainbow?', '', '')
        self.assertEqual(await self.started([BotStartedSpeakingFrame(), frame]), (0, 1))


class AggregatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_barge_in_reaches_the_model_as_the_next_turn(self):
        """Whisper's transcript arrives after speech detection has already heard the end of the sentence."""
        s = PipecatSettings(base=ServiceSettings())
        s.turn_min_silence_s = .01
        s.turn_text_done_s = .05
        params = user_aggregator_params(s)
        params.audio_idle_timeout = 0
        params.user_turn_strategies.stop[0]._turn_analyzer.analyze_end_of_turn = AsyncMock(
            return_value=(EndOfTurnState.COMPLETE, None))
        class Interrupts(Observe):
            interrupted = 0

            async def process_frame(self, frame, direction):
                if isinstance(frame, InterruptionFrame):
                    Interrupts.interrupted += 1
                await super().process_frame(frame, direction)
        observer = Interrupts()
        agg = LLMContextAggregatorPair(LLMContext(messages=[{'role': 'system', 'content': 'Test'}]),
                                       user_params=params).user()
        said = transcript('Wait, what about a double rainbow?')
        said.hollie_barge_in = True
        await run_test(Pipeline([agg, observer]), frames_to_send=[
            STTMetadataFrame('fake', 30), BotStartedSpeakingFrame(), VADUserStartedSpeakingFrame(),
            SleepFrame(sleep=.05), VADUserStoppedSpeakingFrame(stop_secs=.01), said, SleepFrame(sleep=.4),
            Checkpoint()])
        contexts = observer.checkpoints[0]
        self.assertEqual(len(contexts), 1)
        self.assertEqual(contexts[0][-1]['content'], 'Wait, what about a double rainbow?')
        self.assertGreaterEqual(Interrupts.interrupted, 1)  # she stops talking


class DirectedLiveTests(unittest.IsolatedAsyncioTestCase):
    def gate(self, live_on, said=()):
        live = LiveMode()
        if live_on:
            live.start()
        g = DirectedGate(follow_up=lambda: True, classify=never, last_exchange=lambda: None, live=live)
        live.said.extend(said)
        return g

    async def test_live_answers_without_the_classifier_and_keeps_follow_up_authority(self):
        g = self.gate(True)
        down, _ = await run_test(g, frames_to_send=[TranscriptionFrame('What about tomorrow?', '', '')])
        self.assertEqual([f.text for f in down if isinstance(f, TranscriptionFrame)], ['What about tomorrow?'])
        self.assertTrue(g.turn_follow_up)  # still not addressed by name: house actions keep their follow-up rules

    async def test_live_speech_over_her_passes_marked(self):
        g = self.gate(True)
        down, _ = await run_test(g, frames_to_send=[BotStartedSpeakingFrame(),
                                                   TranscriptionFrame('Wait, what about a double rainbow?', '', '')])
        passed = [f for f in down if isinstance(f, TranscriptionFrame)]
        self.assertEqual(len(passed), 1)
        self.assertTrue(passed[0].hollie_barge_in)
        self.assertTrue(passed[0].hollie_follow_up)

    async def test_talking_over_a_woken_answer_never_gets_wake_authority(self):
        # review 2026-12-11: right after "Hey Hollie, ..." the gate's follow_up flag is False until she finishes, so
        # the TV talking over her answer was stamped as woken speech (house actions with wake-word authority)
        live = LiveMode()
        live.start()
        g = DirectedGate(follow_up=lambda: False, classify=never, last_exchange=lambda: None, live=live)
        down, _ = await run_test(g, frames_to_send=[BotStartedSpeakingFrame(),
                                                   TranscriptionFrame('Turn off all the lights.', '', '')])
        passed = [f for f in down if isinstance(f, TranscriptionFrame)]
        self.assertTrue(passed[0].hollie_follow_up)
        self.assertTrue(g.turn_follow_up)

    async def test_bye_over_her_gets_through_even_if_she_said_it(self):
        g = self.gate(True, said=["Sure, let's talk. Say bye when you're done.", '好呀，我们聊吧。说再见就结束。'])
        down, _ = await run_test(g, frames_to_send=[BotStartedSpeakingFrame(), TranscriptionFrame('Bye bye.', '', ''),
                                                   TranscriptionFrame('再见', '', '')])
        self.assertEqual(len([f for f in down if isinstance(f, TranscriptionFrame)]), 2)

    async def test_live_echo_over_her_is_dropped(self):
        g = self.gate(True, said=['A rainbow forms when sunlight meets raindrops in the air.'])
        down, _ = await run_test(g, frames_to_send=[BotStartedSpeakingFrame(),
                                                   TranscriptionFrame('sunlight meets raindrops in the air', '', '')])
        self.assertFalse(any(isinstance(f, TranscriptionFrame) for f in down))

    async def test_without_live_speech_over_her_is_dropped(self):
        g = self.gate(False)
        down, _ = await run_test(g, frames_to_send=[BotStartedSpeakingFrame(),
                                                   TranscriptionFrame('Wait, what about a double rainbow?', '', '')])
        self.assertFalse(any(isinstance(f, TranscriptionFrame) for f in down))


class FastPathLiveTests(unittest.IsolatedAsyncioTestCase):
    async def run_paths(self, live, *texts, woken=True, speaking=False):
        frames = [BotStartedSpeakingFrame()] if speaking else []
        for t in texts:
            f = TranscriptionFrame(t, '', '')
            f.hollie_follow_up = not woken
            frames.append(f)
        down, _ = await run_test(FastPaths(None, live=live), frames_to_send=frames)
        self.interrupted = any(isinstance(f, InterruptionFrame) for f in down)
        return ([f.text for f in down if isinstance(f, TTSSpeakFrame)],
                [f.text for f in down if isinstance(f, TranscriptionFrame)])

    async def test_start_and_end(self):
        live = LiveMode()
        spoken, passed = await self.run_paths(live, "Let's talk.")
        self.assertEqual((spoken, passed), ([STARTED['en']], []))
        self.assertTrue(live.active)
        spoken, passed = await self.run_paths(live, '再见。')
        self.assertEqual((spoken, passed), ([ENDED['zh']], []))
        self.assertFalse(live.active)

    async def test_starting_needs_the_wake_word(self):
        # review 2026-12-11: "let's talk" from the TV in the follow-up window would start a conversation
        live = LiveMode()
        self.assertEqual(await self.run_paths(live, "Let's talk.", woken=False), ([], ["Let's talk."]))
        self.assertFalse(live.active)

    async def test_bye_over_her_interrupts(self):
        live = LiveMode()
        live.start()
        spoken, _ = await self.run_paths(live, 'Bye.', woken=False, speaking=True)
        self.assertEqual(spoken, [ENDED['en']])
        self.assertTrue(self.interrupted)

    async def test_bye_outside_live_is_an_ordinary_turn(self):
        live = LiveMode()
        self.assertEqual(await self.run_paths(live, 'Bye.'), ([], ['Bye.']))


class WakeGateLiveTests(unittest.TestCase):
    def test_window_stays_open_while_live(self):
        clock, live = Clock(), LiveMode(idle_s=60)
        live.clock = clock
        gate = WakeGate(lambda chunk: False, clock=clock, follow_up_s=15, keep_open=lambda: live.active)
        live.start()
        gate._open_window()
        clock.t = 40
        gate._expire()
        self.assertEqual(gate.state, 'follow_up')
        live.end()
        gate._expire()
        self.assertEqual(gate.state, 'idle')

    def test_overheard_does_not_close_a_live_window(self):
        live = LiveMode()
        gate = WakeGate(lambda chunk: False, keep_open=lambda: live.active)
        live.start()
        gate.state = 'follow_up'
        gate.close_window()
        self.assertEqual(gate.state, 'follow_up')


if __name__ == '__main__':
    unittest.main()


class WakeOnlyTests(unittest.IsolatedAsyncioTestCase):
    """2026-12-12: the owner wants her to wake only on "Hey Hollie". With follow-up listening off, "let's talk" must not
    promise a conversation she then won't hear: she says she needs the wake word each time."""

    async def said(self, text, woken=True):
        live = LiveMode()
        frame = TranscriptionFrame(text, '', '')
        frame.hollie_follow_up = not woken
        down, _ = await run_test(FastPaths(timer=None, live=live, wake_only=True), frames_to_send=[frame])
        return live, [f.text for f in down if isinstance(f, TTSSpeakFrame)]

    async def test_lets_talk_explains_instead_of_starting(self):
        from hollie_pipecat.live import WAKE_ONLY
        live, said = await self.said("Hey Hollie, let's talk.")
        self.assertFalse(live.active)
        self.assertEqual(said, [WAKE_ONLY['en']])
        live, said = await self.said('我们聊聊吧。')
        self.assertFalse(live.active)
        self.assertEqual(said, [WAKE_ONLY['zh']])
