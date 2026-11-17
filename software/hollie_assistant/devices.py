"""Camera snapshots and a self-restarting microphone stream, addressed by device name."""
import array
import logging
import math
import subprocess
from threading import Thread
import time

log = logging.getLogger('hollie')

BACKOFF = [1, 2, 4, 8, 8]
MAX_FAILED_STARTS = 5
HEALTHY_BYTES = 10 * 32000  # 10 s of 16 kHz mono PCM16 resets the failure count
STALL_S = 5  # ffmpeg sends audio continuously; this long with none means the stream froze


class CameraError(RuntimeError):
    pass


class MicError(RuntimeError):
    pass


def rms(chunk):
    samples = array.array('h', chunk[:len(chunk) - len(chunk) % 2])
    return math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0


def grab_frame(settings, dest, run=subprocess.run):
    argv = [settings.ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'avfoundation',
            '-framerate', '30', '-video_size', '1280x720', '-i', f'{settings.camera}:none',
            '-ss', '1', '-frames:v', '1', '-q:v', '3', str(dest)]
    try:
        run(argv, capture_output=True, timeout=15)
    except (subprocess.TimeoutExpired, OSError):
        raise CameraError('camera_unavailable') from None
    if not dest.exists() or dest.stat().st_size == 0:
        raise CameraError('camera_no_frame')
    return dest


class MicStream:
    def __init__(self, settings, popen=subprocess.Popen, chunk_bytes=2560, sleep=time.sleep, stall_s=STALL_S):
        self.settings, self.popen, self.chunk_bytes, self.sleep = settings, popen, chunk_bytes, sleep
        self.stall_s, self.proc, self.last_data, self.watchdog = stall_s, None, time.monotonic(), None

    def command(self):
        return [self.settings.ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-f', 'avfoundation',
                '-i', f':{self.settings.microphone}', '-vn', '-ar', '16000', '-ac', '1', '-f', 's16le', 'pipe:1']

    def chunks(self):
        if self.watchdog is None:
            self.watchdog = Thread(target=self.watch, name='mic-watchdog', daemon=True)
            self.watchdog.start()
        failures = 0
        while True:
            self.last_data = time.monotonic()
            self.proc = self.popen(self.command(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            produced = 0
            try:
                while True:
                    chunk = self.proc.stdout.read(self.chunk_bytes)
                    if len(chunk) < self.chunk_bytes:
                        break
                    self.last_data = time.monotonic()
                    produced += len(chunk)
                    if produced >= HEALTHY_BYTES:
                        failures = 0
                    yield chunk
            finally:
                self.close()
            failures = 0 if produced >= HEALTHY_BYTES else failures + 1
            if failures >= MAX_FAILED_STARTS:
                raise MicError('microphone_unavailable')
            self.sleep(BACKOFF[max(failures, 1) - 1])

    def watch(self):
        """A frozen capture blocks read() forever (seen after a USB re-plug); kill it so chunks() restarts."""
        while True:
            time.sleep(min(1.0, self.stall_s / 4))
            proc, quiet = self.proc, time.monotonic() - self.last_data
            if proc is not None and quiet > self.stall_s and proc.poll() is None:
                log.warning('microphone stalled %.0fs; restarting capture', quiet)
                proc.kill()

    def close(self):
        proc, self.proc = self.proc, None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


class LevelMeter:
    """Peak microphone RMS per window, for the log (a number only, never audio)."""
    def __init__(self, window_s=60, clock=time.monotonic):
        self.window_s, self.clock = window_s, clock
        self.start, self.peak = clock(), 0.0

    def feed(self, chunk):
        self.peak = max(self.peak, rms(chunk))
        if self.clock() - self.start < self.window_s:
            return None
        peak, self.peak, self.start = self.peak, 0.0, self.clock()
        return peak
