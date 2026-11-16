"""Bounded local audio and the Wyoming JSONL/PCM wire protocol."""
import array
import json
import math
import os
from pathlib import Path
import select
import socket
import subprocess
import tempfile
import time
import wave


class AudioError(RuntimeError):
    pass


def send_event(stream,event_type,data=None,payload=b''):
    header={'type':event_type,'data':data or {}}
    if payload:header['payload_length']=len(payload)
    stream.write(json.dumps(header,separators=(',',':')).encode()+b'\n'+payload)
    if hasattr(stream,'flush'):stream.flush()


def _exact(stream,size):
    parts=[]
    while size:
        part=stream.read(size)
        if not part:raise AudioError('Truncated local audio protocol message.')
        parts.append(part);size-=len(part)
    return b''.join(parts)


def read_event(stream):
    line=stream.readline(65537)
    if not line or len(line)>65536 or not line.endswith(b'\n'):raise AudioError('Invalid local audio protocol header.')
    try:
        header=json.loads(line)
        dl,pl=header.get('data_length',0),header.get('payload_length',0)
        if any(type(n) is not int or n<0 or n>1_048_576 for n in (dl,pl)):
            raise ValueError()
        data=header.get('data',{})
        if dl:data=dict(data,**json.loads(_exact(stream,dl)))
        if not isinstance(data,dict) or not isinstance(header.get('type'),str):raise ValueError()
        return {'type':header['type'],'data':data,'payload':_exact(stream,pl)}
    except (ValueError,TypeError,AttributeError):raise AudioError('Invalid local audio protocol event.') from None


class AudioClient:
    def __init__(self,settings):self.settings=settings

    @staticmethod
    def describe(port):
        try:
            with socket.create_connection(('127.0.0.1',port),timeout=3) as sock:
                with sock.makefile('rwb',buffering=0) as f:
                    send_event(f,'describe');result=read_event(f)
                    if result['type']!='info':raise AudioError('Unexpected service health response.')
                    return result['data']
        except (OSError,TimeoutError):raise AudioError('Local speech service unavailable.') from None

    def transcribe(self,pcm16_mono_16k):
        if len(pcm16_mono_16k)>256000 or len(pcm16_mono_16k)%2:
            raise AudioError('Audio must be <=8 seconds of 16-kHz mono signed PCM16.')
        if not pcm16_mono_16k:return ''
        try:
            with socket.create_connection(('127.0.0.1',10300),timeout=10) as sock:
                with sock.makefile('rwb',buffering=0) as f:
                    send_event(f,'transcribe',{'language':'en'})
                    send_event(f,'audio-start',{'rate':16000,'width':2,'channels':1})
                    for i in range(0,len(pcm16_mono_16k),3200):
                        send_event(f,'audio-chunk',{'rate':16000,'width':2,'channels':1},pcm16_mono_16k[i:i+3200])
                    send_event(f,'audio-stop')
                    for _ in range(100):
                        event=read_event(f)
                        if event['type']=='transcript':return str(event['data'].get('text','')).strip()
                        if event['type']=='error':raise AudioError('Local speech recognition failed.')
            raise AudioError('Local speech recognition returned no transcript.')
        except (OSError,TimeoutError):raise AudioError('Local speech recognition unavailable.') from None

    def synthesize(self,text):
        if not text.strip():return b'',{'rate':22050,'width':2,'channels':1}
        if len(text)>8000:raise AudioError('Reply too long for bounded speech.')
        try:
            with socket.create_connection(('127.0.0.1',10200),timeout=20) as sock:
                with sock.makefile('rwb',buffering=0) as f:
                    send_event(f,'synthesize',{'text':text})
                    chunks=[];total=0;fmt=None
                    for _ in range(10000):
                        event=read_event(f)
                        if event['type']=='audio-start':fmt=event['data']
                        elif event['type']=='audio-chunk':
                            total+=len(event['payload'])
                            if total>16_000_000:raise AudioError('Speech output exceeded local limit.')
                            chunks.append(event['payload'])
                        elif event['type']=='audio-stop':
                            if not fmt:raise AudioError('Speech format missing.')
                            return b''.join(chunks),fmt
                        elif event['type']=='error':raise AudioError('Local speech synthesis failed.')
                    raise AudioError('Speech output did not finish.')
        except (OSError,TimeoutError):raise AudioError('Local speech synthesis unavailable.') from None

    def speak(self,text,cancel):
        pcm,fmt=self.synthesize(text)
        if cancel.is_set() or not pcm:return
        self.settings.state_dir.mkdir(parents=True,exist_ok=True,mode=0o700)
        fd,path=tempfile.mkstemp(suffix='.wav',dir=self.settings.state_dir)
        os.close(fd)
        try:
            with wave.open(path,'wb') as f:
                f.setnchannels(int(fmt['channels']));f.setsampwidth(int(fmt['width']));f.setframerate(int(fmt['rate']));f.writeframes(pcm)
            p=subprocess.Popen(['/usr/bin/afplay',path],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:
                while p.poll() is None:
                    if cancel.wait(.05):p.terminate();break
                p.wait(timeout=3)
            finally:
                if p.poll() is None:p.kill();p.wait()
        finally:Path(path).unlink(missing_ok=True)

    def capture(self,cancel,seconds=8,silence_seconds=1,threshold=300):
        if not self.settings.audio_device_index.isdigit():
            raise AudioError('Select and verify the webcam microphone audio device index first.')
        cmd=[self.settings.ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-f','avfoundation',
            '-i',':'+self.settings.audio_device_index,'-t',str(min(8,seconds)),'-vn','-ar','16000','-ac','1','-f','s16le','pipe:1']
        try:p=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0)
        except OSError:raise AudioError('Local ffmpeg audio capture unavailable.') from None
        chunks=[];voiced=False;quiet=0;started=time.monotonic();count=0
        try:
            while time.monotonic()-started<min(8,seconds) and not cancel.is_set():
                ready,_,_=select.select([p.stdout],[],[],.1)
                if not ready:continue
                chunk=os.read(p.stdout.fileno(),3200)
                if not chunk:break
                if len(chunk)%2:raise AudioError('Invalid PCM capture boundary.')
                samples=array.array('h',chunk)
                rms=math.sqrt(sum(int(x)*int(x) for x in samples)/max(1,len(samples)))
                count+=len(chunk)
                if count>256000:break
                chunks.append(chunk)
                if rms>threshold:voiced=True;quiet=0
                elif voiced:quiet+=len(chunk)/32000
                if voiced and quiet>=silence_seconds:break
            if cancel.is_set():return b''
            if not chunks:raise AudioError('No microphone audio; check device and macOS permission.')
            return b''.join(chunks) if voiced else b''
        finally:
            if p.poll() is None:p.terminate()
            try:p.wait(timeout=2)
            except subprocess.TimeoutExpired:p.kill();p.wait()
            if p.stdout:p.stdout.close()
