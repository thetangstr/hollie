"""Continuous wake detection through the local openWakeWord service, and post-wake capture."""
import select
import socket
import time

from .audio import AudioError, read_event, send_event
from .devices import rms

FORMAT = {'rate': 16000, 'width': 2, 'channels': 1}
BYTES_PER_SECOND = 32000
CHIME_IGNORE_S = 0.7  # start chime (Tink.aiff 0.56 s) plus afplay start-up, as heard by the mic
VAD_SILENCE_S = 0.7  # Silero is reliable enough to end sooner than the loudness threshold (1.0 s)


class WakeClient:
    def __init__(self, names, port=10400, connect=socket.create_connection, retry_s=1.0, clock=time.monotonic):
        self.names, self.port, self.connect_fn, self.retry_s, self.clock = list(names), port, connect, retry_s, clock
        self.sock = self.file = None
        self.next_try = 0.0

    def _connect(self):
        if self.clock() < self.next_try:
            return False
        self.next_try = self.clock() + self.retry_s
        try:
            self.sock = self.connect_fn(('127.0.0.1', self.port), timeout=3)
            self.file = self.sock.makefile('rwb', buffering=0)
            send_event(self.file, 'detect', {'names': self.names})
            send_event(self.file, 'audio-start', FORMAT)
            return True
        except OSError:
            self.close()
            return False

    def close(self):
        for thing in (self.file, self.sock):
            try:
                if thing: thing.close()
            except OSError:
                pass
        self.sock = self.file = None

    def feed(self, chunk):
        if self.sock is None and not self._connect():
            return None
        try:
            send_event(self.file, 'audio-chunk', FORMAT, chunk)
            while select.select([self.sock], [], [], 0)[0]:
                event = read_event(self.file)
                if event['type'] == 'detection':
                    return str(event['data'].get('name', 'wake'))
        except (OSError, AudioError, ValueError):
            self.close()
        return None


class UtteranceCollector:
    def __init__(self, threshold=300, silence_s=1.0, max_s=8.0, no_speech_s=4.0, is_speech=None, ignore_s=0.0):
        self.threshold = threshold
        self.is_speech = is_speech or (lambda chunk: rms(chunk) > self.threshold)
        self.silence_bytes = int(silence_s * BYTES_PER_SECOND)
        self.max_bytes = int(max_s * BYTES_PER_SECOND)
        self.no_speech_bytes = int(no_speech_s * BYTES_PER_SECOND)
        self.ignore_bytes = int(ignore_s * BYTES_PER_SECOND)  # Hollie's own start chime is not speech
        self.parts, self.total, self.quiet, self.voiced = [], 0, 0, False
        self.early = self.early_only = False  # speech heard only under the chime (a quick "stop")

    @property
    def pcm(self):
        return b''.join(self.parts)

    def feed(self, chunk):
        in_chime = self.total < self.ignore_bytes
        self.parts.append(chunk)
        self.total += len(chunk)
        speech = self.is_speech(chunk)  # always run it, so the VAD keeps its state
        if in_chime:
            self.early = self.early or speech
        elif speech:
            self.voiced, self.quiet = True, 0
        elif self.voiced:
            self.quiet += len(chunk)
        done = (self.total >= self.max_bytes
                or (self.voiced and self.quiet >= self.silence_bytes)
                or (not self.voiced and self.total >= self.no_speech_bytes))
        if done and not self.voiced and self.early:
            self.voiced = self.early_only = True  # keep it: it may be "stop" said over the chime
        return done
