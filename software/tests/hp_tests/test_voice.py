from pathlib import Path
import unittest

from pipecat.frames.frames import TTSAudioRawFrame

from hollie_pipecat.voice import lang_of, voice_plan

MODELS = Path('/Users/Kailor/Storage/Caches/hollie-models')
HAVE_MODELS = (MODELS/'kokoro-v1.0.int8.onnx').exists()


class LangTests(unittest.TestCase):
    def test_lang_of(self):
        self.assertEqual(lang_of('好的，我来看一下'), 'zh')
        self.assertEqual(lang_of('OK, the Office Main Lights are on.'), 'en')
        self.assertEqual(lang_of('打开厨房的 Main Lights'), 'zh')  # 5 of 14 letters Chinese: ≥ 30%
        self.assertEqual(lang_of('打开 Office Main Lights 了'), 'en')  # 3 of 19: under 30%
        self.assertEqual(lang_of('42.'), 'en')

    def test_mixed_reply_split_by_sentence(self):
        plan = voice_plan('好的。The lights are on.', 'af_heart', 'zf_xiaobei')
        self.assertEqual(plan, [('好的。', 'zf_xiaobei', 'cmn'), ('The lights are on.', 'af_heart', 'en-us')])

    def test_one_language_stays_one_piece(self):
        self.assertEqual(voice_plan('Hello there. How are you?', 'af_heart', 'zf_xiaobei'),
                         [('Hello there. How are you?', 'af_heart', 'en-us')])


@unittest.skipUnless(HAVE_MODELS, 'Kokoro model files not on this machine')
class BilingualTTSTests(unittest.IsolatedAsyncioTestCase):
    def make(self):
        from hollie_pipecat.voice import BilingualTTS
        return BilingualTTS(str(MODELS/'kokoro-v1.0.int8.onnx'), str(MODELS/'voices-v1.0.bin'),
                            voice_en='af_heart', voice_zh='zf_xiaobei')

    async def test_each_sentence_gets_its_voice(self):
        tts = self.make()
        calls = []
        real = tts._kokoro.create_stream

        def spy(text, voice, lang, speed):
            calls.append((text, voice, lang))
            return real(text, voice=voice, lang=lang, speed=speed)
        tts._kokoro.create_stream = spy
        from pipecat.frames.frames import TTSSpeakFrame
        from pipecat.tests.utils import SleepFrame, run_test
        down, _ = await run_test(tts, frames_to_send=[TTSSpeakFrame('好的。The lights are on.'), SleepFrame(sleep=3)])
        self.assertEqual([c[1:] for c in calls], [('zf_xiaobei', 'cmn'), ('af_heart', 'en-us')])
        self.assertTrue(any(isinstance(f, TTSAudioRawFrame) and f.audio for f in down))

    async def test_prerender(self):
        from hollie_pipecat.voice import prerender
        cache = prerender(self.make(), ['Yes?', '让我想一想。'])
        self.assertEqual(set(cache), {'Yes?', '让我想一想。'})
        self.assertTrue(all(len(pcm) > 1000 for pcm in cache.values()))
