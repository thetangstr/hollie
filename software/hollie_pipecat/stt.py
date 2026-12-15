"""Speech to text: MLX Whisper, multilingual. Each turn's language (English or Mandarin) is detected, and the
transcript carries Whisper's confidence (worst no-speech probability, mean log-probability) for the follow-up gate."""
import asyncio
import re
import threading
from dataclasses import dataclass

import numpy as np
from loguru import logger
from pipecat.frames.frames import ErrorFrame, TranscriptionFrame, UserAudioRawFrame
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
    if lang == 'zh':  # Whisper often writes Mandarin in Traditional characters; the household writes Simplified
        from zhconv import convert
        text = convert(text, 'zh-cn')
    return text, lang, (max(nsp) if nsp else None), (sum(alp) / len(alp) if alp else None)


# Household nouns for a second, Mandarin-only pass: rooms, furniture and devices in this home. Nouns only: Whisper can
# copy its prompt on unclear audio, and a copied command must never come out as something said.
ZH_PROMPT = ('以下是普通话，说的是家里的事：客厅、主卧、客房、前厅、走廊、厨房、办公室、餐厅、床头柜、餐桌、工作台、'
             '灯、空调、温度、扫地机器人、计时器。')


def _echo(second, first, prompt=ZH_PROMPT):
    """The second pass copied the prompt, or invented far more than the first pass heard."""
    words = re.sub(r'\W', '', second)
    return (not words or words in re.sub(r'\W', '', prompt)
            or len(words) > 1.5 * len(re.sub(r'\W', '', first)) + 4)


def confidence(chunk):
    """Token-weighted mean avg_logprob of a Whisper result (higher is surer)."""
    segs = chunk.get('segments') or []
    weights = [max(1, len(s.get('tokens') or [])) for s in segs]
    if not segs:
        return float('-inf')
    return sum(s.get('avg_logprob', -9.0) * w for s, w in zip(segs, weights)) / sum(weights)


def is_qwen(model):
    return 'qwen3-asr' in (model or '').lower()


def stt_confidence(frame):
    result = frame.result if isinstance(frame.result, dict) else {}
    return result.get('no_speech_prob'), result.get('avg_logprob')


_WORDS = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*|[\u3400-\u9fff]")


def join_overlapping(left, right):
    """Remove only a literal lexical suffix/prefix match near the chunk boundary.

    Matching ignores case, whitespace and punctuation; retained text keeps the
    decoder's spelling. Mandarin compares characters rather than space words.
    """
    if not left:
        return right
    if not right:
        return left
    before, after = list(_WORDS.finditer(left)), list(_WORDS.finditer(right))
    for size in range(min(len(before), len(after), 40), 0, -1):
        a = [m.group().casefold() for m in before[-size:]]
        b = [m.group().casefold() for m in after[:size]]
        if a != b:
            continue
        # One common Chinese character is too little evidence of overlap.
        if size == 1 and '\u3400' <= a[0][0] <= '\u9fff':
            continue
        right = right[after[size - 1].end():].lstrip(' ,.!?;:，。！？；：')
        break
    if not right:
        return left
    separator = '' if ('\u3400' <= left[-1] <= '\u9fff' and
                       '\u3400' <= right[0] <= '\u9fff') else ' '
    return left.rstrip() + separator + right


@dataclass
class _Speech:
    generation: int
    number: int
    user_id: str = ''
    text: str = ''
    lang: str = 'en'
    nsp: float | None = None
    alp_sum: float = 0.0
    alp_count: int = 0
    failed: bool = False
    audio_bytes: int = 0


PREROLL_S = 2


class HollieWhisperMLX(WhisperSTTServiceMLX):
    dump = None          # optional callable: True in test sessions
    dump_dir = None      # where segment WAVs go (on the M1 only)
    on_transcript = None  # optional callback(text, lang, nsp, alp, raw=None)
    on_error = None       # optional callback(message)

    def __init__(self, *, chunk_s=15.0, overlap_s=0.5, max_pending_chunks=8,
                 max_transcript_chars=32768, max_segment_s=300.0, spelling_prompt='', zh_prompt=ZH_PROMPT, **kwargs):
        if not 0 < chunk_s <= 30 or not 0 <= overlap_s < chunk_s / 2:
            raise ValueError('invalid STT chunk/overlap duration')
        if max_pending_chunks < 1 or max_transcript_chars < 1 or max_segment_s <= 0:
            raise ValueError('invalid STT memory bounds')
        super().__init__(**kwargs)
        self._spelling_prompt = spelling_prompt or None
        self._zh_prompt = zh_prompt or None
        self._chunk_s, self._overlap_s = chunk_s, overlap_s
        self._max_transcript_chars = max_transcript_chars
        self._max_segment_s = max_segment_s
        self._segment_queue = asyncio.Queue(maxsize=max_pending_chunks)
        self._generation = 0
        self._capture = None
        self._decoder_lock = asyncio.Lock()
        self._qwen = None  # the Qwen3-ASR model, loaded on first use
        self._qwen_lock = threading.Lock()
        self._decoder_task = None

    def discard_pending(self):
        """New wake/cancel boundary: invalidate in-flight work without racing MLX.

        The serialized decoder may finish, but its old generation cannot publish
        callbacks, transcript frames or errors into the new conversation.
        """
        self._generation += 1
        if self._capture is not None:
            self._capture.failed = True
        # Speech detection still "on" (room noise, or talking straight into the wake word): it sends no new start
        # until a clear pause, so capture the rest of this speech afresh instead of hearing nothing (2026-12-11).
        self._capture = (_Speech(self._generation, self._segment_count, self._user_id)
                         if self._user_speaking and self._capture is not None else None)
        self._user_speaking = self._capture is not None
        self._audio_buffer.clear()
        while not self._segment_queue.empty():
            self._segment_queue.get_nowait()
            self._segment_queue.task_done()

    async def _cancel_segment_task(self):
        self.discard_pending()
        await super()._cancel_segment_task()

    async def _handle_user_started_speaking(self, frame):
        await super()._handle_user_started_speaking(frame)
        self._capture = _Speech(self._generation, self._segment_count, self._user_id)

    async def _fail_speech(self, speech, message):
        if speech.failed or speech.generation != self._generation:
            return
        speech.failed = True
        speech.text = ''
        logger.warning(message)
        if self.on_error is not None:
            self.on_error(message)
        await self.push_error_frame(ErrorFrame(error=message))

    async def _queue_chunk(self, speech, audio, final=False):
        if speech.failed or speech.generation != self._generation:
            return
        try:
            self._segment_queue.put_nowait((audio, speech, final))
        except asyncio.QueueFull:
            await self._fail_speech(speech, 'stt failed: audio queue limit')

    async def process_audio_frame(self, frame, direction):
        self._user_id = frame.user_id if isinstance(frame, UserAudioRawFrame) else ''
        if not self._user_speaking or self._capture is None:
            # Keep two seconds of pre-roll (bounded by the chunk size, including oversized inputs): the
            # detector can start ~1.5 s into a soft opening, and one second lost the first words.
            keep = min(PREROLL_S * (self._audio_buffer_size_1s or self.sample_rate * 2),
                       max(2, int(self._chunk_s * self.sample_rate) * 2))
            self._audio_buffer += frame.audio[-keep:]
            del self._audio_buffer[:-keep]
            return
        speech = self._capture
        speech.user_id = self._user_id
        speech.audio_bytes += len(frame.audio)
        if speech.audio_bytes > self._max_segment_s * self.sample_rate * 2:
            await self._fail_speech(speech, 'stt failed: speech duration limit')
        if speech.failed:
            self._audio_buffer.clear()
            return
        chunk_bytes = max(2, int(self._chunk_s * self.sample_rate) * 2)
        overlap_bytes = int(self._overlap_s * self.sample_rate) * 2
        incoming = memoryview(frame.audio)
        while incoming and not speech.failed:
            take = min(chunk_bytes - len(self._audio_buffer), len(incoming))
            self._audio_buffer += incoming[:take]
            incoming = incoming[take:]
            if len(self._audio_buffer) == chunk_bytes:
                await self._queue_chunk(speech, bytes(self._audio_buffer))
                self._audio_buffer = self._audio_buffer[-overlap_bytes:] if overlap_bytes else bytearray()
        if speech.failed:
            self._audio_buffer.clear()

    async def _handle_user_stopped_speaking(self, frame):
        self._user_speaking = False
        speech, self._capture = self._capture, None
        if speech is not None and self.is_usable:
            # An empty/filtered final decode still flushes earlier valid chunks.
            audio = bytes(self._audio_buffer) + self._trailing_silence()
            await self._queue_chunk(speech, audio, final=True)
        self._audio_buffer.clear()

    async def stop(self, frame):
        # Graceful shutdown includes speech that has not received its VAD stop.
        if self._capture is not None:
            await self._handle_user_stopped_speaking(None)
        await super().stop(frame)

    async def _segment_task_handler(self):
        while True:
            job = await self._segment_queue.get()
            try:
                if job is None:
                    return
                await self._process_chunk(job)
            finally:
                self._segment_queue.task_done()

    async def _process_chunk(self, job):
        audio, speech, final = job
        if speech.failed or speech.generation != self._generation:
            return
        try:
            if audio:
                self._record_stt_audio_usage(audio)
                await self.emit_stt_usage_metrics()
                text, lang, nsp, alp, _ = await self._decode_audio(audio)
                if speech.failed or speech.generation != self._generation:
                    return
                if len(text) > self._max_transcript_chars:
                    await self._fail_speech(speech, 'stt failed: text limit')
                    return
                if text:
                    assembled = join_overlapping(speech.text, text)
                    if len(assembled) > self._max_transcript_chars:
                        await self._fail_speech(speech, 'stt failed: text limit')
                        return
                    speech.text, speech.lang = assembled, lang
                    if nsp is not None:
                        speech.nsp = max(speech.nsp, nsp) if speech.nsp is not None else nsp
                    if alp is not None:
                        speech.alp_sum += alp
                        speech.alp_count += 1
            if final and speech.text:
                self._transcribing_segment = speech.number
                alp = speech.alp_sum / speech.alp_count if speech.alp_count else None
                async for frame in self._transcript_frames(speech.text, speech.lang, speech.nsp, alp,
                                                            speech.text, speech.user_id):
                    # A wake can arrive during tracing hooks.
                    if speech.generation == self._generation:
                        await self.process_generator(_one_frame(frame))
        except Exception as error:
            await self._fail_speech(speech, f'stt failed: {type(error).__name__}')

    def _dump(self, audio):
        import time, wave
        from pathlib import Path
        d = Path(self.dump_dir)
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        with wave.open(str(d/f'segment-{time.time_ns()}.wav'), 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(audio)

    def _qwen_decode(self, samples):
        """Qwen3-ASR (through mlx-audio): far better Mandarin than Whisper small, and faster on the M1. It gives no
        no-speech or log-probability scores (the follow-up check then relies on its classifier), and an empty text
        for noise and silence."""
        with self._qwen_lock:  # warm() runs in its own thread at startup
            if self._qwen is None:
                from mlx_audio.stt.utils import load
                self._qwen = load(self._settings.model)
            out = self._qwen.generate(samples)
        raw = (out.text or '').strip()
        langs = out.language if isinstance(out.language, (list, tuple)) else [out.language]
        lang = 'zh' if (any(str(x).lower().startswith(('chinese', 'zh', 'cantonese', 'yue')) for x in langs)
                        or re.search(r'[\u3400-\u9fff]', raw)) else 'en'
        if lang == 'zh':
            from zhconv import convert
            raw = convert(raw, 'zh-cn')
        if self.dump is not None and self.dump():
            self._dump((samples * 32768).astype(np.int16).tobytes())
        logger.debug(f'stt chunk {len(samples) / 16000:.2f}s lang={lang} text={raw!r}')
        return raw, lang, None, None, raw

    def warm(self):
        """Load the model now (blocking), so the first question doesn't wait ~2 s for it."""
        if is_qwen(self._settings.model):
            self._qwen_decode(np.zeros(16000, np.float32))
            return
        import mlx_whisper
        mlx_whisper.transcribe(np.zeros(16000, np.float32), path_or_hf_repo=self._settings.model, language=None)

    async def _decode_audio(self, audio):
        # Shield the actual decoder, retaining its lock if the worker is cancelled.
        # A restart can queue work but can never run MLX concurrently with it.
        async def decode():
            async with self._decoder_lock:
                await self.start_processing_metrics()
                try:
                    samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
                    if is_qwen(self._settings.model):
                        return await asyncio.to_thread(self._qwen_decode, samples)
                    import mlx_whisper
                    chunk = await asyncio.to_thread(mlx_whisper.transcribe, samples,
                                                    path_or_hf_repo=self._settings.model,
                                                    temperature=self._settings.temperature, language=None,
                                                    initial_prompt=self._spelling_prompt)
                    # (not when English words were heard: a Mandarin-only pass translates them, "kitchen" -> 客厅)
                    if (chunk.get('language') == 'zh' and self._zh_prompt
                            and not re.search(r'[A-Za-z]', chunk.get('text') or '')):
                        second = await asyncio.to_thread(mlx_whisper.transcribe, samples,
                                                         path_or_hf_repo=self._settings.model,
                                                         temperature=self._settings.temperature, language='zh',
                                                         initial_prompt=self._zh_prompt)
                        if (confidence(second) > confidence(chunk)
                                and not _echo(second.get('text') or '', chunk.get('text') or '', self._zh_prompt)):
                            chunk = dict(second, language='zh')
                    text, lang, nsp, alp = summarize(chunk, self._settings.no_speech_prob)
                    raw = (chunk.get('text') or '').strip()
                    if self.dump is not None and self.dump():
                        self._dump(audio)
                    logger.debug(f'stt chunk {len(audio) / 32000:.2f}s lang={lang} '
                                 f'nsp={nsp} alp={alp} text={text!r}')
                    return text, lang, nsp, alp, raw
                finally:
                    await self.stop_processing_metrics()
        # A cancelled caller must not leave a new waiter behind the active
        # decoder. Repeated wake/cancel cycles retain just that one active task.
        while self._decoder_task is not None and not self._decoder_task.done():
            try:
                await asyncio.shield(self._decoder_task)
            except Exception:
                pass  # The prior request owns its error reporting.
        task = asyncio.create_task(decode())
        self._decoder_task = task
        # Retrieve exceptions even if cancellation leaves the decoder running.
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        return await asyncio.shield(task)

    async def _transcript_frames(self, text, lang, nsp, alp, raw, user_id):
        if self.on_transcript is not None and (text or raw):
            self.on_transcript(text, lang, nsp, alp, raw)
        if text:
            language = Language.ZH if lang == 'zh' else Language.EN
            await self._handle_transcription(text, True, language)
            yield TranscriptionFrame(text, user_id, time_now_iso8601(), language,
                                     result={'no_speech_prob': nsp, 'avg_logprob': alp})

    async def run_stt(self, audio):
        """Single-buffer compatibility path for offline benchmarks and probes."""
        try:
            text, lang, nsp, alp, raw = await self._decode_audio(audio)
            async for frame in self._transcript_frames(text, lang, nsp, alp, raw, self._user_id):
                yield frame
        except Exception as error:
            message = f'stt failed: {type(error).__name__}'
            logger.warning(message)
            if self.on_error is not None:
                self.on_error(message)
            yield ErrorFrame(error=message)


async def _one_frame(frame):
    yield frame


def make_stt(settings):
    # Protect earlier nonfinal text while the latest segment is still decoding.
    return HollieWhisperMLX(settings=HollieWhisperMLX.Settings(model=settings.stt_model, language=None),
                            ttfs_p99_latency=settings.stt_wait_s,
                            chunk_s=settings.stt_chunk_s, overlap_s=settings.stt_overlap_s,
                            max_segment_s=settings.turn_cap_s, spelling_prompt=settings.stt_prompt)
