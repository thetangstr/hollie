"""What Hollie keeps about each turn. Normal use: where it went, why, and how long it took (no words, no audio).
Test sessions (debug_hearing on, or the state/record-only file): the words too, and with record-only the audio of every
capture, with no reply. Everything stays on the M1."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time

from pipecat.frames.frames import InputAudioRawFrame, TranscriptionFrame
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
