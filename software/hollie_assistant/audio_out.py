"""One always-open audio output. It plays silence when Hollie is quiet, so the Mac's headphone output and the
speaker's amplifier never power down between sentences (that power-down clipped the start of her replies)."""
from collections import deque
import ctypes
import logging
from threading import Event, Lock, Thread
import time

import numpy as np

log = logging.getLogger('hollie')


def default_output_id():
    """macOS's current default output device id (it changes when a speaker is replugged), or None if unknown."""
    class Address(ctypes.Structure):
        _fields_ = [('selector', ctypes.c_uint32), ('scope', ctypes.c_uint32), ('element', ctypes.c_uint32)]
    code = lambda s: int.from_bytes(s.encode(), 'big')
    try:
        core = ctypes.cdll.LoadLibrary('/System/Library/Frameworks/CoreAudio.framework/CoreAudio')
        device, size = ctypes.c_uint32(0), ctypes.c_uint32(4)
        err = core.AudioObjectGetPropertyData(ctypes.c_uint32(1), ctypes.byref(Address(code('dOut'), code('glob'), 0)),
                                              ctypes.c_uint32(0), None, ctypes.byref(size), ctypes.byref(device))
    except OSError:
        return None
    return device.value if err == 0 and device.value else None


def _reset_sounddevice():
    """Make the audio library read the device list again (it keeps the one from start-up)."""
    import sounddevice
    sounddevice._terminate()
    sounddevice._initialize()


def _open_sounddevice(callback, rate):
    import sounddevice
    return sounddevice.OutputStream(samplerate=rate, channels=1, dtype='float32', callback=callback, blocksize=1024,
                                     latency='high')  # bigger buffer: a busy CPU doesn't punch gaps in speech


class ContinuousPlayer:
    def __init__(self, rate=24000, open_stream=None, keepalive_db=-50, margin_s=2.0, device_id=None,
                 reset_audio=_reset_sounddevice, watch_s=2.0):
        self.rate, self.margin_s = rate, margin_s
        # device_id: a function giving the current output device. When it changes (a replugged speaker is a new
        # device) the stream is reopened; without this she plays to a device that no longer exists, silently.
        self.device_id, self.reset_audio = device_id, reset_audio
        # Faint noise instead of digital silence: the owner's speaker powers down on pure silence and loses
        # the first 1-2 s of the next sound (confirmed by ear on 2026-11-16). None = true silence.
        self.keepalive_db = keepalive_db
        self.level = None if keepalive_db is None else 10 ** (keepalive_db/20)
        self.rng = np.random.default_rng()
        self.pending, self.lock, self.idle = deque(), Lock(), Event()
        self.idle.set()
        self.underflows = 0
        self.open_stream = open_stream or _open_sounddevice
        self.opened_on = device_id() if device_id else None
        self.stream = self.open_stream(self._callback, rate)
        self.stream.start()
        if device_id and watch_s:
            Thread(target=self._watch, args=(watch_s,), name='audio-device-watch', daemon=True).start()

    def _watch(self, every_s):
        while True:
            time.sleep(every_s)
            try:
                self.check_device()
            except Exception as exc:  # keep watching; the next check tries again
                log.warning('audio reopen failed error=%s', type(exc).__name__)

    def check_device(self):
        """Reopen the stream if the default output device changed. True if it did."""
        now = self.device_id() if self.device_id else None
        if now is None or now == self.opened_on:
            return False
        log.info('audio output changed from=%s to=%s; reopening', self.opened_on, now)
        self.reopen(now)
        return True

    def reopen(self, device=None):
        old = self.stream
        try:
            old.stop()
            old.close()
        except Exception:
            pass
        self.reset_audio()
        self.stream = self.open_stream(self._callback, self.rate)
        self.stream.start()
        self.opened_on = device if device is not None else (self.device_id() if self.device_id else None)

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
        deadline = time.monotonic() + len(audio)/self.rate + self.margin_s
        while not self.idle.wait(0.05):
            if time.monotonic() > deadline:  # the output stopped pulling audio (device gone): let the caller fall back
                with self.lock:
                    self.pending.clear()
                    self.idle.set()
                try:
                    self.reopen()  # so the next sentence has a working output
                except Exception as exc:
                    log.warning('audio reopen failed error=%s', type(exc).__name__)
                raise RuntimeError('audio output stalled')
            if cancel.is_set():
                with self.lock:
                    self.pending.clear()
                    self.idle.set()
                return
