"""Single-turn state machine; cancellation invalidates late model responses."""
from threading import Event,Lock
import re


def wake_command(text):
    """Local-ASR pilot gate; Holly is a common transcription of spoken Hollie."""
    match=re.match(r'^\s*hi[\s,]+holl(?:ie|y)\b[\s,.:!?-]*',text,re.I)
    return text[match.end():].strip() if match else None


class VoiceError(RuntimeError):
    pass


class VoiceController:
    def __init__(self,audio,agent,context):
        self.audio=audio;self.agent=agent;self.context=context
        self.state='idle';self.cancelled=Event();self.lock=Lock()

    def cancel(self):
        self.cancelled.set();self.state='cancelled'

    def process(self,pcm,wake_required=False):
        if not self.lock.acquire(blocking=False):raise VoiceError('A voice turn is already active.')
        self.cancelled.clear()
        try:
            if len(pcm)>256000 or len(pcm)%2:raise VoiceError('Voice capture must be <=8 seconds PCM16.')
            if not pcm:return ''
            self.state='transcribing'
            text=self.audio.transcribe(pcm)
            if self.cancelled.is_set() or not text.strip():return ''
            if wake_required:
                text=wake_command(text)
                if text is None or not text:return ''
            if text.strip().lower().rstrip('.!?')=='stop':
                self.cancel();return ''
            self.state='thinking'
            sid=self.agent.create_session('Hollie voice')
            reply=self.agent.reply(sid,text,self.context())
            if self.cancelled.is_set():return ''
            self.state='speaking'
            self.audio.speak(reply.text,self.cancelled)
            return '' if self.cancelled.is_set() else reply.text
        finally:self.state='idle';self.lock.release()
