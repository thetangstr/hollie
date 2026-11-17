"""The wake gate: microphone audio reaches the rest of the pipeline only after "Hey Hollie", during her speech (so
"stop" and the wake word can interrupt her) and in the follow-up window after she finishes speaking.

States: idle (dropping audio), listening (woken), speaking (Hollie talking), follow_up (window after she spoke).
`follow_up` is True from the moment she finishes speaking until the next wake word: speech in that time was not
addressed to her by name.
"""
from collections import deque
import logging
import time

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, InputAudioRawFrame,
                                   OutputAudioRawFrame, UserStartedSpeakingFrame, UserStoppedSpeakingFrame)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor


log = logging.getLogger('hollie_pipecat')


class WakeGate(FrameProcessor):
    def __init__(self, detect, *, clock=time.monotonic, follow_up_s=15.0, echo_tail_s=1.5, pre_roll_s=0.5,
                 turn_cap_s=30.0, chime=b'', chime_rate=16000, **kwargs):
        super().__init__(**kwargs)
        self.detect, self.clock = detect, clock
        self.follow_up_s, self.echo_tail_s, self.pre_roll_s = follow_up_s, echo_tail_s, pre_roll_s
        self.chime, self.chime_rate, self.turn_cap_s = chime, chime_rate, turn_cap_s
        self.turn_started = 0.0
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
            self.state = 'speaking'
        elif isinstance(frame, BotStoppedSpeakingFrame) and self.state in ('speaking', 'listening'):
            self._open_window()
        elif isinstance(frame, UserStartedSpeakingFrame):
            self.user_speaking, self.turn_started = True, self.clock()
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self.user_speaking = False
            self._expire()
        await self.push_frame(frame, direction)

    def request_listen(self):
        """Listen as if the wake word was heard (state/listen.request, used by recording sessions and checks)."""
        self.listen_requested = True

    def _open_window(self):
        self.follow_up = True  # until the next wake word, nothing she hears was addressed to her by name
        if self.follow_up_s > 0:
            self.state, self.window_ends = 'follow_up', self.clock() + self.echo_tail_s + self.follow_up_s
        else:
            self.state = 'idle'

    def _expire(self):
        if self.state == 'follow_up' and not self.user_speaking and self.clock() > self.window_ends:
            self.state = 'idle'

    async def _audio(self, frame, direction):
        self._expire()
        woke = self.detect(frame.audio) or self.listen_requested
        self.listen_requested = False
        if self.state == 'idle':
            self._remember(frame)
        if woke:
            await self._wake(frame, direction)
        elif self.state != 'idle':
            if self.user_speaking and self.clock() - self.turn_started > self.turn_cap_s:
                # a turn this long is a TV or a monologue: silence lets the turn end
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
        if self.state == 'speaking':
            await self.broadcast_interruption()
        was_idle = self.state == 'idle'
        self.state, self.follow_up = 'listening', False
        if self.chime:
            await self.push_frame(OutputAudioRawFrame(audio=self.chime, sample_rate=self.chime_rate, num_channels=1),
                                  FrameDirection.DOWNSTREAM)
        if was_idle:
            for _, earlier in self.pre_roll:
                await self.push_frame(earlier, direction)
        else:
            await self.push_frame(frame, direction)
        self.pre_roll.clear()
