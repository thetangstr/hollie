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
from hollie_pipecat.slow import BRIDGE, LOOK_BRIDGE, CloudBrain, StudioWatch, register_slow_tools


class FakeBrain:
    def __init__(self, text='Whales are mammals.', ok=True, error=''):
        self.reply, self.asked = BrainReply(ok, text, 'conv1', error), []

    def ask(self, question, frame, conversation, cancel):
        self.asked.append((question, frame, conversation))
        return self.reply


class FakeUsage:
    def __init__(self, allows=True):
        self._allows, self.stale = allows, 0

    def allows(self):
        return self._allows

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

    def test_usage_closed(self):
        b = FakeBrain()
        self.assertEqual(cloud(b, FakeUsage(False)).answer('q', False, threading.Event()), PHRASES['reserve'])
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
