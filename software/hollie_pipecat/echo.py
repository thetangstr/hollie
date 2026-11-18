"""Echo cancellation: what Hollie plays (voice and chime) is removed from the microphone, so her own voice never
starts a turn and "stop" / "Hey Hollie" can be heard over it.

SpeakerTap sits after the transport output (Pipecat pushes each audio frame downstream once it has been written to
the device) and copies it, as 16 kHz mono, into a Reference. EchoCanceller is the transport's input audio filter: it
runs WebRTC's AEC3 on 10 ms blocks with the Reference as the far end. Echo cancellation only, no noise suppression
(that is left to the VAD and Whisper).
"""
import numpy as np
import pywebrtc_audio
from pipecat.audio.filters.base_audio_filter import BaseAudioFilter
from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import OutputAudioRawFrame
from pipecat.processors.frame_processor import FrameProcessor

RATE = 16000
BLOCK = RATE // 100  # AEC3 works on 10 ms


class Reference:
    """What the speaker has played, oldest first, at 16 kHz mono int16. Read in step with the microphone."""

    def __init__(self, capacity_s=2.0, tail_s=1.5):
        self.capacity = int(capacity_s * RATE) * 2
        self.tail_samples = int(tail_s * RATE)
        self.buffer = bytearray()
        self.tail = 0

    @property
    def active(self):
        return bool(self.buffer) or self.tail > 0

    def write(self, pcm):
        if any(pcm):
            self.tail = self.tail_samples
        if self.active:
            self.buffer += pcm
            if len(self.buffer) > self.capacity:
                del self.buffer[:len(self.buffer) - self.capacity]

    def read(self, n):
        """n samples; silence where nothing was played."""
        out = bytes(self.buffer[:2 * n])
        del self.buffer[:2 * n]
        pad = n - len(out) // 2
        if pad > 0 and self.tail > 0:
            self.tail = max(0, self.tail - pad)
        return out + b'\x00\x00' * pad


class SpeakerTap(FrameProcessor):
    def __init__(self, reference, **kwargs):
        super().__init__(**kwargs)
        self.reference = reference
        self.resampler = create_stream_resampler()

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, OutputAudioRawFrame):
            audio = frame.audio
            if frame.num_channels == 2:
                audio = np.frombuffer(audio, np.int16)[::2].tobytes()
            if frame.sample_rate != RATE:
                audio = await self.resampler.resample(audio, frame.sample_rate, RATE)
            self.reference.write(audio)
        await self.push_frame(frame, direction)


class EchoCanceller(BaseAudioFilter):
    def __init__(self, reference, delay_ms=0):
        self.reference, self.delay_ms = reference, delay_ms
        self.aec, self.pending = None, b''

    async def start(self, sample_rate):
        if sample_rate != RATE:
            raise ValueError(f'echo cancellation expects {RATE} Hz input, got {sample_rate}')
        self.aec = pywebrtc_audio.EchoCanceller(sample_rate=RATE, num_channels=1, stream_delay_ms=self.delay_ms)

    async def stop(self):
        self.aec = None

    async def process_frame(self, frame):
        pass

    async def filter(self, audio):
        """Cancel the echo in whole 10 ms blocks while Hollie speaks (plus echo tail); while she is silent, pass raw
        microphone audio untouched so wake detection and speech-to-text see no AEC attenuation."""
        if not self.reference.active:
            out, self.pending = self.pending + audio, b''
            return out
        data = self.pending + audio
        whole = len(data) - len(data) % (2 * BLOCK)
        self.pending = data[whole:]
        out = []
        for i in range(0, whole, 2 * BLOCK):
            near = np.frombuffer(data[i:i + 2 * BLOCK], np.int16)
            far = np.frombuffer(self.reference.read(BLOCK), np.int16)
            out.append(self.aec.process(near, far).tobytes())
        return b''.join(out)
