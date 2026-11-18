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
class SpokenTextTests(unittest.TestCase):
    def test_chinese_name_inside_an_english_sentence_gets_the_chinese_voice(self):
        # heard live 2026-11-18: the English voice read each character as "Chinese letter"
        plan = voice_plan('A dental appointment for 小明 at 5 PM.', 'af_heart', 'zf_xiaobei')
        self.assertEqual(plan, [('A dental appointment for', 'af_heart', 'en-us'), ('小明', 'zf_xiaobei', 'cmn'),
                                ('at 5 PM.', 'af_heart', 'en-us')])

    def test_mostly_chinese_sentence_stays_whole(self):
        self.assertEqual(voice_plan('我想去 Costco 买东西。', 'af_heart', 'zf_xiaobei'),
                         [('我想去 Costco 买东西。', 'zf_xiaobei', 'cmn')])

    def test_markdown_is_not_read_aloud(self):
        from hollie_pipecat.voice import spoken
        self.assertEqual(spoken('- **Thursday, Nov 19:** piano lesson.'), 'Thursday, Nov 19: piano lesson.')
        self.assertEqual(spoken('1. `Soccer` at _four_'), 'Soccer at four')
        self.assertEqual(spoken('# Today'), 'Today')
        self.assertEqual(spoken('It is 3 * 4.'), 'It is 3 * 4.')
        self.assertEqual(spoken('**'), '')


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


@unittest.skipUnless(HAVE_MODELS, 'Kokoro model files not on this machine')
class ReadyLineTests(unittest.IsolatedAsyncioTestCase):
    async def test_ready_line_is_not_synthesized_again(self):
        from pipecat.frames.frames import TTSSpeakFrame
        from pipecat.tests.utils import SleepFrame, run_test
        from hollie_pipecat.voice import BilingualTTS, prerender
        tts = BilingualTTS(str(MODELS/'kokoro-v1.0.int8.onnx'), str(MODELS/'voices-v1.0.bin'),
                           voice_en='af_heart', voice_zh='zf_xiaobei')
        tts.ready = prerender(tts, ["I'm here and listening."])

        def never(*a, **k):
            raise AssertionError('synthesized a ready line')
        tts._kokoro.create_stream = never
        down, _ = await run_test(tts, frames_to_send=[TTSSpeakFrame("I'm here and listening."), SleepFrame(sleep=1)])
        audio = b''.join(f.audio for f in down if isinstance(f, TTSAudioRawFrame))
        self.assertGreater(len(audio), 24000)  # over half a second of speech
