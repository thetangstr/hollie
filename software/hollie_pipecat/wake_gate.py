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
                                   UserStartedSpeakingFrame, UserStoppedSpeakingFrame, VADUserStartedSpeakingFrame,
                                   VADUserStoppedSpeakingFrame)
from pipecat.processors.frame_processor import FrameProcessor


log = logging.getLogger('hollie_pipecat')
UNHEARD_SKIP_S = 1.2  # after a wake, the wake word's tail and the chime's echo peak at 2700-5000 (traces 2026-12-11)


class WakeGate(FrameProcessor):
    def __init__(self, detect, *, clock=time.monotonic, follow_up_s=15.0, echo_tail_s=1.5, pre_roll_s=0.5,
                 turn_cap_s=300.0, refractory_s=2.0, listen_s=8.0, hold_s=8.0, tool_hold_s=45.0,
                 on_wake=lambda: None, on_vad=None, keep_open=lambda: False, on_unheard=None, on_reply_done=None,
                 **kwargs):
        super().__init__(**kwargs)
        self.on_reply_done = on_reply_done  # after her reply (not a clarifying question): the brain-health notice
        self.keep_open = keep_open  # live mode: the follow-up window stays open until the conversation ends
        # a listening window closed with no question accepted: on_unheard(loudest sample after the wake word and chime,
        # whether speech detection fired)
        self.on_unheard, self._accepted, self._detected, self._listen_peak = on_unheard, True, False, 0
        self.detect, self.clock = detect, clock
        self.follow_up_s, self.echo_tail_s, self.pre_roll_s = follow_up_s, echo_tail_s, pre_roll_s
        self.on_wake, self.on_vad = on_wake, on_vad  # on_wake plays the chime
        self.turn_cap_s, self.refractory_s = turn_cap_s, refractory_s
        self.turn_started, self.last_wake = 0.0, float('-inf')
        self.listen_s, self.listen_ends = listen_s, 0.0  # woken but nothing said (or answered): back to idle
        # while an accepted question is being answered, the room is not heard (its speech would start a new turn
        # and cancel her answer); her own speech ends the hold, so "stop" and the wake word still work
        self.hold_s, self.tool_hold_s = hold_s, tool_hold_s
        self.hold_until, self.tools_until, self.tools_running = 0.0, 0.0, 0
        self.listen_requested = self.stop_requested = False
        self.mute_until = 0.0
        self._relisten = False
        self._relisten_follow_up = False
        self._relisten_reply = False  # the question ended a reply (not a clarifying "Yes?")
        self.state, self.follow_up, self.user_speaking = 'idle', False, False
        self.vad_active = False  # the speech detector hears someone (it also runs while she speaks)
        self.window_ends = 0.0
        self.pre_roll = deque()  # (duration_s, frame) heard while idle, so speech right after the wake isn't lost
        # what got through, for the after-wake trace (2026-12-11: heard the wake word, then nothing)
        self.trace = {'passed': 0, 'silenced': 0, 'peak': 0, 'vad_start': 0, 'vad_stop': 0}

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            await self._audio(frame, direction)
            return
        if isinstance(frame, VADUserStartedSpeakingFrame):
            self.trace['vad_start'] += 1
            self._detected = self.vad_active = True
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self.trace['vad_stop'] += 1
            self.vad_active = False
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
            if self._relisten:
                self._relisten = False
                self.state, self.follow_up = 'listening', self._relisten_follow_up
                if self._relisten_reply and self.on_reply_done is not None:
                    self.on_reply_done()  # a reply that asked something is still a reply (the brain-health notice)
                self.listen_ends = self.clock() + self.listen_s
            elif self.state == 'speaking':  # not after a wake word spoken over her: that turn stays woken
                self._open_window()
                if (self.user_speaking or self.vad_active) and self.state == 'idle':
                    # someone was talking over her as she stopped (follow-up listening off): hear them out, then
                    # sleep. Their turn may start just after this (UserStartedSpeakingFrame), hence the second.
                    self.state, self.window_ends = 'follow_up', self.clock() + 1.0
                elif self.on_reply_done is not None:
                    self.on_reply_done()
        elif isinstance(frame, UserStartedSpeakingFrame):
            self.user_speaking, self.turn_started = True, self.clock()
            if self.on_vad is not None:
                self.on_vad(True)
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self.user_speaking = False
            if self.on_vad is not None:
                self.on_vad(False)
            self.listen_ends = self.clock() + self.listen_s
            self._expire()
        await self.push_frame(frame, direction)

    def request_listen(self):
        """Listen as if the wake word was heard (state/listen.request, used by recording sessions and checks)."""
        self.listen_requested = True

    def request_stop(self):
        """Stop her and go to sleep (the dashboard's Stop button): acted on with the next microphone frame."""
        self.stop_requested = True

    def close_window(self):
        """Speech in the follow-up window was judged not for her: back to idle (the wake word still works). While the
        person is still speaking the audio keeps flowing, so speech detection hears the end of the utterance (going
        idle mid-utterance left it stuck on "speaking" and every later wake word unheard); it closes when they stop."""
        if self.state == 'follow_up' and not self.keep_open():
            self.window_ends = float('-inf')
            self._expire()

    def expect_reply(self, follow_up=False, reply=False):
        """Listen after clarification, preserving whether the original speech had wake authority."""
        self._relisten = True
        self._relisten_follow_up = follow_up
        self._relisten_reply = reply
        self.answered()  # she asked "Yes?"

    def hold_on(self):
        """"Wait" / "hold on" over her: once she stops, listen for what comes next (never wake-word authority)."""
        if self.state == 'speaking':
            self.expect_reply(follow_up=True)
        else:
            self.state, self.follow_up, self._accepted = 'listening', True, True
            self.listen_ends = self.clock() + self.listen_s

    def hold(self):
        """A question was accepted: until Hollie speaks (or hold_s passes), pass silence instead of the room."""
        self.hold_until = self.clock() + self.hold_s
        self.answered()

    def answered(self):
        """Something heard after the wake was taken up (sent to the model, asked "Yes?", or a fast path like "stop"): the
        listening window closing now is not "nothing heard"."""
        self._accepted = True

    def mute_for(self, seconds):
        """Quiet / DND mode: ignore spoken wake words until time expires or manual listen."""
        self.mute_until = self.clock() + max(0.0, float(seconds))

    def unmute(self):
        self.mute_until = 0.0

    def muted(self):
        return self.clock() < self.mute_until

    def stopped(self):
        """Told to stop: asleep until the next wake word, with no follow-up window and no clarification (the room talk
        after "Hey Hollie, stop" became her next question). Like close_window, audio flows until the person stops
        speaking, so speech detection hears the end of the utterance."""
        self.answered()
        self._relisten = self._relisten_follow_up = False
        self.hold_until = self.tools_until = 0.0
        self.state, self.listen_ends = 'listening', float('-inf')
        self._expire()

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
        if self.user_speaking or (self.state == 'follow_up' and self.keep_open()):
            return
        if (self.state == 'follow_up' and self.clock() > self.window_ends) or (
                self.state == 'listening' and self.clock() > self.listen_ends):
            if self.state == 'listening' and not self._accepted:
                self._accepted = True
                if self.on_unheard is not None:
                    self.on_unheard(self._listen_peak, self._detected)
            self.state = 'idle'

    async def _audio(self, frame, direction):
        self._expire()
        if self.stop_requested:
            self.stop_requested = False
            await self.broadcast_interruption()
            self.stopped()
        detected = self.detect(frame.audio)
        manual = self.listen_requested
        self.listen_requested = False
        if manual:
            self.mute_until = 0.0
        woke = manual or (not self.muted() and detected and self.clock() - self.last_wake >= self.refractory_s)
        if self.state == 'idle':
            self._remember(frame)
        if woke:
            await self._wake(frame, direction)
        elif self.state != 'idle':
            if self._held() or (self.user_speaking and self.clock() - self.turn_started > self.turn_cap_s):
                # She is answering, or this deliberately bounded capture has reached its limit.
                frame = InputAudioRawFrame(audio=bytes(len(frame.audio)), sample_rate=frame.sample_rate,
                                           num_channels=frame.num_channels)
                self.trace['silenced'] += 1
            else:
                self.trace['peak'] = max(self.trace['peak'], max(memoryview(frame.audio).cast('h'), default=0))
                if self.state == 'listening' and self.clock() - self.last_wake >= UNHEARD_SKIP_S:
                    samples = memoryview(frame.audio).cast('h')
                    self._listen_peak = max(self._listen_peak, max(samples, default=0), -min(samples, default=0))
            self.trace['passed'] += 1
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
        self._relisten = self._relisten_follow_up = False  # a fresh wake supersedes an interrupted clarification
        # A cloud/tool answer may still be pending after its bridge has finished,
        # even if the follow-up window has expired back to idle.
        await self.broadcast_interruption()
        was_idle = self.state == 'idle'
        self.state, self.follow_up = 'listening', False
        self._accepted, self._detected, self._listen_peak = False, False, 0
        self.on_wake()  # through the pipeline the chime would count as Hollie speaking, and block the question
        if was_idle:
            for _, earlier in self.pre_roll:
                await self.push_frame(earlier, direction)
        else:
            await self.push_frame(frame, direction)
        self.pre_roll.clear()
