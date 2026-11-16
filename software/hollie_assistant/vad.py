"""Silero VAD (v5 ONNX) for deciding when someone has stopped talking. 16 kHz mono s16 audio."""
import logging

WINDOW = 512    # samples per model call at 16 kHz (32 ms)
CONTEXT = 64    # samples of the previous window prepended to each call (Silero v5 convention)
log = logging.getLogger('hollie')


class SileroVAD:
    def __init__(self, model_path, threshold=0.5, session=None):
        import numpy as np
        self.np, self.threshold = np, threshold
        if session is None:
            import onnxruntime
            opts = onnxruntime.SessionOptions()
            opts.inter_op_num_threads = opts.intra_op_num_threads = 1
            session = onnxruntime.InferenceSession(str(model_path), sess_options=opts,
                                                   providers=['CPUExecutionProvider'])
        self.session = session
        self.reset()

    def reset(self):
        np = self.np
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, CONTEXT), dtype=np.float32)
        self.pending = np.zeros(0, dtype=np.float32)

    def is_speech(self, chunk):
        np = self.np
        audio = np.frombuffer(chunk, dtype='<i2').astype(np.float32) / 32768.0
        self.pending = np.concatenate([self.pending, audio])
        speech = False
        while len(self.pending) >= WINDOW:
            window, self.pending = self.pending[:WINDOW], self.pending[WINDOW:]
            x = np.concatenate([self.context, window[None, :]], axis=1)
            prob, self.state = self.session.run(None, {'input': x, 'state': self.state,
                                                       'sr': np.array(16000, dtype=np.int64)})
            self.context = x[:, -CONTEXT:]
            speech = speech or float(np.asarray(prob).reshape(-1)[0]) >= self.threshold
        return speech


def load_vad(settings):
    """Silero VAD if numpy, onnxruntime and the model are available; otherwise None (loudness fallback)."""
    path = settings.home/'models/silero_vad.onnx'
    try:
        return SileroVAD(path)
    except Exception as exc:  # missing package or model: keep listening with the loudness threshold
        log.warning('vad unavailable error=%s', type(exc).__name__)
        return None
