"""Hollie's voice: Kokoro (af_heart by default), spoken one sentence at a time, with Piper as backup."""
import logging
import os
from pathlib import Path
import queue
import re
import subprocess
import tempfile
import time
from threading import Thread
import wave

log = logging.getLogger('hollie')
_DONE = object()


FIRST_CHUNK_CHARS = 60  # a longer first sentence is split at its first pause so she starts talking sooner


def split_sentences(text):
    parts = [s.strip() for s in re.split(r'(?<=[.!?。！？])\s+', text.strip()) if s.strip()]
    if parts and len(parts[0]) > FIRST_CHUNK_CHARS:
        m = re.search(r'[,:;，：；]\s+', parts[0][15:])
        if m:
            cut = 15 + m.end()
            parts[0:1] = [parts[0][:cut].strip(), parts[0][cut:].strip()]
    return parts


def play_samples(samples, rate, cancel, directory=None):
    """Play float samples (-1..1) through the default output with afplay; stops early on cancel."""
    import numpy as np
    pcm = (np.clip(np.asarray(samples, dtype=np.float32), -1, 1) * 32767).astype('<i2').tobytes()
    fd, path = tempfile.mkstemp(suffix='.wav', dir=directory)
    os.close(fd)
    try:
        with wave.open(path, 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(int(rate)); w.writeframes(pcm)
        p = subprocess.Popen(['/usr/bin/afplay', path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            while p.poll() is None:
                if cancel.wait(.05):
                    p.terminate()
                    break
            p.wait(timeout=3)
        finally:
            if p.poll() is None:
                p.kill(); p.wait()
    finally:
        Path(path).unlink(missing_ok=True)


def kokoro_engine(model_path, voices_path, threads=2):
    """Kokoro on a limited number of cores, so speech generation can't starve the audio output."""
    import onnxruntime
    from kokoro_onnx import Kokoro
    opts = onnxruntime.SessionOptions()
    opts.intra_op_num_threads, opts.inter_op_num_threads = threads, 1
    session = onnxruntime.InferenceSession(str(model_path), sess_options=opts, providers=['CPUExecutionProvider'])
    return Kokoro.from_session(session, str(voices_path))


class KokoroVoice:
    def __init__(self, model_path, voices_path, voice='af_heart', speed=1.0, engine=None, play=None, lang='en-us',
                 lead_s=0.25):
        if engine is None:
            engine = kokoro_engine(model_path, voices_path)
        self.engine, self.voice, self.speed, self.lang = engine, voice, speed, lang
        self.play = play or play_samples
        self.lead_s = lead_s  # silence before the first sentence: the speaker's amp wakes up during it
        self.last_first_audio_s = None
        self.cache = {}

    def warm(self):
        """The first synthesis is slow; do one at start-up so the first reply isn't delayed."""
        self.engine.create('Ready.', voice=self.voice, speed=self.speed, lang=self.lang)

    def prepare(self, lines):
        """Synthesize fixed lines (the bridge) once, so they play the moment they're needed."""
        for line in lines:
            self.cache[line] = self.engine.create(line, voice=self.voice, speed=self.speed, lang=self.lang)

    def speak(self, text, cancel):
        if text in self.cache:
            samples, rate = self.cache[text]
            self.last_first_audio_s = 0.0
            self.play(samples, rate, cancel)
            return
        sentences = split_sentences(text)
        ready = queue.Queue(maxsize=2)

        def produce():
            try:
                for s in sentences:
                    if cancel.is_set():
                        break
                    ready.put(self.engine.create(s, voice=self.voice, speed=self.speed, lang=self.lang))
            except Exception as exc:
                ready.put(exc)
            finally:
                ready.put(_DONE)

        started, first = time.monotonic(), True
        self.last_first_audio_s = None
        Thread(target=produce, daemon=True).start()
        while True:
            item = ready.get()
            if item is _DONE:
                return
            if isinstance(item, Exception):
                raise item
            if cancel.is_set():
                continue  # drain so the producer can finish
            samples, rate = item
            if first:
                import numpy as np
                samples = np.concatenate([np.zeros(int(self.lead_s*rate), dtype=np.float32),
                                          np.asarray(samples, dtype=np.float32)])
                self.last_first_audio_s = round(time.monotonic()-started, 2)
                log.info('voice first_audio_s=%.2f sentences=%d', self.last_first_audio_s, len(sentences))
                first = False
            self.play(samples, rate, cancel)


class FallbackTTS:
    def __init__(self, primary, backup):
        self.primary, self.backup = primary, backup
        self.used_primary = False

    @property
    def last_first_audio_s(self):
        return getattr(self.primary, 'last_first_audio_s', None) if self.used_primary else None

    def speak(self, text, cancel):
        try:
            self.used_primary = True
            self.primary.speak(text, cancel)
        except Exception as exc:
            self.used_primary = False
            log.warning('tts fallback error=%s', type(exc).__name__)
            self.backup.speak(text, cancel)
