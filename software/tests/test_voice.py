from io import BytesIO
import json
from threading import Event,Thread
import time
import unittest

from hollie_assistant.audio import send_event,read_event,AudioError
from hollie_assistant.voice import VoiceController,VoiceError


class VoiceTests(unittest.TestCase):
    def test_protocol_pcm_and_extra_data_round_trip(self):
        f=BytesIO();send_event(f,'audio-chunk',{'rate':16000,'width':2,'channels':1},b'\x01\x00'*500)
        f.seek(0);event=read_event(f)
        self.assertEqual(event['data']['rate'],16000)
        self.assertEqual(len(event['payload']),1000)
        wire=b'{"type":"transcript","data_length":14}\n'+b'{"text":"yes"}'
        self.assertEqual(read_event(BytesIO(wire))['data']['text'],'yes')

    def test_protocol_rejects_truncation_and_oversize(self):
        for wire in [b'{"type":"audio","payload_length":8}\n12',
                     b'{"type":"audio","payload_length":99999999}\n',
                     b'{"type":"audio","payload_length":-1}\n']:
            with self.assertRaises(AudioError):read_event(BytesIO(wire))

    def test_short_speech_is_not_discarded_and_states_reset(self):
        actions=[]
        class Audio:
            def transcribe(self,pcm):actions.append('transcribe');return 'hello'
            def speak(self,text,cancel):actions.append(text)
        class Agent:
            def create_session(self,*a):return 's1'
            def reply(self,*a):return type('Reply',(),{'text':'Hi there'})()
        c=VoiceController(Audio(),Agent(),lambda:'')
        self.assertEqual(c.process(b'\0\0'*1600),'Hi there')
        self.assertEqual(actions,['transcribe','Hi there'])
        self.assertEqual(c.state,'idle')

    def test_empty_transcript_never_reaches_agent(self):
        class Audio:
            def transcribe(self,pcm):return ' '
        class Agent:
            def create_session(self,*a):raise AssertionError('no empty cloud turn')
        c=VoiceController(Audio(),Agent(),lambda:'')
        self.assertEqual(c.process(b'\0\0'), '')
        self.assertEqual(c.state,'idle')

    def test_cancel_drops_late_reply_and_blocks_overlapping_turn(self):
        entered=Event();release=Event();spoken=[]
        class Audio:
            def transcribe(self,pcm):return 'today?'
            def speak(self,text,cancel):spoken.append(text)
        class Agent:
            def create_session(self,*a):return 's1'
            def reply(self,*a):entered.set();release.wait(2);return type('Reply',(),{'text':'late'})()
        c=VoiceController(Audio(),Agent(),lambda:'')
        t=Thread(target=lambda:c.process(b'\0\0'));t.start();self.assertTrue(entered.wait(1))
        with self.assertRaises(VoiceError):c.process(b'\0\0')
        c.cancel();release.set();t.join(2)
        self.assertEqual(spoken,[])
        self.assertEqual(c.state,'idle')

    def test_capture_limit_and_failures_reset_state(self):
        class Audio:
            def transcribe(self,pcm):raise AudioError('device unavailable')
        c=VoiceController(Audio(),None,lambda:'')
        with self.assertRaises(VoiceError):c.process(b'x'*(16000*2*8+1))
        with self.assertRaises(AudioError):c.process(b'\0\0')
        self.assertEqual(c.state,'idle')


if __name__=='__main__':unittest.main()
