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


def split_sentences(text):
    return [s.strip() for s in re.split(r'(?<=[.!?。！？])\s+', text.strip()) if s.strip()]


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


class KokoroVoice:
    def __init__(self, model_path, voices_path, voice='af_heart', speed=1.0, engine=None, play=None, lang='en-us'):
        if engine is None:
            from kokoro_onnx import Kokoro
            engine = Kokoro(str(model_path), str(voices_path))
        self.engine, self.voice, self.speed, self.lang = engine, voice, speed, lang
        self.play = play or play_samples

    def warm(self):
        """The first synthesis is slow; do one at start-up so the first reply isn't delayed."""
        self.engine.create('Ready.', voice=self.voice, speed=self.speed, lang=self.lang)

    def speak(self, text, cancel):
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
                log.info('voice first_audio_s=%.2f sentences=%d', time.monotonic()-started, len(sentences))
                first = False
            self.play(samples, rate, cancel)


class FallbackTTS:
    def __init__(self, primary, backup):
        self.primary, self.backup = primary, backup

    def speak(self, text, cancel):
        try:
            self.primary.speak(text, cancel)
        except Exception as exc:
            log.warning('tts fallback error=%s', type(exc).__name__)
            self.backup.speak(text, cancel)
