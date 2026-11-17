from itertools import islice
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from hollie_assistant.devices import CameraError, MicError, MicStream, grab_frame, rms
from hollie_assistant.service_config import ServiceSettings


class FakeProc:
    def __init__(self, blocks):
        self.blocks = list(blocks)
        self.stdout = self
        self.done = False
    def read(self, n): return self.blocks.pop(0) if self.blocks else b''
    def poll(self): return 0 if self.done else None
    def terminate(self): self.done = True
    def kill(self): self.done = True
    def wait(self, timeout=None): self.done = True; return 0


class StallingProc:
    """Gives its blocks, then hangs like a frozen ffmpeg: ignores terminate, only kill ends the read."""
    def __init__(self, blocks):
        self.blocks = list(blocks)
        self.stdout = self
        self.killed = threading.Event()
    def read(self, n):
        if self.blocks:
            return self.blocks.pop(0)
        self.killed.wait()
        return b''
    def poll(self): return 0 if self.killed.is_set() else None
    def terminate(self): pass
    def kill(self): self.killed.set()
    def wait(self, timeout=None):
        if not self.killed.wait(timeout):
            raise subprocess.TimeoutExpired('ffmpeg', timeout)
        return 0


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.s = ServiceSettings()

    def test_grab_frame_command(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d)/'frame.jpg'
            seen = {}
            def run(argv, **kw):
                seen['argv'] = argv; seen['timeout'] = kw.get('timeout')
                dest.write_bytes(b'\xff\xd8jpeg')
                return subprocess.CompletedProcess(argv, 0)
            self.assertEqual(grab_frame(self.s, dest, run=run), dest)
            self.assertEqual(seen['argv'], ['/opt/homebrew/bin/ffmpeg', '-hide_banner', '-loglevel', 'error', '-y',
                '-f', 'avfoundation', '-framerate', '30', '-video_size', '1280x720', '-i',
                'Logitech Webcam C925e:none', '-ss', '1', '-frames:v', '1', '-q:v', '3', str(dest)])
            self.assertEqual(seen['timeout'], 15)

    def test_grab_frame_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as d:
            run = lambda argv, **kw: subprocess.CompletedProcess(argv, 1)
            with self.assertRaises(CameraError):
                grab_frame(self.s, Path(d)/'frame.jpg', run=run)

    def test_grab_frame_timeout_raises(self):
        def run(argv, **kw): raise subprocess.TimeoutExpired(argv, 15)
        with self.assertRaises(CameraError):
            grab_frame(self.s, Path('/nonexistent/frame.jpg'), run=run)

    def test_mic_command_uses_device_name(self):
        seen = []
        def popen(cmd, **kw): seen.append(cmd); return FakeProc([b'\0' * 2560])
        next(MicStream(self.s, popen=popen, sleep=lambda s: None).chunks())
        cmd = seen[0]
        self.assertEqual(cmd[cmd.index('-i')+1], ':Logitech Webcam C925e')
        for a, b in (('-ar', '16000'), ('-ac', '1'), ('-f', 's16le')):
            self.assertEqual(cmd[cmd.index(a)+1] if a != '-f' else cmd[len(cmd)-cmd[::-1].index('-f')], b)
        self.assertEqual(cmd[-1], 'pipe:1')

    def test_mic_restarts_after_eof(self):
        procs = [FakeProc([b'a' * 2560, b'b' * 2560]), FakeProc([b'c' * 2560])]
        calls, sleeps = [], []
        def popen(cmd, **kw): calls.append(cmd); return procs.pop(0)
        out = list(islice(MicStream(self.s, popen=popen, sleep=sleeps.append).chunks(), 3))
        self.assertEqual([c[:1] for c in out], [b'a', b'b', b'c'])
        self.assertEqual(len(calls), 2)
        self.assertGreaterEqual(sleeps[0], 1)

    def test_mic_restarts_a_stalled_stream(self):
        stalled = StallingProc([b'a' * 2560])
        procs = [stalled, FakeProc([b'b' * 2560])]
        stream = MicStream(self.s, popen=lambda cmd, **kw: procs.pop(0), sleep=lambda s: None, stall_s=0.2)
        chunks, out = stream.chunks(), []
        reader = threading.Thread(target=lambda: out.extend(islice(chunks, 2)), daemon=True)
        reader.start()
        reader.join(3)
        stalled.kill()  # never leave the test hanging
        self.assertEqual([c[:1] for c in out], [b'a', b'b'])
        self.assertTrue(stalled.killed.is_set())

    def test_mic_raises_after_five_failed_starts(self):
        sleeps = []
        stream = MicStream(self.s, popen=lambda cmd, **kw: FakeProc([]), sleep=sleeps.append)
        with self.assertRaises(MicError):
            next(stream.chunks())
        self.assertEqual(sleeps, [1, 2, 4, 8])

    def test_rms(self):
        self.assertEqual(rms(b'\0\0' * 10), 0.0)
        self.assertAlmostEqual(rms((1000).to_bytes(2, 'little', signed=True) * 10), 1000.0)


class LevelMeterTests(unittest.TestCase):
    def test_reports_peak_once_per_window(self):
        from hollie_assistant.devices import LevelMeter
        t = [0.0]
        m = LevelMeter(window_s=60, clock=lambda: t[0])
        loud = (500).to_bytes(2, 'little', signed=True) * 1280
        self.assertIsNone(m.feed(b'\0\0' * 1280))
        self.assertIsNone(m.feed(loud))
        t[0] = 61
        self.assertEqual(round(m.feed(b'\0\0' * 1280)), 500)
        t[0] = 62
        self.assertIsNone(m.feed(b'\0\0' * 1280))
