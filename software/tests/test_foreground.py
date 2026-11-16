from threading import Event
import unittest

from hollie_assistant.foreground import audio_index, listen_once
from hollie_assistant.audio import AudioError


class LocalAudio:
    """Only hardware/ASR are replaced; the foreground gate is real."""
    def __init__(self, utterances, cancel=None):
        self.utterances = iter(utterances)
        self.time = 0
        self.cancel = cancel

    def capture(self, cancel, seconds=8):
        self.time += seconds
        return next(self.utterances).encode()

    def transcribe(self, pcm):
        if self.cancel:
            self.cancel.set()
        return pcm.decode()


class ForegroundTests(unittest.TestCase):
    def test_only_postwake_question_is_returned_and_capture_stops(self):
        audio = LocalAudio(['weather tomorrow', 'Hi Hollie, what is two plus three?'])
        self.assertEqual(listen_once(audio, Event(), clock=lambda: audio.time),
                         'what is two plus three?')
        self.assertEqual(audio.time, 16)

    def test_bare_wake_accepts_one_immediate_followup(self):
        audio = LocalAudio(['Hi Holly', 'what do you see?'])
        self.assertEqual(listen_once(audio, Event(), clock=lambda: audio.time),
                         'what do you see?')

    def test_expired_followup_requires_a_new_wake(self):
        audio = LocalAudio(['Hi Hollie', ' ', 'do not send this', 'Hi Hollie stop'])
        self.assertEqual(listen_once(audio, Event(), clock=lambda: audio.time), 'stop')

    def test_unrelated_speech_and_silence_end_without_request(self):
        audio = LocalAudio(['tell someone hi Hollie', ' ', 'happy holidays'])
        self.assertIsNone(listen_once(audio, Event(), seconds=24, clock=lambda: audio.time))

    def test_cancellation_discards_late_transcript(self):
        cancel = Event()
        audio = LocalAudio(['Hi Hollie calendar'], cancel)
        self.assertIsNone(listen_once(audio, cancel, clock=lambda: audio.time))

    def test_listener_has_a_bounded_deadline(self):
        audio = LocalAudio(['unrelated', 'unrelated'])
        self.assertIsNone(listen_once(audio, Event(), seconds=10, clock=lambda: audio.time))
        self.assertEqual(audio.time, 10)

    def test_audio_device_is_selected_from_audio_section_only(self):
        listing = '''[AVFoundation indev @ 0x1] AVFoundation video devices:
[AVFoundation indev @ 0x1] [2] Logitech Webcam C925e
[AVFoundation indev @ 0x1] AVFoundation audio devices:
[AVFoundation indev @ 0x1] [0] Other microphone
[AVFoundation indev @ 0x1] [1] Logitech Webcam C925e
'''
        self.assertEqual(audio_index(listing, 'Logitech Webcam C925e'), '1')

    def test_missing_or_duplicate_microphone_fails_closed(self):
        for listing in ['', 'AVFoundation audio devices:\n[x] [0] Other',
                        'AVFoundation audio devices:\n[x] [0] Logitech Webcam C925e\n[x] [1] Logitech Webcam C925e']:
            with self.assertRaises(AudioError):
                audio_index(listing, 'Logitech Webcam C925e')


if __name__ == '__main__':
    unittest.main()
