"""What Hollie keeps about each turn. Normal use: where it went, why, and how long it took (no words, no audio).
Test sessions (debug_hearing on, or the state/record-only file): the words too, and with record-only the audio of every
capture, with no reply. Everything stays on the M1."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time

from pipecat.frames.frames import (BotStartedSpeakingFrame, FunctionCallsStartedFrame, InputAudioRawFrame,
                                   LLMContextFrame, TranscriptionFrame, VADUserStoppedSpeakingFrame)
from pipecat.processors.frame_processor import FrameProcessor

REASONS = ('answered', 'handoff', 'timeout', 'gate_silent', 'gate_ask', 'fast_path')


class TurnLog:
    def __init__(self, path, words, clock=time.time):
        self.path, self.words, self.clock = Path(path), words, clock

    def turn(self, route, tool, reason, follow_up, timings, text=None, answer=None):
        if reason not in REASONS and not reason.startswith('tool:'):
            raise ValueError(f'unknown turn reason {reason!r}')
        line = {'at': datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec='seconds'),
                'route': route, 'tool': tool, 'reason': reason, 'follow_up': follow_up, **timings}
        if self.words():
            line.update(text=text, answer=answer)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a') as f:
            f.write(json.dumps(line, ensure_ascii=False) + '\n')


class AnswerLog(FrameProcessor):
    """Before the LLM: one turn-log line per answered question, written at Hollie's first sound (the question goes
    down to the LLM here; tool calls and her speech come back up)."""

    def __init__(self, turns, follow_up, clock=time.monotonic, on_tool=None, **kwargs):
        super().__init__(**kwargs)
        self.turns, self.follow_up, self.clock, self.on_tool = turns, follow_up, clock, on_tool
        self.pending = None  # [asked at, follow-up?, question, tool, speech ended at]
        self.spoke_until = None  # when the person's latest speech ended (the VAD's stop, less its silence wait)

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, VADUserStoppedSpeakingFrame):
            self.spoke_until = self.clock() - frame.stop_secs
        elif isinstance(frame, LLMContextFrame):
            messages = frame.context.get_messages()
            if messages and messages[-1].get('role') == 'user':
                self.pending = [self.clock(), self.follow_up(), messages[-1].get('content'), None, self.spoke_until]
                self.spoke_until = None  # each stretch of speech times one question
        elif isinstance(frame, FunctionCallsStartedFrame):
            if frame.function_calls:
                if self.pending:
                    self.pending[3] = frame.function_calls[0].function_name
                if self.on_tool is not None:
                    for call in frame.function_calls:
                        self.on_tool(call.function_name, getattr(call, 'arguments', None))
        elif isinstance(frame, BotStartedSpeakingFrame) and self.pending:
            asked, follow_up, text, tool, spoke_until = self.pending
            self.pending = None
            timings = {'llm_to_sound_s': round(self.clock() - asked, 2)}
            if spoke_until is not None:  # what the person waits: speech detection and transcription included
                timings['speech_to_sound_s'] = round(self.clock() - spoke_until, 2)
            self.turns.turn('follow_up' if follow_up else 'woken', tool, f'tool:{tool}' if tool else 'answered',
                            follow_up, timings, text=text)
        await self.push_frame(frame, direction)


class RecordOnly(FrameProcessor):
    """After speech-to-text. While the flag file exists, each capture (the audio heard while listening, with its
    transcript, or none) goes to the hearing log, and nothing is answered."""

    def __init__(self, flag, hearing, active, **kwargs):
        super().__init__(**kwargs)
        self.flag, self.hearing, self.active = Path(flag), hearing, active
        self.audio = bytearray()

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if not self.flag.exists():
            self.audio.clear()
            await self.push_frame(frame, direction)
            return
        if isinstance(frame, InputAudioRawFrame):
            if self.active():
                self.audio += frame.audio
            elif self.audio:
                self._keep('')
            await self.push_frame(frame, direction)
        elif isinstance(frame, TranscriptionFrame):
            self._keep(frame.text)  # dropped: never answered
        else:
            await self.push_frame(frame, direction)

    def _keep(self, text):
        self.hearing.record(bytes(self.audio), text, 'record-only')
        self.audio.clear()


class SessionRecorder(FrameProcessor):
    """Test sessions only: the whole microphone stream (after echo cancelling) as session-<t>/mic.wav, what the
    speaker played as speaker.wav (16 kHz, via write_speaker), and the turn events with their position in the mic
    stream, so a session can be replayed and labelled offline."""
    EVENTS = ('UserStartedSpeakingFrame', 'UserStoppedSpeakingFrame', 'BotStartedSpeakingFrame',
              'BotStoppedSpeakingFrame', 'VADUserStartedSpeakingFrame', 'VADUserStoppedSpeakingFrame',
              'TranscriptionFrame', 'InterruptionFrame')

    def __init__(self, directory, enabled, clock=time.time, **kwargs):
        super().__init__(**kwargs)
        self.dir, self.enabled, self.clock = Path(directory), enabled, clock
        self.mic = self.speaker = self.events = None
        self.mic_samples = 0

    def _open(self):
        import wave
        session = self.dir/f'session-{int(self.clock())}'
        session.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.mic, self.speaker = wave.open(str(session/'mic.wav'), 'wb'), wave.open(str(session/'speaker.wav'), 'wb')
        for w in (self.mic, self.speaker):
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        self.events = open(session/'events.jsonl', 'a')
        self.opened, self.next_tick = time.monotonic(), time.monotonic() + 1

    def write_speaker(self, pcm16k):
        if self.speaker is not None and self.enabled():
            self.speaker.writeframes(pcm16k)

    def event(self, name, **fields):
        if self.events is not None and self.enabled():
            self.events.write(json.dumps({'event': name, 'mic_s': round(self.mic_samples / 16000, 3),
                                          'wall_s': round(time.monotonic() - self.opened, 3), **fields},
                                         ensure_ascii=False) + '\n')
            self.events.flush()

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if self.enabled():
            if self.mic is None:
                self._open()
            if isinstance(frame, InputAudioRawFrame):
                self.mic.writeframes(frame.audio)
                self.mic_samples += len(frame.audio) // 2
                if time.monotonic() >= self.next_tick:  # audio time vs wall time: shows any lost audio
                    self.next_tick += 1
                    self.event('tick')
            elif type(frame).__name__ in self.EVENTS:
                self.event(type(frame).__name__, **({'text': frame.text} if isinstance(frame, TranscriptionFrame) else {}))
        elif self.mic is not None:
            self.close()  # the test session ended: nothing more is kept
        await self.push_frame(frame, direction)

    def close(self):
        for w in (self.mic, self.speaker, self.events):
            if w is not None:
                w.close()
        self.mic = self.speaker = self.events = None
