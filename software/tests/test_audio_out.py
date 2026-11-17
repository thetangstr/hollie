from threading import Event, Thread
import time
import unittest

import numpy as np

from hollie_assistant.audio_out import ContinuousPlayer


class FakeStream:
    def __init__(self, callback, rate):
        self.callback, self.rate, self.started, self.closed = callback, rate, False, False
    def start(self): self.started = True
    def stop(self): self.started = False
    def close(self): self.closed = True
    def pump(self, frames=480):
        out = np.full((frames, 1), 9.0, dtype=np.float32)
        self.callback(out, frames, None, None)
        return out[:, 0].copy()


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.streams = []
        def open_stream(callback, rate):
            s = FakeStream(callback, rate); self.streams.append(s); return s
        self.p = ContinuousPlayer(rate=24000, open_stream=open_stream, keepalive_db=None)
        self.s = self.streams[0]

    def test_stream_is_open_and_silent_when_idle(self):
        self.assertTrue(self.s.started)
        self.assertTrue(np.all(self.s.pump() == 0.0))

    def test_play_feeds_samples_then_returns(self):
        done = Event()
        Thread(target=lambda: (self.p.play(np.ones(600, dtype=np.float32), 24000, Event()), done.set()), daemon=True).start()
        time.sleep(0.05)
        first, second = self.s.pump(480), self.s.pump(480)
        self.assertTrue(np.all(first == 1.0))
        self.assertTrue(np.all(second[:120] == 1.0) and np.all(second[120:] == 0.0))
        self.assertTrue(done.wait(1))

    def test_cancel_drops_the_rest(self):
        cancel, done = Event(), Event()
        Thread(target=lambda: (self.p.play(np.ones(48000, dtype=np.float32), 24000, cancel), done.set()), daemon=True).start()
        time.sleep(0.05)
        self.s.pump(480)
        cancel.set()
        self.assertTrue(done.wait(1))
        self.assertTrue(np.all(self.s.pump(480) == 0.0))

    def test_other_rates_are_resampled(self):
        done = Event()
        Thread(target=lambda: (self.p.play(np.ones(1200, dtype=np.float32), 48000, Event()), done.set()), daemon=True).start()
        time.sleep(0.05)
        out = self.s.pump(600)
        self.assertTrue(np.all(out == 1.0))  # 1200 samples at 48 kHz = 600 at 24 kHz
        self.assertTrue(done.wait(1))


class DeadStreamTests(unittest.TestCase):
    def test_play_gives_up_when_the_stream_stops_calling_back(self):
        streams = []
        p = ContinuousPlayer(rate=24000, open_stream=lambda cb, rate: streams.append(FakeStream(cb, rate)) or streams[-1],
                             keepalive_db=None, margin_s=0.2)
        t0 = time.monotonic()
        with self.assertRaises(RuntimeError):
            p.play(np.ones(2400, dtype=np.float32), 24000, Event())   # 0.1 s of audio, never pumped
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(np.all(streams[0].pump(480) == 0.0))         # the stuck audio was dropped

class DeviceChangeTests(unittest.TestCase):
    """A replugged speaker is a new macOS device; a stream on the old one plays to nowhere without any error."""
    def make(self, ids, margin_s=2.0):
        self.streams, self.resets, ids = [], [], list(ids)
        def open_stream(callback, rate):
            s = FakeStream(callback, rate); self.streams.append(s); return s
        return ContinuousPlayer(rate=24000, open_stream=open_stream, keepalive_db=None, margin_s=margin_s,
                                device_id=lambda: ids.pop(0) if len(ids) > 1 else ids[0],
                                reset_audio=lambda: self.resets.append(1), watch_s=0)

    def test_a_new_output_device_reopens_the_stream(self):
        p = self.make([74, 74, 81])
        self.assertFalse(p.check_device())   # still 74
        self.assertTrue(p.check_device())    # now 81
        self.assertEqual(len(self.streams), 2)
        self.assertTrue(self.streams[0].closed)
        self.assertTrue(self.streams[1].started)
        self.assertEqual(self.resets, [1])   # the audio library re-read the device list first

    def test_unknown_device_changes_nothing(self):
        p = self.make([74, None])
        self.assertFalse(p.check_device())
        self.assertEqual(len(self.streams), 1)

    def test_the_new_stream_plays(self):
        p = self.make([74, 81])
        p.check_device()
        done = Event()
        Thread(target=lambda: (p.play(np.ones(480, dtype=np.float32), 24000, Event()), done.set()), daemon=True).start()
        time.sleep(0.05)
        self.assertTrue(np.all(self.streams[1].pump(480) == 1.0))
        self.assertTrue(done.wait(1))

    def test_a_stalled_output_is_reopened_for_next_time(self):
        p = self.make([74], margin_s=0.1)
        with self.assertRaises(RuntimeError):
            p.play(np.ones(240, dtype=np.float32), 24000, Event())
        self.assertEqual(len(self.streams), 2)

    def test_default_output_id_reads_macos(self):
        from hollie_assistant.audio_out import default_output_id
        value = default_output_id()
        self.assertTrue(value is None or (isinstance(value, int) and value > 0))


class KeepAliveTests(unittest.TestCase):
    def test_idle_output_is_faint_noise_not_silence(self):
        streams = []
        ContinuousPlayer(rate=24000, open_stream=lambda cb, rate: streams.append(FakeStream(cb, rate)) or streams[-1],
                         keepalive_db=-50)
        out = streams[0].pump(24000)
        rms_db = 20*np.log10(np.sqrt(np.mean(out**2)))
        self.assertTrue(-53 < rms_db < -47, rms_db)
        self.assertLess(np.abs(out).max(), 0.02)

    def test_default_keepalive_is_minus_50_db(self):
        streams = []
        p = ContinuousPlayer(rate=24000, open_stream=lambda cb, rate: streams.append(FakeStream(cb, rate)) or streams[-1])
        self.assertEqual(p.keepalive_db, -50)


class UnderflowTests(unittest.TestCase):
    def test_underflows_are_counted(self):
        streams = []
        p = ContinuousPlayer(rate=24000, open_stream=lambda cb, rate: streams.append(FakeStream(cb, rate)) or streams[-1])
        class Status:
            output_underflow = True
        out = np.zeros((480, 1), dtype=np.float32)
        streams[0].callback(out, 480, None, Status())
        streams[0].callback(out, 480, None, None)
        self.assertEqual(p.underflows, 1)

    def test_default_stream_uses_high_latency(self):
        import sys, types
        seen = {}
        sd = types.ModuleType('sounddevice')
        class OutputStream:
            def __init__(self, **kw): seen.update(kw)
            def start(self): pass
        sd.OutputStream = OutputStream
        sys.modules['sounddevice'] = sd
        self.addCleanup(sys.modules.pop, 'sounddevice')
        ContinuousPlayer(rate=24000)
        self.assertEqual(seen['latency'], 'high')

if __name__ == '__main__':
    unittest.main()
