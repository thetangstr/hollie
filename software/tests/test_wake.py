import unittest

from hollie_assistant.voice import wake_command


class WakeTests(unittest.TestCase):
    def test_exact_spoken_name_and_common_transcription(self):
        self.assertEqual(wake_command('Hi Hollie, what is on today?'),'what is on today?')
        self.assertEqual(wake_command('Hi, Holly! Calendar today.'),'Calendar today.')
        self.assertEqual(wake_command('hi hollie'),'')

    def test_unrelated_speech_does_not_open_cloud_gate(self):
        for text in ['Happy holidays','Say hi Hollie to your friend','Hollie calendar','high quality','Hey Jarvis']:
            self.assertIsNone(wake_command(text))

    def test_wake_gate_is_enforced_before_session_creation(self):
        from hollie_assistant.voice import VoiceController
        class Audio:
            def transcribe(self,pcm):return 'unrelated speech'
        class Agent:
            def create_session(self,*args):raise AssertionError('prewake reached model')
        controller=VoiceController(Audio(),Agent(),lambda:'')
        self.assertEqual(controller.process(b'\0\0',wake_required=True),'')


if __name__=='__main__':unittest.main()
