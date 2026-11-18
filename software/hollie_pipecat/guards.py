"""Conversation guards: a short memory window, no claimed house actions, and the keyword fast paths (stop, timer,
status) answered without the model."""
import time

from pipecat.frames.frames import (BotStoppedSpeakingFrame, LLMContextFrame, LLMFullResponseEndFrame,
                                   LLMFullResponseStartFrame, LLMTextFrame, TranscriptionFrame, TTSSpeakFrame)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from hollie_assistant.router import route
from hollie_assistant.service import CLAIM, PHRASES

CHINESE_STOP = ('停', '停下', '别说了', '算了')
SENTENCE_END = '.!?。！？'


def trim_history(messages, now, last_at, keep=3, gap_s=30):
    """System messages plus the last `keep` exchanges (a user message and the replies and tool messages after it).
    After a gap of more than gap_s since the last answer, nothing but the system messages: no memory by the back door."""
    system = [m for m in messages if m.get('role') == 'system']
    if last_at is None or now - last_at > gap_s:
        return system
    exchanges = []
    for m in messages:
        if m.get('role') == 'system':
            continue
        if m.get('role') == 'user' or not exchanges:
            exchanges.append([])
        exchanges[-1].append(m)
    return system + [m for ex in exchanges[-keep:] for m in ex]


class HistoryWindow(FrameProcessor):
    """Before the LLM: trims the context's history; the newest user message always stays."""

    def __init__(self, clock=time.monotonic, keep=3, gap_s=30, **kwargs):
        super().__init__(**kwargs)
        self.clock, self.keep, self.gap_s = clock, keep, gap_s
        self.last_at, self._context = None, None

    def recent(self):
        """The (question, answer) pairs still in memory right now, the answer just given included: for the cloud
        brain's note and the "said to me?" gate."""
        if self._context is None:
            return []
        return _pairs(trim_history(self._context.get_messages(), self.clock(), self.last_at, self.keep, self.gap_s))

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, BotStoppedSpeakingFrame):
            self.last_at = self.clock()
        elif isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            messages = frame.context.get_messages()
            if messages and messages[-1].get('role') == 'user':
                kept = trim_history(messages[:-1], self.clock(), self.last_at, self.keep, self.gap_s)
                frame.context.set_messages(kept + [messages[-1]])
            self._context = frame.context
        await self.push_frame(frame, direction)


def _pairs(messages):
    out, question = [], None
    for m in messages:
        if m.get('role') == 'user':
            question = m.get('content')
        elif (m.get('role') == 'assistant' and isinstance(m.get('content'), str) and m['content']
              and question is not None):  # her own words only: a tool's raw result (calendar lines) is not an answer
            out.append((question, m['content']))
            question = None
    return out


class ClaimGuard(FrameProcessor):
    """After the LLM: holds the reply a sentence at a time; a sentence saying a house action was done (only
    control_home does them, and its words don't pass through here) replaces the rest of the reply."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.buffer, self.blocked = '', False

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self.buffer, self.blocked = '', False
        elif isinstance(frame, LLMTextFrame) and direction == FrameDirection.DOWNSTREAM:
            if not self.blocked:
                self.buffer += frame.text
                await self._flush(final=False)
            return
        elif isinstance(frame, LLMFullResponseEndFrame):
            await self._flush(final=True)
        await self.push_frame(frame, direction)

    async def _flush(self, final):
        cut = len(self.buffer) if final else max(self.buffer.rfind(c) for c in SENTENCE_END) + 1
        done, self.buffer = self.buffer[:cut], self.buffer[cut:]
        if not done or self.blocked:
            return
        if CLAIM.search(done):
            self.blocked = True
            await self.push_frame(LLMTextFrame(PHRASES['home_unclear']))
        else:
            await self.push_frame(LLMTextFrame(done))


class FastPaths(FrameProcessor):
    """After the follow-up gate, before the conversation: stop, the kitchen timer and "are you there" never reach the
    model. Calendar and camera questions go on to the model, which calls its tools."""

    def __init__(self, timer, **kwargs):
        super().__init__(**kwargs)
        self.timer = timer

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if not isinstance(frame, TranscriptionFrame):
            await self.push_frame(frame, direction)
            return
        kind = route(frame.text).kind
        if kind == 'stop' or frame.text.strip(' 。！!.，,') in CHINESE_STOP:
            await self.broadcast_interruption()
        elif kind == 'timer':
            await self.push_frame(TTSSpeakFrame(self.timer.handle(frame.text)))
        elif kind == 'status':
            await self.push_frame(TTSSpeakFrame(PHRASES['status_ok']))
        else:
            await self.push_frame(frame, direction)
