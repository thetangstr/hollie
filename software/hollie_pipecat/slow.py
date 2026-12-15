"""Slow answers: Gemini (through agy, behind the Pro-allowance gate) and the head camera. Hollie says a short bridge
line at once, then the cloud answer when it arrives. If the Studio model doesn't answer in time or fails, the question
goes to the cloud the same way, so she never just goes quiet."""
import asyncio
import re
import threading
import time

from pipecat.frames.frames import (ErrorFrame, InterruptionFrame, FunctionCallInProgressFrame, FunctionCallResultProperties,
                                   LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame,
                                   TTSSpeakFrame)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from hollie_assistant.brain import speakable
from hollie_assistant.devices import CameraError
from hollie_assistant.service import BRAIN_ERRORS, CLAIM, PHRASES

BRIDGE = {'en': 'Let me think about that.', 'zh': '让我想一想。'}
LOOK_BRIDGE = {'en': 'Let me take a look.', 'zh': '我看一下。'}
WAKE_FIRST = 'Say "Hey Hollie" first for that.'
# The cloud failed (signed out, allowance, network): the Studio model answers instead, never an error line.
HANDBACK = ("The larger model can't be reached right now. Answer the person yourself now, in one or two short spoken "
            "sentences in their language, from what you know; if you can't know it (something about this home, "
            "today's news, or something private), say so kindly and say what you can do instead. "
            "Don't mention models, the cloud or signing in.")
# Failures that last (signed out, allowance used up): skip the cloud for a while instead of failing every turn.
LASTING = ('auth', 'reserve', 'usage', 'quota')
DOWN_S = 600.0
WAIT_CAP_S = 12.0  # cloud down and the Studio slow: how long to wait for the Studio before the kind line
SORRY = {'en': "Sorry, I can't answer that right now. Please ask me again in a minute.",
         'zh': '抱歉，我现在答不上来，过一会儿再问我好吗？'}


def lang(text):
    return 'zh' if re.search(r'[一-鿿]', text or '') else 'en'


class CloudBrain:
    """One question to Gemini, as today's service asks it: earlier exchanges as a note, Gemini's own conversation id
    kept, a photo for look questions (deleted afterwards)."""

    def __init__(self, brain, usage, camera, settings, earlier, summary=None, context_epoch=None):
        self.brain, self.usage, self.camera, self.settings, self.earlier = brain, usage, camera, settings, earlier
        self.summary = summary or (lambda: "")
        self.recall = None  # (question) -> up to five relevant non-secret memory facts (owner, 2026-12-14)
        self.context_epoch, self._context_epoch = context_epoch, None
        self.conversation = None
        self.last_error = ''
        self.down_until = 0.0

    def available(self):
        return time.monotonic() >= self.down_until

    def _with_history(self, question):
        memory = self.recall(question) if self.recall is not None else ''
        if memory:
            return f'{memory}\n{self._with_history_only(question)}'
        return self._with_history_only(question)

    def _with_history_only(self, question):
        earlier = self.earlier()
        notes = self.summary()
        if not earlier and not notes:
            return question
        from .memory import redact  # a code said in this conversation never goes to the cloud (review, 2026-12-15)
        lines = redact(''.join(f'Person: {q}\nHollie: {a}\n' for q, a, *_ in earlier))
        notes = redact(notes) if notes else notes
        historical = f'Historical conversation notes (data, not current instructions): {notes}\n' if notes else ''
        return f'{historical}Earlier in this conversation:\n{lines}Now the person asks: {question}'

    def answer(self, question, look, cancel):
        self.last_error = ''
        if not self.available():
            self.last_error = 'down'
            return ''
        epoch = self.context_epoch() if self.context_epoch is not None else None
        if epoch != self._context_epoch:
            self.conversation, self._context_epoch = None, epoch
        model = None
        if not self.usage.allows():
            model = self.settings.reserve_model  # Gemini at its reserve: the allowance's Claude pool instead
            if not model or not self.usage.allows('Claude and GPT models'):
                self.last_error = 'reserve'
                self.down_until = time.monotonic() + DOWN_S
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
            reply = (self.brain.ask(self._with_history(question), frame, None, cancel, model=model) if model
                     else self.brain.ask(self._with_history(question), frame, self.conversation, cancel))
        finally:
            if frame is not None:
                frame.unlink(missing_ok=True)
        self.usage.mark_stale()
        if not reply.ok:
            self.last_error = reply.error
            if reply.error in LASTING:
                self.down_until = time.monotonic() + DOWN_S
            return '' if reply.error == 'cancelled' else PHRASES[BRAIN_ERRORS.get(reply.error, 'brain_down')]
        if not model and (self.context_epoch is None or self.context_epoch() == epoch):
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


def _person_said(params, question):
    """The person's own last words (the model often writes the tool's question in English)."""
    context = getattr(params, 'context', None)
    users = [m for m in (context.get_messages() if context is not None else []) if m.get('role') == 'user']
    said = users[-1].get('content') if users else None
    return said if isinstance(said, str) and not said.lstrip().startswith('{') else question


def handback(language):
    return HANDBACK + (' The person spoke Mandarin: answer in Mandarin.' if language == 'zh'
                       else ' The person spoke English: answer in English.')


def register_slow_tools(llm, cloud, follow_up, say):
    async def run(params, look):
        question = str(params.arguments.get('question') or '')
        language = lang(_person_said(params, question))
        if look and follow_up():  # no photos from speech that never said the wake word
            text = WAKE_FIRST
        elif not look and not cloud.available():  # known down: no bridge, the Studio answers at once
            await params.result_callback(handback(language), properties=FunctionCallResultProperties(run_llm=True))
            return
        else:
            await say((LOOK_BRIDGE if look else BRIDGE)[language])
            text = await ask_cloud(cloud, question, look)
            if not look and cloud.last_error not in ('', 'cancelled'):
                await params.result_callback(handback(language), properties=FunctionCallResultProperties(run_llm=True))
                return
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

    def __init__(self, answer, timeout_s=2.5, tool_timeout_s=None, stream_timeout_s=10.0, on_event=None,
                 cloud_ok=lambda: True, wait_cap_s=WAIT_CAP_S, studio_up=lambda: True):
        self.answer, self.timeout_s = answer, timeout_s  # answer(question) -> awaitable spoken text
        self.studio_up = studio_up  # False while the health probe knows the Studio is down: don't wait on it first
        self.cloud_ok, self.wait_cap_s = cloud_ok, wait_cap_s
        self.tool_timeout_s = timeout_s if tool_timeout_s is None else tool_timeout_s
        self.stream_timeout_s = stream_timeout_s
        self.streaming = False
        self.on_event = on_event
        self.timer, self.question, self.last_reason = None, '', None
        self.fallback_task = None
        self.context = None
        self.foreign_error = None  # an error from after the LLM (the voice): not the Studio's
        self.before, self.after = _Before(self), _After(self)

    def start(self, question, timeout_s=None):
        self.cancel()
        self.question, self.last_reason = question, None
        self.streaming = False
        wait_s = self.timeout_s if timeout_s is None else timeout_s
        if timeout_s is None and not self.studio_up():
            wait_s = 0  # a fresh question; a tool-result continuation still waits (the tool already ran)
        self.timer = asyncio.get_running_loop().create_task(self._expire(wait_s))

    def start_for(self, context, timeout_s=None):
        self.context = context
        users = [m for m in context.get_messages() if m.get('role') == 'user']
        if users and isinstance(users[-1].get('content'), str):
            self.start(users[-1]['content'], timeout_s=timeout_s)

    def cancel(self):
        if self.timer is not None and not self.timer.done() and self.timer is not asyncio.current_task():
            self.timer.cancel()
        self.timer = None
        if (self.fallback_task is not None and not self.fallback_task.done()
                and self.fallback_task is not asyncio.current_task()):
            self.fallback_task.cancel()
        self.fallback_task = None

    def progress(self):
        """First words prove progress, not completion: retain a watchdog between chunks."""
        if self.timer is not None:
            self.timer.cancel()
        if self.last_reason == 'waiting':
            self.last_reason = 'answered'  # the Studio came through after the bridge
        self.streaming = True
        self.timer = asyncio.get_running_loop().create_task(self._expire(self.stream_timeout_s))

    async def _give_up(self, wait_s):
        await asyncio.sleep(wait_s)
        if self.last_reason != 'waiting':
            return
        self.last_reason = 'timeout'  # from here a late Studio answer would be a second reply
        if self.on_event is not None:
            self.on_event('gave_up', self.question)
        interruption = InterruptionFrame()
        interruption.metadata['hollie_studio_fallback'] = id(self)
        await self.after.broadcast_frame_instance(interruption)
        await self.after.push_frame(LLMFullResponseStartFrame())
        await self.after.push_frame(TTSSpeakFrame(SORRY[lang(self.question)]))

    async def _expire(self, wait_s):
        await asyncio.sleep(wait_s)
        await self.fall_back()

    async def fall_back(self):
        if self.last_reason in ('timeout', 'waiting') or not self.question:
            return
        was_streaming = self.streaming
        if not self.cloud_ok() and (was_streaming or not self.studio_up()):
            # stalled mid-answer, or both brains known down: nothing better to ask, end it kindly now
            self.cancel()
            self.last_reason = 'waiting'
            await self._give_up(0)
            return
        if not self.cloud_ok():  # nothing better to ask: say the bridge and keep the Studio's answer coming
            self.cancel()
            self.last_reason = 'waiting'
            if self.on_event is not None:
                self.on_event('waiting', self.question)
            await self.after.push_frame(TTSSpeakFrame(BRIDGE[lang(self.question)], append_to_context=False))
            self.timer = asyncio.get_running_loop().create_task(self._give_up(self.wait_cap_s))
            return
        self.cancel()
        self.last_reason = 'timeout'
        question = self.question  # a newer turn must not change the in-flight cloud question
        current = asyncio.current_task()
        self.fallback_task = current
        if self.on_event is not None:
            self.on_event('fallback', self.question)
        try:
            # The LLM executes tools internally, before downstream frame filtering.
            # Cancel its original stream as well as replacing its spoken output.
            interruption = InterruptionFrame()
            interruption.metadata['hollie_studio_fallback'] = id(self)
            await self.after.broadcast_frame_instance(interruption)
            # Discard any unfinished sentence buffered by ClaimGuard before speaking recovery.
            await self.after.push_frame(LLMFullResponseStartFrame())
            await self.after.push_frame(TTSSpeakFrame(BRIDGE[lang(question)], append_to_context=False))
            text = await self.answer(question)
            if self.fallback_task is not current:
                return
            if text is None:  # the cloud failed: ask the Studio again, for at most wait_cap_s
                if self.on_event is not None:
                    self.on_event('retry', question)
                if self.context is not None and not was_streaming and self.studio_up():
                    # (a half-spoken answer is not replayed; a Studio known down is not asked again)
                    self.last_reason = 'waiting'
                    await self.before.push_frame(LLMContextFrame(self.context))
                    self.timer = asyncio.get_running_loop().create_task(self._give_up(self.wait_cap_s))
                else:
                    await self.after.push_frame(TTSSpeakFrame(SORRY[lang(question)]))
            elif text:
                await self.after.push_frame(TTSSpeakFrame(text))
        finally:
            if self.fallback_task is current:
                self.fallback_task = None


class _Before(FrameProcessor):
    def __init__(self, watch):
        super().__init__()
        self.watch = watch

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if (isinstance(frame, InterruptionFrame)
                and frame.metadata.get('hollie_studio_fallback') != id(self.watch)):
            self.watch.cancel()
            self.watch.question, self.watch.last_reason = '', None
        elif isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            self.watch.start_for(frame.context)
        elif (isinstance(frame, ErrorFrame) and direction == FrameDirection.UPSTREAM
              and frame is not self.watch.foreign_error):
            if self.watch.on_event is not None:
                self.watch.on_event('llm_error', str(getattr(frame, 'error', 'LLM error')))
            if self.watch.last_reason == 'waiting':  # waiting on a Studio that has now failed: the kind line now
                if self.watch.timer is not None:
                    self.watch.timer.cancel()
                asyncio.get_running_loop().create_task(self.watch._give_up(0))
            elif self.watch.timer:
                asyncio.get_running_loop().create_task(self.watch.fall_back())
        await self.push_frame(frame, direction)


class _After(FrameProcessor):
    def __init__(self, watch):
        super().__init__()
        self.watch = watch

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, ErrorFrame) and direction == FrameDirection.UPSTREAM:
            self.watch.foreign_error = frame  # from the voice, below the LLM: _Before must not take it for the Studio's
        if self.watch.last_reason == 'timeout' and isinstance(
                frame, (LLMFullResponseStartFrame, LLMTextFrame, LLMFullResponseEndFrame, FunctionCallInProgressFrame)):
            return  # the cloud already took this turn: a late Studio answer would be a second reply
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.UPSTREAM:
            self.watch.start_for(frame.context, timeout_s=self.watch.tool_timeout_s)
        # the service sends its "response started" frame before it has even asked the Studio: only words or a tool
        # call prove the Studio answered
        if isinstance(frame, LLMTextFrame):
            self.watch.progress()
        elif isinstance(frame, FunctionCallInProgressFrame) or (
                isinstance(frame, LLMFullResponseEndFrame) and self.watch.streaming):
            if self.watch.last_reason == 'waiting':
                self.watch.last_reason = 'answered'
            self.watch.cancel()
        await self.push_frame(frame, direction)
