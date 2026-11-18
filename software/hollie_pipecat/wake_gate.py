"""The wake gate: microphone audio reaches the rest of the pipeline only after "Hey Hollie", during her speech (so
"stop" and the wake word can interrupt her) and in the follow-up window after she finishes speaking.

States: idle (dropping audio), listening (woken), speaking (Hollie talking), follow_up (window after she spoke).
`follow_up` is True from the moment she finishes speaking until the next wake word: speech in that time was not
addressed to her by name.
"""
from collections import deque
import logging
import time

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, FunctionCallCancelFrame,
                                   FunctionCallInProgressFrame, FunctionCallResultFrame, InputAudioRawFrame,
                                   UserStartedSpeakingFrame, UserStoppedSpeakingFrame)
from pipecat.processors.frame_processor import FrameProcessor


log = logging.getLogger('hollie_pipecat')


class WakeGate(FrameProcessor):
    def __init__(self, detect, *, clock=time.monotonic, follow_up_s=15.0, echo_tail_s=1.5, pre_roll_s=0.5,
                 turn_cap_s=30.0, refractory_s=2.0, listen_s=8.0, hold_s=8.0, tool_hold_s=45.0,
                 on_wake=lambda: None, **kwargs):
        super().__init__(**kwargs)
        self.detect, self.clock = detect, clock
        self.follow_up_s, self.echo_tail_s, self.pre_roll_s = follow_up_s, echo_tail_s, pre_roll_s
        self.on_wake, self.turn_cap_s, self.refractory_s = on_wake, turn_cap_s, refractory_s  # on_wake plays the chime
        self.turn_started, self.last_wake = 0.0, float('-inf')
        self.listen_s, self.listen_ends = listen_s, 0.0  # woken but nothing said (or answered): back to idle
        # while an accepted question is being answered, the room is not heard (its speech would start a new turn
        # and cancel her answer); her own speech ends the hold, so "stop" and the wake word still work
        self.hold_s, self.tool_hold_s = hold_s, tool_hold_s
        self.hold_until, self.tools_until, self.tools_running = 0.0, 0.0, 0
        self.listen_requested = False
        self.state, self.follow_up, self.user_speaking = 'idle', False, False
        self.window_ends = 0.0
        self.pre_roll = deque()  # (duration_s, frame) heard while idle, so speech right after the wake isn't lost

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            await self._audio(frame, direction)
            return
        if isinstance(frame, BotStartedSpeakingFrame):
            self.state, self.hold_until = 'speaking', 0.0
        elif isinstance(frame, FunctionCallInProgressFrame):
            self.tools_running, self.tools_until = self.tools_running + 1, self.clock() + self.tool_hold_s
        elif isinstance(frame, (FunctionCallResultFrame, FunctionCallCancelFrame)):
            self.tools_running = max(0, self.tools_running - 1)
            if isinstance(frame, FunctionCallResultFrame):
                self.hold()  # the model now words its answer from the result
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self.hold_until = 0.0
            if self.state == 'speaking':  # not after a wake word spoken over her: that turn stays woken
                self._open_window()
        elif isinstance(frame, UserStartedSpeakingFrame):
            self.user_speaking, self.turn_started = True, self.clock()
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self.user_speaking = False
            self.listen_ends = self.clock() + self.listen_s
            self._expire()
        await self.push_frame(frame, direction)

    def request_listen(self):
        """Listen as if the wake word was heard (state/listen.request, used by recording sessions and checks)."""
        self.listen_requested = True

    def hold(self):
        """A question was accepted: until Hollie speaks (or hold_s passes), pass silence instead of the room."""
        self.hold_until = self.clock() + self.hold_s

    def _held(self):
        now = self.clock()
        return self.state != 'speaking' and (now < self.hold_until or (self.tools_running and now < self.tools_until))

    def _open_window(self):
        self.follow_up = True  # until the next wake word, nothing she hears was addressed to her by name
        if self.follow_up_s > 0:
            self.state, self.window_ends = 'follow_up', self.clock() + self.echo_tail_s + self.follow_up_s
        else:
            self.state = 'idle'

    def _expire(self):
        if self.user_speaking:
            return
        if (self.state == 'follow_up' and self.clock() > self.window_ends) or (
                self.state == 'listening' and self.clock() > self.listen_ends):
            self.state = 'idle'

    async def _audio(self, frame, direction):
        self._expire()
        detected = self.detect(frame.audio)
        manual = self.listen_requested
        self.listen_requested = False
        woke = manual or (detected and self.clock() - self.last_wake >= self.refractory_s)
        if self.state == 'idle':
            self._remember(frame)
        if woke:
            await self._wake(frame, direction)
        elif self.state != 'idle':
            if self._held() or (self.user_speaking and self.clock() - self.turn_started > self.turn_cap_s):
                # she is answering, or a turn this long is a TV or a monologue: silence lets the turn end
                frame = InputAudioRawFrame(audio=bytes(len(frame.audio)), sample_rate=frame.sample_rate,
                                           num_channels=frame.num_channels)
            await self.push_frame(frame, direction)

    def _remember(self, frame):
        seconds = len(frame.audio) / (2 * frame.num_channels * frame.sample_rate)
        self.pre_roll.append((seconds, frame))
        while sum(s for s, _ in self.pre_roll) > self.pre_roll_s + 1e-9:
            self.pre_roll.popleft()

    async def _wake(self, frame, direction):
        log.info('wake state=%s', self.state)
        self.last_wake = self.clock()
        self.listen_ends = self.last_wake + self.listen_s
        self.hold_until = self.tools_until = 0.0
        if self.state == 'speaking':
            await self.broadcast_interruption()
        was_idle = self.state == 'idle'
        self.state, self.follow_up = 'listening', False
        self.on_wake()  # through the pipeline the chime would count as Hollie speaking, and block the question
        if was_idle:
            for _, earlier in self.pre_roll:
                await self.push_frame(earlier, direction)
        else:
            await self.push_frame(frame, direction)
        self.pre_roll.clear()
