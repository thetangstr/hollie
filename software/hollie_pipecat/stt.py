"""Speech to text: MLX Whisper, multilingual. Each turn's language (English or Mandarin) is detected, and the
transcript carries Whisper's confidence (worst no-speech probability, mean log-probability) for the follow-up gate."""
import asyncio

import numpy as np
from loguru import logger
from pipecat.frames.frames import ErrorFrame, TranscriptionFrame
from pipecat.services.whisper.stt import WhisperSTTServiceMLX
from pipecat.transcriptions.language import Language
from pipecat.utils.time import time_now_iso8601

HALLUCINATION_RATIO = 0.5555555555555556  # Pipecat's marker for Whisper's repeated-phrase hallucinations


def summarize(chunk, no_speech_threshold=0.6):
    """(text, 'en'|'zh', worst no_speech_prob or None, mean avg_logprob or None) from mlx_whisper's result."""
    kept = [s for s in chunk.get('segments', [])
            if s.get('compression_ratio') != HALLUCINATION_RATIO and s.get('no_speech_prob', 0.0) < no_speech_threshold]
    text = ' '.join(s.get('text', '').strip() for s in kept).strip()
    nsp = [s['no_speech_prob'] for s in kept if 'no_speech_prob' in s]
    alp = [s['avg_logprob'] for s in kept if 'avg_logprob' in s]
    lang = 'zh' if chunk.get('language') == 'zh' else 'en'
    return text, lang, (max(nsp) if nsp else None), (sum(alp) / len(alp) if alp else None)


def stt_confidence(frame):
    result = frame.result if isinstance(frame.result, dict) else {}
    return result.get('no_speech_prob'), result.get('avg_logprob')


class HollieWhisperMLX(WhisperSTTServiceMLX):
    dump = None      # optional callable: True in test sessions
    dump_dir = None  # where segment WAVs go (on the M1 only)

    def _dump(self, audio):
        import time, wave
        from pathlib import Path
        d = Path(self.dump_dir)
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        with wave.open(str(d/f'segment-{time.time_ns()}.wav'), 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(audio)

    def warm(self):
        """Load the model now (blocking), so the first question doesn't wait ~2 s for it."""
        import mlx_whisper
        mlx_whisper.transcribe(np.zeros(16000, np.float32), path_or_hf_repo=self._settings.model, language=None)

    async def run_stt(self, audio):
        try:
            import mlx_whisper
            await self.start_processing_metrics()
            samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
            chunk = await asyncio.to_thread(mlx_whisper.transcribe, samples, path_or_hf_repo=self._settings.model,
                                            temperature=self._settings.temperature, language=None)
            text, lang, nsp, alp = summarize(chunk, self._settings.no_speech_prob)
            if self.dump is not None and self.dump():  # test sessions: the exact audio Whisper got
                self._dump(audio)
            logger.debug(f'stt segment {len(audio) / 32000:.2f}s lang={lang} nsp={nsp} alp={alp} text={text!r} '
                         f'raw={chunk.get("text", "")!r}')  # DEBUG is on only in test sessions
            await self.stop_processing_metrics()
            if text:
                language = Language.ZH if lang == 'zh' else Language.EN
                await self._handle_transcription(text, True, language)
                yield TranscriptionFrame(text, self._user_id, time_now_iso8601(), language,
                                         result={'no_speech_prob': nsp, 'avg_logprob': alp})
        except Exception as e:  # keep the class only: the text may be private
            logger.warning(f'stt failed: {type(e).__name__}')
            yield ErrorFrame(error=f'stt failed: {type(e).__name__}')


def make_stt(settings):
    return HollieWhisperMLX(settings=HollieWhisperMLX.Settings(model=settings.stt_model, language=None))
