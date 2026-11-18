"""Slow answers: Gemini (through agy, behind the Pro-allowance gate) and the head camera. Hollie says a short bridge
line at once, then the cloud answer when it arrives. If the Studio model doesn't answer in time or fails, the question
goes to the cloud the same way, so she never just goes quiet."""
import asyncio
import re
import threading
import time

from pipecat.frames.frames import (ErrorFrame, FunctionCallInProgressFrame, FunctionCallResultProperties,
                                   LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame,
                                   TTSSpeakFrame)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from hollie_assistant.brain import speakable
from hollie_assistant.devices import CameraError
from hollie_assistant.service import BRAIN_ERRORS, CLAIM, PHRASES

BRIDGE = {'en': 'Let me think about that.', 'zh': '让我想一想。'}
LOOK_BRIDGE = {'en': 'Let me take a look.', 'zh': '我看一下。'}
WAKE_FIRST = 'Say "Hey Hollie" first for that.'


def lang(text):
    return 'zh' if re.search(r'[一-鿿]', text or '') else 'en'


class CloudBrain:
    """One question to Gemini, as today's service asks it: earlier exchanges as a note, Gemini's own conversation id
    kept, a photo for look questions (deleted afterwards)."""

    def __init__(self, brain, usage, camera, settings, earlier):
        self.brain, self.usage, self.camera, self.settings, self.earlier = brain, usage, camera, settings, earlier
        self.conversation = None
        self.last_error = ''

    def _with_history(self, question):
        earlier = self.earlier()
        if not earlier:
            return question
        lines = ''.join(f'Person: {q}\nHollie: {a}\n' for q, a, *_ in earlier)
        return f'Earlier in this conversation:\n{lines}Now the person asks: {question}'

    def answer(self, question, look, cancel):
        self.last_error = ''
        if not self.usage.allows():
            self.last_error = 'reserve'
            return PHRASES['reserve']
        frame = None
        try:
            if look:
                self.settings.work_dir.mkdir(parents=True, exist_ok=True)
                frame = self.settings.work_dir/f'frame-{time.time_ns()}.jpg'
                try:
                    self.camera(frame)
                except CameraError as exc:
                    self.last_error = str(exc)
                    return PHRASES['camera']
            reply = self.brain.ask(self._with_history(question), frame, self.conversation, cancel)
        finally:
            if frame is not None:
                frame.unlink(missing_ok=True)
        self.usage.mark_stale()
        if not reply.ok:
            self.last_error = reply.error
            return '' if reply.error == 'cancelled' else PHRASES[BRAIN_ERRORS.get(reply.error, 'brain_down')]
        self.conversation = reply.conversation_id or self.conversation
        text = speakable(reply.text)
        return PHRASES['home_unclear'] if CLAIM.search(text) else text  # only control_home does house actions


async def ask_cloud(cloud, question, look):
    """Run agy in a thread; cancelling the task (an interruption) kills it."""
    cancel = threading.Event()
    try:
        return await asyncio.to_thread(cloud.answer, question, look, cancel)
    except asyncio.CancelledError:
        cancel.set()
        raise


def register_slow_tools(llm, cloud, follow_up, say):
    async def run(params, look):
        question = str(params.arguments.get('question') or '')
        if look and follow_up():  # no photos from speech that never said the wake word
            text = WAKE_FIRST
        else:
            await say((LOOK_BRIDGE if look else BRIDGE)[lang(question)])
            text = await ask_cloud(cloud, question, look)
        if text:
            await params.llm.push_frame(TTSSpeakFrame(text))
        await params.result_callback(text, properties=FunctionCallResultProperties(run_llm=False))

    async def ask_big_brain(params):
        await run(params, look=False)

    async def look(params):
        await run(params, look=True)

    llm.register_function('ask_big_brain', ask_big_brain, cancel_on_interruption=True)
    llm.register_function('look', look, cancel_on_interruption=True)


class StudioWatch:
    """Two processors around the fast LLM. `before` starts a timer when a turn's context goes to the LLM (and hears
    the LLM's errors, which travel upstream); `after` stops it at the LLM's first words or tool call. If the
    timer runs out or the LLM fails, `after` speaks the bridge and the cloud answer instead."""

    def __init__(self, answer, timeout_s=2.5):
        self.answer, self.timeout_s = answer, timeout_s  # answer(question) -> awaitable spoken text
        self.timer, self.question, self.last_reason = None, '', None
        self.before, self.after = _Before(self), _After(self)

    def start(self, question):
        self.cancel()
        self.question, self.last_reason = question, None
        self.timer = asyncio.get_running_loop().create_task(self._expire())

    def start_for(self, context):
        users = [m for m in context.get_messages() if m.get('role') == 'user']
        if users and isinstance(users[-1].get('content'), str):
            self.start(users[-1]['content'])

    def cancel(self):
        if self.timer is not None and not self.timer.done() and self.timer is not asyncio.current_task():
            self.timer.cancel()
        self.timer = None

    async def _expire(self):
        await asyncio.sleep(self.timeout_s)
        await self.fall_back()

    async def fall_back(self):
        if self.last_reason == 'timeout' or not self.question:
            return
        self.cancel()
        self.last_reason = 'timeout'
        await self.after.push_frame(TTSSpeakFrame(BRIDGE[lang(self.question)]))
        text = await self.answer(self.question)
        if text:
            await self.after.push_frame(TTSSpeakFrame(text))


class _Before(FrameProcessor):
    def __init__(self, watch):
        super().__init__()
        self.watch = watch

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            self.watch.start_for(frame.context)
        elif isinstance(frame, ErrorFrame) and direction == FrameDirection.UPSTREAM and self.watch.timer:
            asyncio.get_running_loop().create_task(self.watch.fall_back())
        await self.push_frame(frame, direction)


class _After(FrameProcessor):
    def __init__(self, watch):
        super().__init__()
        self.watch = watch

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if self.watch.last_reason == 'timeout' and isinstance(
                frame, (LLMFullResponseStartFrame, LLMTextFrame, LLMFullResponseEndFrame, FunctionCallInProgressFrame)):
            return  # the cloud already took this turn: a late Studio answer would be a second reply
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.UPSTREAM:
            self.watch.start_for(frame.context)  # a tool result going back up to the model for the wording
        # the service sends its "response started" frame before it has even asked the Studio: only words or a tool
        # call prove the Studio answered
        if isinstance(frame, (LLMTextFrame, FunctionCallInProgressFrame)):
            self.watch.cancel()
        await self.push_frame(frame, direction)
