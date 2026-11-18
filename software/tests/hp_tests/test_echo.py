import unittest

import numpy as np

from hollie_pipecat.echo import EchoCanceller, Reference

RATE = 16000


def db(x):
    return 10 * np.log10(np.mean(np.square(x.astype(np.float64))) + 1e-9)


class ReferenceTests(unittest.TestCase):
    def test_silence_when_empty(self):
        self.assertEqual(Reference().read(160), b'\x00\x00' * 160)

    def test_reads_what_was_written_in_order(self):
        r = Reference()
        r.write(np.arange(320, dtype=np.int16).tobytes())
        self.assertEqual(np.frombuffer(r.read(160), np.int16)[0], 0)
        self.assertEqual(np.frombuffer(r.read(160), np.int16)[0], 160)

    def test_old_audio_is_dropped(self):
        r = Reference(capacity_s=0.1)
        r.write(b'\x01\x00' * RATE)  # 1 s written, only the newest 0.1 s kept
        self.assertEqual(len(r.buffer), int(0.1 * RATE) * 2)


class EchoTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancels_played_voice(self):
        # AEC3 ignores pure tones, so the "voice" is amplitude-modulated noise. 0-4 s: Hollie talks (echo only);
        # 4-6 s: Hollie silent, the person talks. Echo must drop >= 15 dB; the person's speech < 6 dB.
        rng = np.random.default_rng(1)
        n = 6 * RATE
        t = np.arange(n) / RATE
        far = rng.standard_normal(n) * 0.05 * 32767 * (0.5 + 0.5 * np.sin(2 * np.pi * 3 * t))
        far[4 * RATE:] = 0
        far = far.astype(np.int16)
        delay = int(0.040 * RATE)
        echo = np.concatenate([np.zeros(delay), far[:-delay] * 0.5]).astype(np.int16)
        person = np.zeros(n)
        person[4 * RATE:] = rng.standard_normal(2 * RATE) * 0.03 * 32767 * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t[4 * RATE:]))
        near = (echo + person).clip(-32768, 32767).astype(np.int16)
        ref = Reference()
        aec = EchoCanceller(ref, delay_ms=40)
        await aec.start(RATE)
        out = []
        step = int(0.02 * RATE)
        for i in range(0, n, step):
            ref.write(far[i:i + step].tobytes())
            out.append(np.frombuffer(await aec.filter(near[i:i + step].tobytes()), np.int16))
        out = np.concatenate(out)
        echo_part, person_part = slice(3 * RATE, 4 * RATE), slice(int(4.5 * RATE), 6 * RATE - 160)
        self.assertGreaterEqual(db(near[echo_part]) - db(out[echo_part]), 15)
        self.assertLess(db(near[person_part]) - db(out[person_part]), 6)

    async def test_no_reference_passes_audio_untouched(self):
        aec = EchoCanceller(Reference())
        await aec.start(RATE)
        audio = (np.arange(320, dtype=np.int16) * 7 - 500).tobytes()
        self.assertEqual(await aec.filter(audio), audio)


class SpeakerTapTests(unittest.IsolatedAsyncioTestCase):
    async def test_played_24k_audio_lands_in_reference_at_16k(self):
        from pipecat.frames.frames import OutputAudioRawFrame
        from pipecat.tests.utils import run_test

        from hollie_pipecat.echo import SpeakerTap
        ref = Reference()
        frames = [OutputAudioRawFrame(audio=b'\x10\x00' * 2400, sample_rate=24000, num_channels=1)  # 100 ms each
                  for _ in range(5)]
        down, _ = await run_test(SpeakerTap(ref), frames_to_send=frames)
        self.assertEqual(len([f for f in down if isinstance(f, OutputAudioRawFrame)]), 5)  # passed on
        # 0.5 s at 16 kHz, less the streaming resampler's ~30 ms start-up latency
        self.assertAlmostEqual(len(ref.buffer) / 2, 8000, delta=800)
