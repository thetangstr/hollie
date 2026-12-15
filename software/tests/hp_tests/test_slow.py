import asyncio
import threading
import unittest

from pipecat.frames.frames import (ErrorFrame, LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame,
                                   LLMTextFrame, TTSSpeakFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.tests.utils import SleepFrame, run_test

from hollie_assistant.brain import BrainReply
from hollie_assistant.devices import CameraError
from hollie_assistant.service import PHRASES
from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.slow import BRIDGE, LOOK_BRIDGE, SORRY, CloudBrain, StudioWatch, register_slow_tools


class FakeBrain:
    def __init__(self, text='Whales are mammals.', ok=True, error=''):
        self.reply, self.asked = BrainReply(ok, text, 'conv1', error), []

    def ask(self, question, frame, conversation, cancel, model=None):
        self.asked.append((question, frame, conversation) + ((model,) if model else ()))
        return self.reply


class FakeUsage:
    def __init__(self, allows=True, other=False):
        self._allows, self.other, self.stale = allows, other, 0

    def allows(self, pool='Gemini Models'):
        return self._allows if pool == 'Gemini Models' else self.other

    def mark_stale(self):
        self.stale += 1


def cloud(brain=None, usage=None, camera=None, earlier=lambda: []):
    return CloudBrain(brain or FakeBrain(), usage or FakeUsage(), camera or (lambda dest: dest.write_bytes(b'jpg')),
                      ServiceSettings(home=__import__('pathlib').Path(__import__('tempfile').mkdtemp())), earlier)


class CloudTests(unittest.TestCase):
    def test_answer(self):
        b = FakeBrain()
        self.assertEqual(cloud(b).answer('Tell me about whales', False, threading.Event()), 'Whales are mammals.')
        self.assertIsNone(b.asked[0][1])

    def test_cloud_cannot_claim_a_house_action(self):  # review: cloud replies skipped the claim guard
        said = cloud(FakeBrain("Done, I've turned off the kitchen lights.")).answer('turn off the kitchen lights',
                                                                                 False, threading.Event())
        self.assertEqual(said, PHRASES['home_unclear'])

    def test_cloud_cannot_promise_an_unexecuted_vacuum_run(self):
        said = cloud(FakeBrain("I'll send the S7 Max Ultra to clean the kids bathroom.")).answer(
            'clean the kids bathroom', False, threading.Event())
        self.assertEqual(said, PHRASES['home_unclear'])

    def test_usage_closed(self):
        b = FakeBrain()
        self.assertEqual(cloud(b, FakeUsage(False)).answer('q', False, threading.Event()), PHRASES['reserve'])
        self.assertEqual(b.asked, [])

    def test_gemini_in_reserve_asks_claude(self):  # live 2026-12-11: Gemini weekly at 6%, Claude pool at 100%
        b = FakeBrain()
        c = cloud(b, FakeUsage(False, other=True))
        c.conversation = 'gemini-conv'
        self.assertEqual(c.answer('q', False, threading.Event()), 'Whales are mammals.')
        self.assertEqual(b.asked[0][2:], (None, 'claude-sonnet-5-5-low'))  # Gemini's conversation isn't Claude's
        self.assertEqual(c.conversation, 'gemini-conv')

    def test_both_pools_in_reserve(self):
        b = FakeBrain()
        self.assertEqual(cloud(b, FakeUsage(False, other=False)).answer('q', False, threading.Event()), PHRASES['reserve'])
        self.assertEqual(b.asked, [])

    def test_camera_error(self):
        def broken(dest):
            raise CameraError('camera_unavailable')
        self.assertEqual(cloud(camera=broken).answer('what do you see', True, threading.Event()), PHRASES['camera'])

    def test_photo_sent_and_removed(self):
        b = FakeBrain()
        c = cloud(b)
        c.answer('what do you see', True, threading.Event())
        frame = b.asked[0][1]
        self.assertIsNotNone(frame)
        self.assertFalse(frame.exists())

    def test_brain_error(self):
        self.assertEqual(cloud(FakeBrain(ok=False, error='quota')).answer('q', False, threading.Event()), PHRASES['quota'])
        self.assertEqual(cloud(FakeBrain(ok=False, error='boom')).answer('q', False, threading.Event()),
                         PHRASES['brain_down'])

    def test_history_and_conversation(self):
        b = FakeBrain()
        c = cloud(b, earlier=lambda: [('Who painted the Mona Lisa?', 'Leonardo da Vinci.')])
        c.answer('When did he die?', False, threading.Event())
        self.assertIn('Earlier in this conversation', b.asked[0][0])
        self.assertIn('Leonardo da Vinci.', b.asked[0][0])
        c.answer('And where?', False, threading.Event())
        self.assertEqual(b.asked[1][2], 'conv1')  # Gemini's own conversation continues


class FakeLLM:
    def __init__(self):
        self.handlers, self.pushed, self.options = {}, [], {}

    def register_function(self, name, handler, **kwargs):
        self.handlers[name], self.options[name] = handler, kwargs

    async def push_frame(self, frame, direction=None):
        self.pushed.append(frame)


class Params:
    def __init__(self, llm, args):
        self.llm, self.arguments, self.results = llm, args, []

    async def result_callback(self, result, *, properties=None):
        self.results.append((result, properties))


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def run_tool(self, name, args, follow_up=False, brain=None):
        llm, said = FakeLLM(), []

        async def say(text):
            said.append(text)
        register_slow_tools(llm, cloud(brain), follow_up=lambda: follow_up, say=say)
        p = Params(llm, args)
        await llm.handlers[name](p)
        spoken = [f.text for f in llm.pushed if isinstance(f, TTSSpeakFrame)]
        return said, spoken, p.results, llm.options[name]

    async def test_bridge_then_answer(self):
        said, spoken, results, options = await self.run_tool('ask_big_brain', {'question': 'News today?'})
        self.assertEqual(said, [BRIDGE['en']])
        self.assertEqual(spoken, ['Whales are mammals.'])
        self.assertFalse(results[0][1].run_llm)
        self.assertTrue(options['cancel_on_interruption'])

    async def test_chinese_bridge(self):
        said, _, _, _ = await self.run_tool('ask_big_brain', {'question': '今天有什么新闻？'})
        self.assertEqual(said, [BRIDGE['zh']])

    async def test_look_bridge(self):
        said, _, _, _ = await self.run_tool('look', {'question': 'What do you see?'})
        self.assertEqual(said, [LOOK_BRIDGE['en']])

    async def test_follow_up_look_takes_no_photo(self):
        b = FakeBrain()
        said, spoken, _, _ = await self.run_tool('look', {'question': 'Who is that?'}, follow_up=True, brain=b)
        self.assertEqual(said, [])
        self.assertEqual(spoken, ['Say "Hey Hollie" first for that.'])
        self.assertEqual(b.asked, [])


class HangingLLM(FrameProcessor):
    def __init__(self, behaviour):
        super().__init__()
        self.behaviour = behaviour

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            self.runs = getattr(self, 'runs', 0) + 1
            await self.push_frame(LLMFullResponseStartFrame())  # as the real service does, before it even asks
            if self.behaviour == 'error':
                await self.push_frame(ErrorFrame('connection refused'), FrameDirection.UPSTREAM)
            elif self.behaviour == 'answer':
                await self.push_frame(LLMTextFrame('Paris.'))
            elif self.behaviour == 'late':
                await asyncio.sleep(0.3)
                for f in (LLMTextFrame('late answer'), LLMFullResponseEndFrame()):
                    await self.push_frame(f)
            return
        await self.push_frame(frame, direction)


class WatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_stall_after_initial_fragment_recovers(self):
        said, spoken = [], []
        async def answer(question):
            said.append(question)
            return 'Recovered answer.'
        watch = StudioWatch(answer, timeout_s=0.2, stream_timeout_s=0.02)
        async def push(frame, direction=FrameDirection.DOWNSTREAM):
            if isinstance(frame, TTSSpeakFrame):
                spoken.append(frame.text)
        watch.after.push_frame = push
        watch.start('A long question')
        await watch.after.process_frame(LLMTextFrame('Let me think'), FrameDirection.DOWNSTREAM)
        await asyncio.sleep(0.05)
        self.assertEqual(said, ['A long question'])
        self.assertEqual(spoken[-1], 'Recovered answer.')
        watch.cancel()

    async def test_completed_response_does_not_fall_back(self):
        said = []
        async def answer(question):
            said.append(question)
            return 'Wrong duplicate'
        watch = StudioWatch(answer, timeout_s=0.2, stream_timeout_s=0.02)
        async def push(frame, direction=FrameDirection.DOWNSTREAM):
            pass
        watch.after.push_frame = push
        watch.start('Question')
        await watch.after.process_frame(LLMTextFrame('Answer.'), FrameDirection.DOWNSTREAM)
        await watch.after.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
        await asyncio.sleep(0.05)
        self.assertEqual(said, [])
        watch.cancel()

    async def test_interruption_cancels_cloud_before_next_transcription(self):
        from pipecat.frames.frames import InterruptionFrame
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def answer(question):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        watch = StudioWatch(answer, timeout_s=0.01)
        context = LLMContext(messages=[{'role': 'user', 'content': 'Old question.'}])
        down, _ = await run_test(Pipeline([watch.before, watch.after]), frames_to_send=[
            LLMContextFrame(context), SleepFrame(sleep=0.06),
            InterruptionFrame(), SleepFrame(sleep=0.03)])
        self.assertTrue(started.is_set())
        self.assertTrue(cancelled.is_set())
        self.assertEqual(watch.question, '')
        self.assertNotIn("I can't drive", ' '.join(f.text for f in down if isinstance(f, TTSSpeakFrame)))

    async def test_new_turn_cancels_the_previous_cloud_fallback(self):
        started, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        spoken = []

        async def answer(question):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return "I can't drive or move around yet."

        async def push(frame, direction=FrameDirection.DOWNSTREAM):
            if isinstance(frame, TTSSpeakFrame):
                spoken.append(frame.text)

        watch = StudioWatch(answer, timeout_s=0.01)
        watch.after.push_frame = push
        watch.start("We're going to catch bathroom.")
        await asyncio.wait_for(started.wait(), timeout=1)
        watch.start('Send the Roborock to clean the kids bathroom.')
        watch.cancel()
        release.set()
        await asyncio.sleep(0.02)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(spoken, [BRIDGE['en']])

    async def run_watch(self, behaviour):
        said = []

        async def answer(question):
            said.append(question)
            return 'From the cloud.'
        watch = StudioWatch(answer, timeout_s=0.2)
        context = LLMContext(messages=[{'role': 'user', 'content': 'Is it raining?'}])
        p = Pipeline([watch.before, HangingLLM(behaviour), watch.after])
        down, _ = await run_test(p, frames_to_send=[LLMContextFrame(context), SleepFrame(sleep=0.5)])
        return said, [f.text for f in down if isinstance(f, TTSSpeakFrame)], watch

    async def test_studio_silent_goes_to_cloud(self):
        said, spoken, watch = await self.run_watch('hang')
        self.assertEqual(said, ['Is it raining?'])
        self.assertEqual(spoken, [BRIDGE['en'], 'From the cloud.'])
        self.assertEqual(watch.last_reason, 'timeout')

    async def test_studio_error_goes_to_cloud(self):
        said, spoken, watch = await self.run_watch('error')
        self.assertEqual(spoken, [BRIDGE['en'], 'From the cloud.'])
        self.assertEqual(watch.last_reason, 'timeout')

    async def test_studio_answers(self):
        said, spoken, watch = await self.run_watch('answer')
        self.assertEqual((said, spoken), ([], []))

    async def test_hang_after_a_tool_result_goes_to_cloud_too(self):
        # after get_calendar or get_weather, Pipecat sends the context back up to the model for the wording
        said, spoken = [], []

        async def answer(question):
            said.append(question)
            return 'From the cloud.'

        async def push(frame, direction=FrameDirection.DOWNSTREAM):
            if isinstance(frame, TTSSpeakFrame):
                spoken.append(frame.text)
        watch = StudioWatch(answer, timeout_s=0.1)
        watch.after.push_frame = push
        context = LLMContext(messages=[{'role': 'user', 'content': 'Is it raining?'}])
        await watch.after.process_frame(LLMContextFrame(context), FrameDirection.UPSTREAM)
        await asyncio.sleep(0.3)
        self.assertEqual(said, ['Is it raining?'])
        self.assertEqual(spoken, [BRIDGE['en'], 'From the cloud.'])

    async def test_late_studio_answer_is_dropped(self):
        watch = StudioWatch(lambda q: asyncio.sleep(0, 'From the cloud.'), timeout_s=0.2)
        context = LLMContext(messages=[{'role': 'user', 'content': 'Is it raining?'}])
        p = Pipeline([watch.before, HangingLLM('late'), watch.after])
        down, _ = await run_test(p, frames_to_send=[LLMContextFrame(context), SleepFrame(sleep=0.6)])
        self.assertFalse([f for f in down if isinstance(f, LLMTextFrame)])
        self.assertIn('From the cloud.', [f.text for f in down if isinstance(f, TTSSpeakFrame)])

    async def test_tool_timeout_gives_post_tool_wording_more_time(self):
        called = []

        async def answer(question):
            called.append(question)
            return 'From the cloud.'
        watch = StudioWatch(answer, timeout_s=0.05, tool_timeout_s=0.35)
        context = LLMContext(messages=[{'role': 'user', 'content': 'Arm training?'}])
        await watch.after.process_frame(LLMContextFrame(context), FrameDirection.UPSTREAM)
        await asyncio.sleep(0.15)
        self.assertEqual(called, [])
        watch.cancel()


class CloudDownTests(unittest.IsolatedAsyncioTestCase):
    """Eval 2026-12-08: with agy signed out, "冰箱里还有牛奶吗？" and two more ended in "I need to be signed in again."
    A failed cloud answer now goes back to the Studio model (tool path) or retries the Studio (watch path)."""

    async def test_tool_hands_back_to_the_studio(self):
        llm, said = FakeLLM(), []

        async def say(text):
            said.append(text)
        register_slow_tools(llm, cloud(FakeBrain('', ok=False, error='auth')), follow_up=lambda: False, say=say)
        p = Params(llm, {'question': '冰箱里还有牛奶吗？'})
        await llm.handlers['ask_big_brain'](p)
        self.assertEqual(said, [BRIDGE['zh']])
        self.assertEqual([f for f in llm.pushed if isinstance(f, TTSSpeakFrame)], [])
        result, props = p.results[0]
        self.assertTrue(props.run_llm)
        self.assertIn("Don't mention", result)
        self.assertNotIn('signed in', result.lower().replace("don't mention models, the cloud or signing in", ''))

    async def test_watch_retries_the_studio_when_the_cloud_fails(self):
        class SlowThenAnswer(HangingLLM):
            async def process_frame(self, frame, direction):
                await FrameProcessor.process_frame(self, frame, direction)
                if isinstance(frame, LLMContextFrame):
                    self.runs = getattr(self, 'runs', 0) + 1
                    await self.push_frame(LLMFullResponseStartFrame())
                    if self.runs > 1:
                        await self.push_frame(LLMTextFrame('Paris.'))
                        await self.push_frame(LLMFullResponseEndFrame())
                    return
                await self.push_frame(frame, direction)

        async def answer(question):
            return None  # the cloud failed
        events = []
        watch = StudioWatch(answer, timeout_s=0.1, on_event=lambda kind, detail: events.append(kind))
        context = LLMContext(messages=[{'role': 'user', 'content': 'What is the capital of France?'}])
        llm = SlowThenAnswer('hang')
        down, _ = await run_test(Pipeline([watch.before, llm, watch.after]),
                                 frames_to_send=[LLMContextFrame(context), SleepFrame(sleep=0.5)])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], [BRIDGE['en']])
        self.assertIn('Paris.', [f.text for f in down if isinstance(f, LLMTextFrame)])
        self.assertEqual(llm.runs, 2)
        self.assertEqual(events, ['fallback', 'retry'])

    async def test_retry_failing_too_says_sorry_in_the_question_language(self):
        async def answer(question):
            return None
        watch = StudioWatch(answer, timeout_s=0.1)
        context = LLMContext(messages=[{'role': 'user', 'content': '法国的首都是哪里？'}])
        down, _ = await run_test(Pipeline([watch.before, HangingLLM('error'), watch.after]),
                                 frames_to_send=[LLMContextFrame(context), SleepFrame(sleep=0.5)])
        spoken = [f.text for f in down if isinstance(f, TTSSpeakFrame)]
        self.assertEqual(spoken[0], BRIDGE['zh'])
        self.assertTrue(any('抱歉' in s for s in spoken[1:]), spoken)


class CloudKnownDownTests(unittest.IsolatedAsyncioTestCase):
    """Eval 2026-12-08 (Studio GPU shared with other jobs, agy signed out): the Studio's first word came at 4.04 s,
    the 4 s watch interrupted it for a cloud that could not answer, and the re-asked Studio queued behind the
    abandoned request: 6 turns ended with only "让我想一想". While the cloud is known to be down, the watch keeps the
    Studio's answer."""

    def test_lasting_failure_is_remembered(self):
        b = FakeBrain('', ok=False, error='auth')
        c = cloud(b)
        c.answer('Who won the game?', False, threading.Event())
        self.assertFalse(c.available())
        self.assertEqual(c.answer('And the score?', False, threading.Event()), '')
        self.assertEqual((len(b.asked), c.last_error), (1, 'down'))

    def test_timeout_is_not_lasting(self):
        c = cloud(FakeBrain('', ok=False, error='timeout'))
        c.answer('Who won the game?', False, threading.Event())
        self.assertTrue(c.available())

    async def watch(self, behaviour, cap_s=1.0):
        asked = []

        async def answer(question):
            asked.append(question)
            return 'From the cloud.'
        watch = StudioWatch(answer, timeout_s=0.1, cloud_ok=lambda: False, wait_cap_s=cap_s)
        context = LLMContext(messages=[{'role': 'user', 'content': '我的眼镜放在床头柜上了。'}])
        llm = HangingLLM(behaviour)
        down, _ = await run_test(Pipeline([watch.before, llm, watch.after]),
                                 frames_to_send=[LLMContextFrame(context), SleepFrame(sleep=0.6)])
        return asked, down, llm

    async def test_late_studio_answer_is_kept(self):
        asked, down, llm = await self.watch('late')
        self.assertEqual(asked, [])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], [BRIDGE['zh']])
        self.assertIn('late answer', [f.text for f in down if isinstance(f, LLMTextFrame)])
        self.assertEqual(llm.runs, 1)

    async def test_no_answer_by_the_cap_says_sorry(self):
        asked, down, _ = await self.watch('hang', cap_s=0.2)
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], [BRIDGE['zh'], SORRY['zh']])
        self.assertEqual(asked, [])

    async def test_tool_skips_the_bridge_and_answers_in_the_persons_language(self):
        llm, said = FakeLLM(), []

        async def say(text):
            said.append(text)
        c = cloud(FakeBrain('', ok=False, error='auth'))
        c.answer('x', False, threading.Event())
        register_slow_tools(llm, c, follow_up=lambda: False, say=say)
        p = Params(llm, {'question': 'What did we eat last night?'})
        p.context = LLMContext(messages=[{'role': 'user', 'content': '昨天晚上我们吃的什么？'}])
        await llm.handlers['ask_big_brain'](p)
        self.assertEqual(said, [])
        self.assertTrue(p.results[0][1].run_llm)
        self.assertIn('Mandarin', p.results[0][0])


class ReviewWatchTests(unittest.IsolatedAsyncioTestCase):
    """Review 2026-12-08: the retry after a failed cloud answer had no time limit, and a voice (TTS) error travelling
    upstream was taken for a Studio failure."""

    async def test_retry_that_hangs_ends_with_sorry(self):
        async def answer(question):
            return None
        watch = StudioWatch(answer, timeout_s=0.1, wait_cap_s=0.2)
        context = LLMContext(messages=[{'role': 'user', 'content': 'What is the capital of France?'}])
        down, _ = await run_test(Pipeline([watch.before, HangingLLM('hang'), watch.after]),
                                 frames_to_send=[LLMContextFrame(context), SleepFrame(sleep=0.6)])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], [BRIDGE['en'], SORRY['en']])

    async def test_voice_error_is_not_a_studio_failure(self):
        class FailingVoice(FrameProcessor):
            async def process_frame(self, frame, direction):
                await super().process_frame(frame, direction)
                if isinstance(frame, LLMTextFrame):
                    await self.push_frame(ErrorFrame('kokoro failed'), FrameDirection.UPSTREAM)
                await self.push_frame(frame, direction)
        asked = []

        async def answer(question):
            asked.append(question)
            return 'From the cloud.'
        watch = StudioWatch(answer, timeout_s=0.2)
        context = LLMContext(messages=[{'role': 'user', 'content': 'Is it raining?'}])
        down, _ = await run_test(Pipeline([watch.before, HangingLLM('answer'), watch.after, FailingVoice()]),
                                 frames_to_send=[LLMContextFrame(context), SleepFrame(sleep=0.4)])
        self.assertEqual(asked, [])
        self.assertEqual([f.text for f in down if isinstance(f, TTSSpeakFrame)], [])


class KnownDeadStudioTests(unittest.IsolatedAsyncioTestCase):
    """The backup brain (2026-12-14): while the MacBook is known to be down, don't wait on it first."""

    async def run_watch(self, studio_up, cloud_ok=lambda: True, timeout_s=10.0, cap_s=12.0, sleep=0.6):
        asked = []

        async def answer(question):
            asked.append(question)
            return 'From the cloud.'
        watch = StudioWatch(answer, timeout_s=timeout_s, cloud_ok=cloud_ok, wait_cap_s=cap_s, studio_up=studio_up)
        context = LLMContext(messages=[{'role': 'user', 'content': 'Why is the sky blue?'}])
        down, _ = await run_test(Pipeline([watch.before, HangingLLM('hang'), watch.after]),
                                 frames_to_send=[LLMContextFrame(context), SleepFrame(sleep=sleep)])
        watch.cancel()
        return asked, [f.text for f in down if isinstance(f, TTSSpeakFrame)]

    async def test_known_dead_studio_goes_to_cloud_at_once(self):
        asked, spoken = await self.run_watch(lambda: False)
        self.assertEqual(asked, ['Why is the sky blue?'])
        self.assertEqual(spoken, [BRIDGE['en'], 'From the cloud.'])

    async def test_studio_back_waits_as_before(self):
        asked, spoken = await self.run_watch(lambda: True, timeout_s=0.3, sleep=0.15)
        self.assertEqual((asked, spoken), ([], []))  # still inside the per-turn wait
        asked, spoken = await self.run_watch(lambda: True, timeout_s=0.3, sleep=0.6)
        self.assertEqual(spoken, [BRIDGE['en'], 'From the cloud.'])

    async def test_both_down_says_sorry_at_once(self):
        asked, spoken = await self.run_watch(lambda: False, cloud_ok=lambda: False)
        self.assertEqual((asked, spoken), ([], [SORRY['en']]))

    async def test_tool_continuation_still_waits(self):  # review: a cut-off continuation after the lights went on
        asked = []

        async def answer(question):
            asked.append(question)
            return 'From the cloud.'
        watch = StudioWatch(answer, timeout_s=10.0, studio_up=lambda: False)
        watch.start('Turn on the kitchen light', timeout_s=0.3)
        await asyncio.sleep(0.1)
        self.assertEqual(asked, [])
        watch.cancel()

    def test_backup_preamble_says_house_offline(self):
        from hollie_assistant.brain import preamble
        self.assertIn("couldn't reach the house controls", preamble(ServiceSettings()))
