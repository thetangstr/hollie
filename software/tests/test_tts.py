from threading import Event
import unittest

from hollie_assistant.config import ConfigError
from hollie_assistant.service_config import ServiceSettings
from hollie_assistant.tts import FallbackTTS, KokoroVoice, split_sentences


class FakeEngine:
    def __init__(self): self.calls = []
    def create(self, text, voice, speed, lang):
        self.calls.append((text, voice, speed, lang))
        return [0.0] * 10, 24000


class Player:
    def __init__(self, on_play=None): self.played, self.on_play = [], on_play
    def __call__(self, samples, rate, cancel):
        self.played.append((len(samples), rate))
        if self.on_play: self.on_play(len(self.played))


class TTSTests(unittest.TestCase):
    def test_split_sentences(self):
        self.assertEqual(split_sentences('Hi, I am Hollie. The capital is Canberra! Want more? Ok'),
                         ['Hi, I am Hollie.', 'The capital is Canberra!', 'Want more?', 'Ok'])
        self.assertEqual(split_sentences('  '), [])
        self.assertEqual(split_sentences('It costs 3.50 dollars.'), ['It costs 3.50 dollars.'])

    def test_long_first_sentence_is_split_at_a_pause(self):
        long = 'There are seven continents: Africa, Antarctica, Asia, Europe, North America, South America and Oceania.'
        self.assertEqual(split_sentences(long + ' That is common.'),
                         ['There are seven continents:', 'Africa, Antarctica, Asia, Europe, North America, South America and Oceania.',
                          'That is common.'])
        self.assertEqual(split_sentences('Short one, with a comma. Next.'), ['Short one, with a comma.', 'Next.'])

    def test_speaks_sentences_in_order(self):
        engine, player = FakeEngine(), Player()
        KokoroVoice(None, None, voice='af_heart', speed=1.1, engine=engine, play=player).speak('One. Two. Three.', Event())
        self.assertEqual([c[0] for c in engine.calls], ['One.', 'Two.', 'Three.'])
        self.assertEqual(engine.calls[0][1:], ('af_heart', 1.1, 'en-us'))
        self.assertEqual(len(player.played), 3)

    def test_first_sentence_gets_lead_in_silence(self):
        engine, player = FakeEngine(), Player()
        KokoroVoice(None, None, engine=engine, play=player, lead_s=0.25).speak('One. Two.', Event())
        self.assertEqual(player.played, [(10 + 6000, 24000), (10, 24000)])  # 0.25 s at 24 kHz, first only

    def test_records_first_audio_time(self):
        v = KokoroVoice(None, None, engine=FakeEngine(), play=Player())
        v.speak('One.', Event())
        self.assertIsNotNone(v.last_first_audio_s)
        self.assertIsNone(FallbackTTS(type('B', (), {'speak': lambda s, t, c: (_ for _ in ()).throw(RuntimeError())})(),
                                      type('P', (), {'speak': lambda s, t, c: None})()).last_first_audio_s)

    def test_prepared_line_skips_synthesis(self):
        engine, player = FakeEngine(), Player()
        v = KokoroVoice(None, None, engine=engine, play=player, lead_s=0.0)
        v.prepare(['Let me think about that.'])
        self.assertEqual(len(engine.calls), 1)
        v.speak('Let me think about that.', Event())
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(len(player.played), 1)

    def test_cancel_stops_before_next_sentence(self):
        cancel = Event()
        player = Player(on_play=lambda n: cancel.set())
        KokoroVoice(None, None, engine=FakeEngine(), play=player).speak('One. Two. Three.', cancel)
        self.assertEqual(len(player.played), 1)

    def test_warm_runs_engine_once_and_plays_nothing(self):
        engine, player = FakeEngine(), Player()
        KokoroVoice(None, None, engine=engine, play=player).warm()
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(player.played, [])

    def test_fallback_on_primary_error(self):
        class Broken:
            def speak(self, text, cancel): raise RuntimeError('model missing')
        class Backup:
            def __init__(self): self.spoken = []
            def speak(self, text, cancel): self.spoken.append(text)
        backup = Backup()
        FallbackTTS(Broken(), backup).speak('Hello.', Event())
        self.assertEqual(backup.spoken, ['Hello.'])

    def test_voice_settings_validate(self):
        s = ServiceSettings().validate()
        self.assertEqual((s.tts_engine, s.voice, s.voice_speed), ('kokoro', 'af_heart', 1.0))
        for bad in ({'tts_engine': 'robot'}, {'voice_speed': 3.0}, {'voice': ''}):
            with self.assertRaises(ConfigError):
                ServiceSettings(**bad).validate()


if __name__ == '__main__':
    unittest.main()


class KokoroThreadsTests(unittest.TestCase):
    def test_engine_session_uses_two_threads(self):
        import sys, types
        from hollie_assistant.tts import kokoro_engine
        seen = {}
        ort = types.ModuleType('onnxruntime')
        class SessionOptions: pass
        ort.SessionOptions = SessionOptions
        ort.InferenceSession = lambda path, sess_options, providers: seen.update(path=path, opts=sess_options) or 'session'
        ko = types.ModuleType('kokoro_onnx')
        class Kokoro:
            @staticmethod
            def from_session(session, voices): seen.update(session=session, voices=voices); return 'engine'
        ko.Kokoro = Kokoro
        sys.modules['onnxruntime'], sys.modules['kokoro_onnx'] = ort, ko
        self.addCleanup(sys.modules.pop, 'onnxruntime'); self.addCleanup(sys.modules.pop, 'kokoro_onnx')
        self.assertEqual(kokoro_engine('m.onnx', 'v.bin', threads=2), 'engine')
        self.assertEqual((seen['opts'].intra_op_num_threads, seen['opts'].inter_op_num_threads), (2, 1))
        self.assertEqual((seen['path'], seen['session'], seen['voices']), ('m.onnx', 'session', 'v.bin'))

class BuildVoiceTests(unittest.TestCase):
    def _build(self, **kw):
        import sys, tempfile, types
        from pathlib import Path
        from hollie_assistant import service
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        return service.build(ServiceSettings(home=Path(self.tmp.name), **kw))

    def _fake_engine(self):
        from unittest import mock
        patcher = mock.patch('hollie_assistant.tts.kokoro_engine', lambda *a, **k: FakeEngine())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_kokoro_wraps_piper_backup(self):
        self._fake_engine()
        h = self._build()
        self.assertIsInstance(h.tts, FallbackTTS)
        self.assertEqual(h.tts.primary.voice, 'af_heart')
        self.assertEqual(len(h.tts.primary.engine.calls), 2)  # warm-up + pre-rendered bridge line
        self.assertIn('Let me check that with Gemini.', h.tts.primary.cache)

    def test_kokoro_plays_through_continuous_stream(self):
        import sys, types
        self._fake_engine()
        sd = types.ModuleType('sounddevice')
        class OutputStream:
            def __init__(self, **kw): self.kw = kw
            def start(self): pass
        sd.OutputStream = OutputStream
        sys.modules['sounddevice'] = sd
        self.addCleanup(sys.modules.pop, 'sounddevice')
        from hollie_assistant.audio_out import ContinuousPlayer
        voice = self._build().tts.primary
        self.assertIsInstance(voice.play.__self__, ContinuousPlayer)
        self.assertEqual(voice.lead_s, 0.0)

    def test_piper_when_chosen(self):
        from hollie_assistant.audio import AudioClient
        self.assertIsInstance(self._build(tts_engine='piper').tts, AudioClient)
