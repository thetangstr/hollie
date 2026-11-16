"""Camera snapshots and a self-restarting microphone stream, addressed by device name."""
import array
import math
import subprocess
import time

BACKOFF = [1, 2, 4, 8, 8]
MAX_FAILED_STARTS = 5
HEALTHY_BYTES = 10 * 32000  # 10 s of 16 kHz mono PCM16 resets the failure count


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
    def __init__(self, settings, popen=subprocess.Popen, chunk_bytes=2560, sleep=time.sleep):
        self.settings, self.popen, self.chunk_bytes, self.sleep = settings, popen, chunk_bytes, sleep
        self.proc = None

    def command(self):
        return [self.settings.ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error', '-f', 'avfoundation',
                '-i', f':{self.settings.microphone}', '-vn', '-ar', '16000', '-ac', '1', '-f', 's16le', 'pipe:1']

    def chunks(self):
        failures = 0
        while True:
            self.proc = self.popen(self.command(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            produced = 0
            try:
                while True:
                    chunk = self.proc.stdout.read(self.chunk_bytes)
                    if len(chunk) < self.chunk_bytes:
                        break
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
