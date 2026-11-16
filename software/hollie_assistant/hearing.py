"""Opt-in test mode: keep what Hollie heard after each wake word, on this machine only."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
import wave

from .devices import rms


class HearingLog:
    def __init__(self, directory, keep, clock=time.time):
        self.dir, self.keep, self.clock = Path(directory), keep, clock

    def record(self, pcm, text, route):
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.dir, 0o700)
        now = self.clock()
        path = self.dir/f'{int(now*1000)}.wav'
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'wb') as f, wave.open(f, 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm)
        peak = max((rms(pcm[i:i+2560]) for i in range(0, len(pcm), 2560)), default=0)
        line = {'at': datetime.fromtimestamp(now, timezone.utc).isoformat(timespec='seconds'), 'file': path.name,
                'text': text, 'route': route, 'seconds': round(len(pcm)/32000, 2), 'peak_rms': int(peak)}
        fd = os.open(self.dir/'heard.jsonl', os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a') as f:
            f.write(json.dumps(line)+'\n')
        for old in sorted(self.dir.glob('*.wav'), key=lambda p: int(p.stem))[:-self.keep]:
            old.unlink(missing_ok=True)
        return path

    def turn(self, **fields):
        """Test mode: one line per turn (or shadow opinion) in turns.jsonl, on this machine only."""
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        line = {'at': datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec='seconds'), **fields}
        fd = os.open(self.dir/'turns.jsonl', os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, 'a') as f:
            f.write(json.dumps(line, ensure_ascii=False)+'\n')
