"""Incremental STT tests exercise real audio/worker paths with a cheap decoder."""
import asyncio
import unittest
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pipecat.frames.frames import (InputAudioRawFrame, TranscriptionFrame,
                                  VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame,
                                  CancelFrame, EndFrame)
from pipecat.processors.frame_processor import FrameDirection
from hollie_pipecat.stt import HollieWhisperMLX


class ChunkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("real MLX decoding forbidden in fake decoder tests")
        patcher = patch.dict(sys.modules, {"mlx_whisper": SimpleNamespace(transcribe=forbidden)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_service(self, results, **kwargs):
        stt = HollieWhisperMLX(chunk_s=.1, overlap_s=.02, sample_rate=16000,
                               trailing_silence_secs=0, **kwargs)
        stt._sample_rate = 16000
        stt._audio_buffer_size_1s = 32000
        self.frames = []
        async def push(frame, direction=FrameDirection.DOWNSTREAM):
            if isinstance(frame, TranscriptionFrame):
                frame.finalized = stt._transcribing_segment == stt._segment_count
            self.frames.append(frame)
        async def cancel_task(task):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        stt.cancel_task = cancel_task
        stt.push_frame = push
        stt.push_error_frame = push
        stt._handle_transcription = AsyncMock()
        self.decoded = []
        async def decode(audio):
            self.decoded.append(audio)
            result = results.pop(0)
            if isinstance(result, Exception):
                raise result
            if isinstance(result, asyncio.Event):
                await result.wait()
                return ('stale', 'en', .1, -.2, 'stale')
            return (result, 'zh' if any('\u3400' <= c <= '\u9fff' for c in result) else 'en', .1, -.2, result)
        stt._decode_audio = decode
        stt._segment_task = asyncio.create_task(stt._segment_task_handler())
        self.addAsyncCleanup(self.close_service, stt)
        return stt

    async def close_service(self, stt):
        if stt._segment_task:
            stt._segment_task.cancel()
            try:
                await stt._segment_task
            except asyncio.CancelledError:
                pass

    async def feed(self, stt, samples):
        await stt.process_audio_frame(InputAudioRawFrame(b'\x01\x00' * samples, 16000, 1),
                                      FrameDirection.DOWNSTREAM)

    async def drain(self, stt):
        for _ in range(20):
            await asyncio.sleep(0)

    def texts(self):
        return [f for f in self.frames if isinstance(f, TranscriptionFrame)]

    async def test_decodes_before_vad_stop_but_only_publishes_assembled_final(self):
        stt = self.make_service(['the beginning boundary', 'boundary middle end'])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        await self.drain(stt)
        self.assertEqual(len(self.decoded), 1)
        self.assertEqual(self.texts(), [])
        stt._handle_transcription.assert_not_awaited()
        await self.feed(stt, 400)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual([f.text for f in self.texts()], ['the beginning boundary middle end'])
        self.assertTrue(self.texts()[0].finalized)
        self.assertLessEqual(max(map(len, self.decoded)), 3200)

    async def test_empty_final_tail_keeps_previous_words_once(self):
        stt = self.make_service(['first last', ''])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual([f.text for f in self.texts()], ['first last'])

    async def test_mandarin_and_mixed_overlap(self):
        stt = self.make_service(['开始在厨房', '在厨房 turn on', 'turn on 灯结束'])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 2880)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual([f.text for f in self.texts()], ['开始在厨房 turn on 灯结束'])

    async def test_resumed_vad_marks_old_segment_nonfinal(self):
        blocker = asyncio.Event()
        stt = self.make_service([blocker, 'new'])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 100)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        blocker.set()
        await self.drain(stt)
        self.assertFalse(self.texts()[0].finalized)
        await self.feed(stt, 100)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertTrue(self.texts()[-1].finalized)

    async def test_new_wake_discards_inflight_and_queued_text(self):
        blocker = asyncio.Event()
        stt = self.make_service([blocker, 'fresh'])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        await self.drain(stt)
        await self.feed(stt, 200)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        stt.discard_pending()
        blocker.set()
        await self.drain(stt)
        self.assertEqual(self.texts(), [])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 100)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual([f.text for f in self.texts()], ['fresh'])

    async def test_wake_while_speech_detection_is_on_still_hears_the_question(self):
        # 2026-12-11: a wake word spoken while the speech detector was already "on" (room noise, or talking straight
        # into it) dropped the capture; the detector sends no new start until a clear pause, so nothing was heard
        stt = self.make_service(['old words', 'what time is it', ''])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        await self.drain(stt)
        stt.discard_pending()  # the wake word, mid-speech: no new VAD start follows
        await self.feed(stt, 1600)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual([f.text for f in self.texts()], ['what time is it'])

    async def test_decoder_error_rejects_whole_segment_and_reports_error(self):
        stt = self.make_service(['partial unsafe', ValueError('private details'), 'new valid'])
        errors = []
        stt.on_error = errors.append
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual(self.texts(), [])
        self.assertEqual(errors, ['stt failed: ValueError'])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 100)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual([f.text for f in self.texts()], ['new valid'])

    async def test_overload_is_bounded_and_never_publishes_partial(self):
        blocker = asyncio.Event()
        stt = self.make_service([blocker], max_pending_chunks=2)
        errors = []
        stt.on_error = errors.append
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        await self.drain(stt)
        await self.feed(stt, 16000)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        self.assertLessEqual(stt._segment_queue.qsize(), 2)
        self.assertLessEqual(len(stt._audio_buffer), 3200)
        blocker.set()
        await self.drain(stt)
        self.assertEqual(self.texts(), [])
        self.assertTrue(any('queue' in e for e in errors))

    async def test_text_overflow_rejects_segment(self):
        stt = self.make_service(['a' * 101], max_transcript_chars=100)
        errors = []
        stt.on_error = errors.append
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 100)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual(self.texts(), [])
        self.assertTrue(any('text' in e for e in errors))

    async def test_duration_limit_discards_all_text(self):
        stt = self.make_service(['unsafe'], max_segment_s=.05)
        errors = []
        stt.on_error = errors.append
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual(self.texts(), [])
        self.assertTrue(any('duration' in e for e in errors))

    async def test_preroll_larger_than_small_chunk_stays_bounded(self):
        stt = self.make_service(['beginning', 'beginning end', ''])
        await self.feed(stt, 16000)
        self.assertLessEqual(len(stt._audio_buffer), 3200)
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 400)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual([f.text for f in self.texts()], ['beginning end'])

    async def test_cancel_drops_queued_and_inflight_work(self):
        blocker = asyncio.Event()
        stt = self.make_service([blocker])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        await self.drain(stt)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await stt._cancel_segment_task()
        blocker.set()
        self.assertEqual(stt._segment_queue.qsize(), 0)
        self.assertEqual(len(stt._audio_buffer), 0)
        self.assertEqual(self.texts(), [])

    async def test_graceful_stop_flushes_active_speech(self):
        stt = self.make_service(['last word'])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 100)
        # Base STTService.stop handles unrelated metrics task lifecycle.
        from pipecat.services.stt_service import STTService
        with patch.object(STTService, 'stop', new=AsyncMock()):
            await stt.stop(EndFrame())
        self.assertEqual([f.text for f in self.texts()], ['last word'])

    async def test_cancelled_decode_stays_serialized_without_orphan_waiters(self):
        stt = self.make_service([])
        # Restore the real MLX entrypoint but replace only hardware inference.
        stt._decode_audio = HollieWhisperMLX._decode_audio.__get__(stt)
        stt.start_processing_metrics = AsyncMock()
        stt.stop_processing_metrics = AsyncMock()
        entered, release = threading.Event(), threading.Event()
        calls = []
        def decoder(*args, **kwargs):
            calls.append(1)
            entered.set()
            release.wait(3)
            return {'segments': []}
        sys.modules['mlx_whisper'] = SimpleNamespace(transcribe=decoder)
        first = asyncio.create_task(stt._decode_audio(b'\x00\x00'))
        try:
            for _ in range(100):
                if entered.is_set():
                    break
                await asyncio.sleep(.001)
            self.assertTrue(entered.is_set())
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            followers = []
            for _ in range(4):
                follower = asyncio.create_task(stt._decode_audio(b'\x00\x00'))
                await asyncio.sleep(0)
                follower.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await follower
                followers.append(follower)
            pending = [t for t in asyncio.all_tasks() if '_decode_audio.<locals>.decode' in
                       getattr(t.get_coro(), '__qualname__', '') and not t.done()]
            self.assertEqual(len(pending), 1)
            release.set()
            await stt._decode_audio(b'\x00\x00')
            self.assertEqual(len(calls), 2)
        finally:
            release.set()

    async def test_preroll_keeps_two_seconds_for_a_late_speech_start(self):
        # Speaker-to-mic loop 2026-12-08: the detector started ~1.5 s into soft openings, and one second of
        # pre-roll lost them ("What is the weather like..." -> "The weather like...", "Remember that the yellow
        # box..." -> "The box..."). Two seconds keeps the opening words.
        stt = HollieWhisperMLX(chunk_s=15, overlap_s=.5, sample_rate=16000, trailing_silence_secs=0)
        stt._sample_rate = 16000
        stt._audio_buffer_size_1s = 32000
        await self.feed(stt, 16000 * 3)
        self.assertEqual(len(stt._audio_buffer), 2 * 32000)

    async def test_preroll_is_excluded_from_speech_duration_cap(self):
        stt = self.make_service(['beginning', 'beginning end'], max_segment_s=.1)
        await self.feed(stt, 400)
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await self.drain(stt)
        self.assertEqual([f.text for f in self.texts()], ['beginning end'])

    async def test_queue_join_finishes_after_final_and_discard(self):
        stt = self.make_service(['joined'])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 100)
        await stt._handle_user_stopped_speaking(VADUserStoppedSpeakingFrame())
        await asyncio.wait_for(stt._segment_queue.join(), .1)
        self.assertEqual([f.text for f in self.texts()], ['joined'])
        await stt._handle_user_started_speaking(VADUserStartedSpeakingFrame())
        await self.feed(stt, 1600)
        stt.discard_pending()
        await asyncio.wait_for(stt._segment_queue.join(), .1)

    async def test_sdk_pipeline_decodes_while_speaking_then_emits_one_final_assembly(self):
        from dataclasses import dataclass
        from pipecat.frames.frames import DataFrame
        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.processors.frame_processor import FrameProcessor
        from pipecat.tests.utils import SleepFrame, run_test

        @dataclass
        class Checkpoint(DataFrame):
            pass

        decoded, callbacks, snapshots = [], [], []
        stt = HollieWhisperMLX(chunk_s=.1, overlap_s=.02, sample_rate=16000,
                               trailing_silence_secs=0, ttfs_p99_latency=30)
        results = ['the beginning boundary', 'boundary middle end']

        async def decode(audio):
            decoded.append((len(audio), stt._user_speaking))
            text = results.pop(0)
            return text, 'en', .1, -.2, text
        stt._decode_audio = decode
        stt.on_transcript = lambda text, *args: callbacks.append(text)

        class Observe(FrameProcessor):
            def __init__(self):
                super().__init__()
                self.transcripts = []

            async def process_frame(self, frame, direction):
                await super().process_frame(frame, direction)
                if isinstance(frame, TranscriptionFrame):
                    self.transcripts.append(frame)
                if isinstance(frame, Checkpoint):
                    snapshots.append((len(decoded), list(self.transcripts), list(callbacks)))
                await self.push_frame(frame, direction)

        def audio():
            return InputAudioRawFrame(b'\x01\x00' * 320, 16000, 1)

        # Audio frames are immediate in Pipecat. Pace each <=20ms frame and
        # checkpoint so later immediate audio cannot overtake the checkpoint.
        frames = [VADUserStartedSpeakingFrame(), SleepFrame(sleep=.01)]
        for _ in range(5):
            frames.extend([audio(), SleepFrame(sleep=.005)])
        frames.extend([SleepFrame(sleep=.02), Checkpoint(), SleepFrame(sleep=.01),
                       audio(), SleepFrame(sleep=.01),
                       VADUserStoppedSpeakingFrame(), SleepFrame(sleep=.03)])
        downstream, _ = await run_test(Pipeline([stt, Observe()]), frames_to_send=frames)
        transcripts = [f for f in downstream if isinstance(f, TranscriptionFrame)]
        self.assertEqual(snapshots, [(1, [], [])])
        self.assertTrue(decoded[0][1], 'first decode must occur before VAD stop')
        self.assertEqual(len(decoded), 2)
        self.assertLessEqual(max(size for size, _ in decoded), 3200)
        self.assertEqual([f.text for f in transcripts], ['the beginning boundary middle end'])
        self.assertTrue(transcripts[0].finalized, 'real SDK must set latest-segment finalized')
        self.assertEqual(callbacks, ['the beginning boundary middle end'])


class MandarinSecondPassTests(unittest.IsolatedAsyncioTestCase):
    """Bench 2026-12-08 (tools/stt_zh_bench.py, 68 Mandarin eval lines): a second Mandarin-only pass with household
    words, kept when Whisper is more confident in it, took room-degraded exact transcripts from 27 to 40 of 68.
    English turns decode once."""

    def setUp(self):
        patcher = patch.dict(sys.modules, {})
        patcher.start()
        self.addCleanup(patcher.stop)

    async def decode(self, results, zh_prompt='客厅，主卧'):
        stt = HollieWhisperMLX(chunk_s=15, overlap_s=.5, sample_rate=16000, trailing_silence_secs=0,
                               zh_prompt=zh_prompt)
        stt.start_processing_metrics = AsyncMock()
        stt.stop_processing_metrics = AsyncMock()
        calls = []

        def decoder(samples, **kwargs):
            calls.append(kwargs)
            return results[len(calls) - 1]
        sys.modules['mlx_whisper'] = SimpleNamespace(transcribe=decoder)
        text, lang, *_ = await stt._decode_audio(b'\x00\x00' * 1600)
        return text, lang, calls

    @staticmethod
    def result(text, lang, alp):
        return {'language': lang, 'text': text,
                'segments': [{'text': text, 'avg_logprob': alp, 'no_speech_prob': .01, 'tokens': [1, 2, 3]}]}

    async def test_more_confident_mandarin_pass_wins(self):
        text, lang, calls = await self.decode([self.result('打开主握的灯', 'zh', -.9), self.result('打开主卧的灯', 'zh', -.3)])
        self.assertEqual((text, lang), ('打开主卧的灯', 'zh'))
        self.assertEqual((calls[1]['language'], calls[1]['initial_prompt']), ('zh', '客厅，主卧'))

    async def test_less_confident_pass_is_dropped(self):
        text, _, calls = await self.decode([self.result('鲸鱼是鱼吗', 'zh', -.2), self.result('金鱼是鱼吗', 'zh', -.6)])
        self.assertEqual(text, '鲸鱼是鱼吗')
        self.assertEqual(len(calls), 2)

    async def test_english_decodes_once(self):
        text, lang, calls = await self.decode([self.result('Turn on the lights.', 'en', -.3)])
        self.assertEqual((text, lang, len(calls)), ('Turn on the lights.', 'en', 1))

    async def test_no_prompt_no_second_pass(self):
        _, _, calls = await self.decode([self.result('打开主握的灯', 'zh', -.9)], zh_prompt='')
        self.assertEqual(len(calls), 1)


class MixedSpeechTests(MandarinSecondPassTests):
    """Eval 2026-12-08: "把 kitchen 的灯打开" came back from the Mandarin-only pass as "把客厅的灯打开": the wrong room.
    A first pass with English words in it is kept as heard."""

    async def test_code_switched_first_pass_is_kept(self):
        text, _, calls = await self.decode([self.result('把T-Tune的灯打开', 'zh', -.9), self.result('把客厅的灯打开', 'zh', -.2)])
        self.assertEqual((text, len(calls)), ('把T-Tune的灯打开', 1))


class PromptEchoTests(MandarinSecondPassTests):
    """Review 2026-12-08: Whisper can copy its prompt on unclear audio, and a copy scores high; it must never win."""

    async def test_prompt_echo_is_rejected(self):
        from hollie_pipecat.stt import ZH_PROMPT
        text, _, _ = await self.decode([self.result('嗯', 'zh', -.9), self.result('客厅、主卧、客房', 'zh', -.1)],
                                       zh_prompt=ZH_PROMPT)
        self.assertEqual(text, '嗯')

    async def test_much_longer_second_pass_is_rejected(self):
        text, _, _ = await self.decode([self.result('开灯', 'zh', -.9), self.result('打开客厅的灯然后关掉厨房的灯吧', 'zh', -.1)])
        self.assertEqual(text, '开灯')

    def test_prompt_has_no_commands(self):
        from hollie_pipecat.stt import ZH_PROMPT
        self.assertNotRegex(ZH_PROMPT, r'打开|关掉|调暗|设成|提醒我|记住|忘掉|把')


class QwenAsrTests(unittest.IsolatedAsyncioTestCase):
    """Bench 2026-12-11 (50 clips from Hollie's own mic, Pixel-played): Whisper small heard 79% of English and 19% of
    Mandarin questions right, Qwen3-ASR 0.6B all 50, decoding in 0.30 s on the M1 against Whisper's 0.56 s."""

    async def decode(self, out):
        loads, calls = [], []

        class Model:
            def generate(self, samples, **kwargs):
                calls.append((len(samples), kwargs))
                return SimpleNamespace(text=out[0], language=[out[1]])
        utils = SimpleNamespace(load=lambda repo: loads.append(repo) or Model())
        mods = {'mlx_audio': SimpleNamespace(), 'mlx_audio.stt': SimpleNamespace(), 'mlx_audio.stt.utils': utils,
                'mlx_whisper': SimpleNamespace(transcribe=lambda *a, **k: self.fail('Whisper must not run'))}
        with patch.dict(sys.modules, mods):
            stt = HollieWhisperMLX(settings=HollieWhisperMLX.Settings(model='mlx-community/Qwen3-ASR-0.6B-8bit',
                                                                      language=None),
                                   chunk_s=15, overlap_s=.5, sample_rate=16000, trailing_silence_secs=0)
            stt.start_processing_metrics = AsyncMock()
            stt.stop_processing_metrics = AsyncMock()
            first = await stt._decode_audio(b'\x00\x00' * 1600)
            await stt._decode_audio(b'\x00\x00' * 1600)
        return first, loads, calls

    async def test_mandarin(self):
        (text, lang, nsp, alp, raw), loads, calls = await self.decode(('三乘以七等于多少？', 'Chinese'))
        self.assertEqual((text, lang, nsp, alp), ('三乘以七等于多少？', 'zh', None, None))
        self.assertEqual(loads, ['mlx-community/Qwen3-ASR-0.6B-8bit'])  # loaded once, kept
        self.assertEqual(calls[0][0], 1600)

    async def test_mandarin_without_a_language_label(self):
        (text, lang, *_), _, _ = await self.decode(('三乘以七等于多少？', None))
        self.assertEqual(lang, 'zh')

    async def test_english_and_silence(self):
        (text, lang, *_), _, _ = await self.decode(('How many legs does a spider have?', 'English'))
        self.assertEqual((text, lang), ('How many legs does a spider have?', 'en'))
        (text, *_), _, _ = await self.decode(('', 'None'))
        self.assertEqual(text, '')
