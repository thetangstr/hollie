"""Hollie's voice in English and Mandarin: one Kokoro engine, the voice chosen sentence by sentence, so Chinese is
never read by the English voice."""
import re

import numpy as np
from pipecat.frames.frames import ErrorFrame, TTSAudioRawFrame
from pipecat.services.kokoro.tts import KokoroTTSService

LANG = {'en': 'en-us', 'zh': 'cmn'}  # Kokoro (espeak-ng) language names
_CJK = re.compile(r'[一-鿿]')
_LETTER = re.compile(r'[A-Za-z一-鿿]')
_CJK_RUN = re.compile(r'([一-鿿]+)')
_SENTENCE = re.compile(r'.+?(?:[.!?。！？]+|$)\s*', re.S)


def lang_of(sentence):
    """'zh' when at least 30% of the letters are Chinese characters."""
    letters = _LETTER.findall(sentence)
    return 'zh' if letters and len(_CJK.findall(sentence)) / len(letters) >= 0.3 else 'en'


def spoken(text):
    """The text as it should be said: markdown marks (bold, bullets, headings) are not words."""
    text = re.sub(r'\*\*|__|`', '', text)
    text = re.sub(r'^\s*(?:[-•*]|\d+\.|#+)\s+', '', text, flags=re.M)
    return re.sub(r'(?<!\w)[*_](\S(?:.*?\S)?)[*_](?!\w)', r'\1', text).strip()


def voice_plan(text, voice_en, voice_zh):
    """[(text, voice, kokoro language)]: neighbouring pieces in the same language stay together. A mostly Chinese
    sentence is spoken whole by the Chinese voice; Chinese words inside an English sentence (a name on the calendar)
    get the Chinese voice too, or the English voice reads each one as "Chinese letter"."""
    plan = []
    for sentence in (s.strip() for s in _SENTENCE.findall(text)):
        if not sentence:
            continue
        pieces = [sentence] if lang_of(sentence) == 'zh' else [p.strip() for p in _CJK_RUN.split(sentence)]
        for piece in pieces:
            if not piece:
                continue
            lang = 'zh' if _CJK.search(piece) else 'en'
            voice = voice_zh if lang == 'zh' else voice_en
            marks_only = not re.search(r'[\w一-鿿]', piece)  # the full stop after a Chinese name
            if plan and (plan[-1][1] == voice or marks_only):
                plan[-1] = (plan[-1][0] + ('' if marks_only else ' ') + piece, *plan[-1][1:])
            else:
                plan.append((piece, voice, LANG[lang]))
    return plan


class BilingualTTS(KokoroTTSService):
    def __init__(self, model_path, voices_path, voice_en, voice_zh, speed=1.0, **kwargs):
        super().__init__(model_path=model_path, voices_path=voices_path,
                         settings=KokoroTTSService.Settings(voice=voice_en, speed=speed), **kwargs)
        self.voice_en, self.voice_zh, self.speed = voice_en, voice_zh, speed
        self.ready = {}  # {line: 24 kHz PCM} from prerender(): fixed lines sound at once

    async def run_tts(self, text, context_id):
        try:
            text = spoken(text)
            if not text:
                return
            await self.start_tts_usage_metrics(text)
            pcm = self.ready.get(text)
            if pcm is not None:
                await self.stop_ttfb_metrics()
                audio = await self._resampler.resample(pcm, 24000, self.sample_rate)
                yield TTSAudioRawFrame(audio=audio, sample_rate=self.sample_rate, num_channels=1, context_id=context_id)
                return
            for part, voice, lang in voice_plan(text, self.voice_en, self.voice_zh):
                async for samples, rate in self._kokoro.create_stream(part, voice=voice, lang=lang, speed=self.speed):
                    await self.stop_ttfb_metrics()
                    audio = await self._resampler.resample((samples * 32767).astype(np.int16).tobytes(), rate,
                                                           self.sample_rate)
                    yield TTSAudioRawFrame(audio=audio, sample_rate=self.sample_rate, num_channels=1,
                                           context_id=context_id)
        except Exception as e:
            yield ErrorFrame(error=f'tts failed: {type(e).__name__}')
        finally:
            await self.stop_ttfb_metrics()


def prerender(tts, lines):
    """{line: 24 kHz int16 PCM} made once at start, for lines that must sound instantly (bridges, "Yes?")."""
    cache = {}
    for line in lines:
        pcm = []
        for part, voice, lang in voice_plan(line, tts.voice_en, tts.voice_zh):
            samples, rate = tts._kokoro.create(part, voice=voice, lang=lang, speed=tts.speed)
            if rate != 24000:
                raise ValueError(f'unexpected Kokoro rate {rate}')
            pcm.append((samples * 32767).astype(np.int16).tobytes())
        cache[line] = b''.join(pcm)
    return cache
