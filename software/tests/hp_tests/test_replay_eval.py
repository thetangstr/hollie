import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import wave

import numpy as np


def _write_wav(path, samples):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(np.asarray(samples, dtype=np.int16).tobytes())


def _say_samples(text, rate=150):
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / 'speech.wav'
        subprocess.run(['/usr/bin/say', '-r', str(rate), '-o', str(out), '--data-format=LEI16@16000', text],
                       check=True)
        with wave.open(str(out)) as w:
            s = np.frombuffer(w.readframes(w.getnframes()), np.int16)
    nz = np.where(np.abs(s) > 200)[0]
    return s[:nz[-1] + 1] if len(nz) else s


class ReplayEvalTests(unittest.IsolatedAsyncioTestCase):
    async def test_paused_question_ends_within_half_second_of_9s(self):
        from tools import replay_eval

        d = Path(tempfile.mkdtemp())
        first = _say_samples(
            'Hey Hollie, if we want to invite our friends over for dinner this Saturday evening and cook together',
            rate=155)[:int(4.0 * 16000)]
        second_raw = _say_samples('what time should we start cooking dinner and setting the table tonight?', rate=135)
        second = second_raw[np.linspace(0, len(second_raw) - 1, int(3.8 * 16000)).astype(int)]
        pcm = np.concatenate([
            first,                                  # 0.0 - 4.0 s
            np.zeros(int(1.2 * 16000), np.int16),   # 4.0 - 5.2 s (1.2 s pause)
            second,                                 # 5.2 - 9.0 s
            np.zeros(int(2.0 * 16000), np.int16),   # trailing silence
        ])
        _write_wav(d / 'q1.wav', pcm)
        (d / 'labels.jsonl').write_text(json.dumps({
            'clip': 'q1.wav', 'follow_up': False, 'bot_speaking': False,
            'for_hollie': True, 'question_end_s': 9.0, 'interrupt_at_s': None,
        }) + '\n')

        report = await replay_eval.evaluate_session(
            d, transcribe=lambda audio: ('what time should we start cooking dinner?', 'en', 0.05, -0.2),
            classify=lambda text, prev: True)
        clip = report['clips'][0]
        self.assertIsNotNone(clip['turn_end_s'])
        self.assertAlmostEqual(clip['turn_end_s'], 9.0, delta=0.5)
        self.assertFalse(clip['cut_off'])
        self.assertEqual(report['summary']['cut_offs'], 0)
        self.assertTrue(report['summary']['targets_met'])

    async def test_background_followup_answered_counts_as_miss(self):
        from tools import replay_eval

        d = Path(tempfile.mkdtemp())
        speech = _say_samples('Did you remember to pack your jacket for school?', rate=155)
        pcm = np.concatenate([speech, np.zeros(int(1.5 * 16000), np.int16)])
        _write_wav(d / 'bg.wav', pcm)
        (d / 'labels.jsonl').write_text(json.dumps({
            'clip': 'bg.wav', 'follow_up': True, 'bot_speaking': False,
            'for_hollie': False, 'question_end_s': None, 'interrupt_at_s': None,
        }) + '\n')

        bad = await replay_eval.evaluate_session(
            d, transcribe=lambda audio: ('Did you remember to pack your jacket?', 'en', 0.1, -0.3),
            classify=lambda text, prev: True)  # classifier wrongly says it's for Hollie
        self.assertEqual(bad['clips'][0]['verdict'], 'answer')
        self.assertTrue(bad['clips'][0]['verdict_miss'])
        self.assertEqual(bad['summary']['background_misses'], 1)
        self.assertEqual(bad['summary']['background_silent'], 0)
        self.assertFalse(bad['summary']['targets_met'])

        good = await replay_eval.evaluate_session(
            d, transcribe=lambda audio: ('Did you remember to pack your jacket?', 'en', 0.1, -0.3),
            classify=lambda text, prev: False)
        self.assertEqual(good['clips'][0]['verdict'], 'silent')
        self.assertFalse(good['clips'][0]['verdict_miss'])
        self.assertEqual(good['summary']['background_silent'], 1)
        self.assertTrue(good['summary']['targets_met'])

    async def test_owner_question_silenced_counts_as_miss(self):
        from tools import replay_eval

        d = Path(tempfile.mkdtemp())
        speech = _say_samples('And what about tomorrow morning?', rate=155)
        _write_wav(d / 'followup.wav', np.concatenate([speech, np.zeros(int(1.5 * 16000), np.int16)]))
        (d / 'labels.jsonl').write_text(json.dumps({
            'clip': 'followup.wav', 'follow_up': True, 'bot_speaking': False,
            'for_hollie': True, 'question_end_s': round(len(speech) / 16000, 2), 'interrupt_at_s': None,
        }) + '\n')

        report = await replay_eval.evaluate_session(
            d, transcribe=lambda audio: ('And what about tomorrow morning?', 'en', 0.1, -0.3),
            classify=lambda text, prev: False)
        self.assertEqual(report['summary']['owner_silenced'], 1)
        self.assertFalse(report['summary']['targets_met'])

    async def test_interrupt_during_bot_speech_stop_vs_chatter(self):
        from tools import replay_eval

        d = Path(tempfile.mkdtemp())
        speech = _say_samples('Okay stop please.', rate=155)
        mic = np.concatenate([np.zeros(int(0.5 * 16000), np.int16), speech, np.zeros(int(1.0 * 16000), np.int16)])
        spk = (np.random.default_rng(7).normal(0, 800, len(mic))).astype(np.int16)
        _write_wav(d / 'stop.wav', mic)
        _write_wav(d / 'stop.speaker.wav', spk)
        (d / 'labels.jsonl').write_text(json.dumps({
            'clip': 'stop.wav', 'speaker_clip': 'stop.speaker.wav',
            'follow_up': False, 'bot_speaking': True,
            'for_hollie': True, 'question_end_s': None, 'interrupt_at_s': 0.8,
        }) + '\n')

        hit = await replay_eval.evaluate_session(
            d, transcribe=lambda audio: ('Okay stop please.', 'en', 0.05, -0.2),
            classify=lambda text, prev: True)
        self.assertTrue(hit['clips'][0]['interrupt_heard'])
        self.assertEqual(hit['summary']['interrupts_heard'], 1)
        self.assertTrue(hit['summary']['targets_met'])

        miss = await replay_eval.evaluate_session(
            d, transcribe=lambda audio: ('I am sorry about that.', 'en', 0.05, -0.2),
            classify=lambda text, prev: True)
        self.assertFalse(miss['clips'][0]['interrupt_heard'])
        self.assertEqual(miss['summary']['interrupts_heard'], 0)
        self.assertFalse(miss['summary']['targets_met'])


class LabelClipsTests(unittest.TestCase):
    def test_prefills_labels_from_session_recorder_with_side_by_side_speaker_wav(self):
        from tools import label_clips

        d = Path(tempfile.mkdtemp()) / 'session-100'
        rng = np.random.default_rng(3)
        mic = np.zeros(16000 * 6, np.int16)
        mic[16000:16000 * 3] = rng.integers(-4000, 4000, 16000 * 2, dtype=np.int16)
        spk = rng.integers(-500, 500, 16000 * 6, dtype=np.int16)
        _write_wav(d / 'mic.wav', mic)
        _write_wav(d / 'speaker.wav', spk)
        events = [
            {'event': 'wake', 'mic_s': 0.9, 'wall_s': 0.9},
            {'event': 'VADUserStartedSpeakingFrame', 'mic_s': 1.0, 'wall_s': 1.0},
            {'event': 'VADUserStoppedSpeakingFrame', 'mic_s': 3.25, 'wall_s': 3.25},
            {'event': 'TranscriptionFrame', 'mic_s': 3.4, 'wall_s': 3.4, 'text': 'What is on today?'},
            {'event': 'UserStoppedSpeakingFrame', 'mic_s': 3.4, 'wall_s': 3.4},
        ]
        (d / 'events.jsonl').write_text('\n'.join(json.dumps(e) for e in events) + '\n')

        written = label_clips.label_session(d)
        self.assertEqual(len(written), 1)
        row = written[0]
        self.assertTrue((d / row['clip']).exists())
        self.assertIsNotNone(row['speaker_clip'])
        self.assertTrue((d / row['speaker_clip']).exists())
        self.assertTrue(row['for_hollie'])
        self.assertFalse(row['follow_up'])
        self.assertIsNotNone(row['question_end_s'])
        self.assertIsNone(row['interrupt_at_s'])
        self.assertFalse(row['confirmed'])
        self.assertEqual(row['transcript'], 'What is on today?')
