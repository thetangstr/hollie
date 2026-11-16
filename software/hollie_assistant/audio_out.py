"""One always-open audio output. It plays silence when Hollie is quiet, so the Mac's headphone output and the
speaker's amplifier never power down between sentences (that power-down clipped the start of her replies)."""
from collections import deque
import logging
from threading import Event, Lock

import numpy as np

log = logging.getLogger('hollie')


def _open_sounddevice(callback, rate):
    import sounddevice
    return sounddevice.OutputStream(samplerate=rate, channels=1, dtype='float32', callback=callback, blocksize=1024,
                                     latency='high')  # bigger buffer: a busy CPU doesn't punch gaps in speech


class ContinuousPlayer:
    def __init__(self, rate=24000, open_stream=None, keepalive_db=-50, margin_s=2.0):
        self.rate, self.margin_s = rate, margin_s
        # Faint noise instead of digital silence: the owner's speaker powers down on pure silence and loses
        # the first 1-2 s of the next sound (confirmed by ear on 2026-11-16). None = true silence.
        self.keepalive_db = keepalive_db
        self.level = None if keepalive_db is None else 10 ** (keepalive_db/20)
        self.rng = np.random.default_rng()
        self.pending, self.lock, self.idle = deque(), Lock(), Event()
        self.idle.set()
        self.underflows = 0
        self.stream = (open_stream or _open_sounddevice)(self._callback, rate)
        self.stream.start()

    def _callback(self, outdata, frames, time_info, status):
        if status is not None and getattr(status, 'output_underflow', False):
            self.underflows += 1
        out = outdata[:, 0]
        filled = 0
        with self.lock:
            while filled < frames and self.pending:
                chunk = self.pending[0]
                n = min(frames-filled, len(chunk))
                out[filled:filled+n] = chunk[:n]
                filled += n
                if n == len(chunk):
                    self.pending.popleft()
                else:
                    self.pending[0] = chunk[n:]
            if filled < frames:
                out[filled:] = 0.0 if self.level is None else \
                    (self.rng.standard_normal(frames-filled)*self.level).astype(np.float32)
            if not self.pending:
                self.idle.set()

    def play(self, samples, rate, cancel):
        before = self.underflows
        try:
            self._play(samples, rate, cancel)
        finally:
            if self.underflows > before:
                log.warning('audio underflow count=%d', self.underflows-before)

    def _play(self, samples, rate, cancel):
        audio = np.asarray(samples, dtype=np.float32)
        if rate != self.rate and len(audio):
            n = int(round(len(audio)*self.rate/rate))
            audio = np.interp(np.linspace(0, len(audio)-1, n), np.arange(len(audio)), audio).astype(np.float32)
        with self.lock:
            self.idle.clear()
            self.pending.append(audio)
        import time
        deadline = time.monotonic() + len(audio)/self.rate + self.margin_s
        while not self.idle.wait(0.05):
            if time.monotonic() > deadline:  # the output stopped pulling audio (device gone): let the caller fall back
                with self.lock:
                    self.pending.clear()
                    self.idle.set()
                raise RuntimeError('audio output stalled')
            if cancel.is_set():
                with self.lock:
                    self.pending.clear()
                    self.idle.set()
                return
