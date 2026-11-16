"""One bounded local wake request for an active computer-use controller.

No model client or GUI automation runs here. A live agent consumes the single
post-wake JSON request, operates Gemini using CUA, then explicitly rearms.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import time
from threading import Event
from types import SimpleNamespace

from .audio import AudioClient, AudioError
from .voice import wake_command


def audio_index(listing, microphone):
    audio = False
    matches = []
    for line in listing.splitlines():
        if 'AVFoundation audio devices:' in line:
            audio = True
            continue
        if 'AVFoundation video devices:' in line:
            audio = False
            continue
        if audio:
            match = re.search(r'\[(\d+)\]\s+(.+?)\s*$', line)
            if match and match.group(2) == microphone:
                matches.append(match.group(1))
    if len(matches) != 1:
        raise AudioError('Expected exactly one named webcam microphone.')
    return matches[0]


def listen_once(audio, cancel, seconds=60, clock=time.monotonic):
    if not 0 < seconds <= 300:
        raise ValueError('An attended listen window must be 0..300 seconds.')
    deadline = clock() + seconds
    armed_until = None
    while not cancel.is_set():
        now = clock()
        if now >= deadline:
            break
        if armed_until is not None and now >= armed_until:
            armed_until = None
        window = min(8, deadline - now)
        if armed_until is not None:
            window = min(window, armed_until - now)
        pcm = audio.capture(cancel, seconds=window)
        if cancel.is_set():
            return None
        if not pcm:
            continue
        text = audio.transcribe(pcm)
        if cancel.is_set():
            return None
        if not text.strip():
            continue
        command = wake_command(text)
        if command is not None:
            if command:
                return command
            armed_until = min(deadline, clock() + 8)
        elif armed_until is not None:
            return text.strip()
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=60)
    parser.add_argument('--microphone', default='Logitech Webcam C925e')
    parser.add_argument('--ffmpeg', default='/opt/homebrew/bin/ffmpeg')
    parser.add_argument('--health', action='store_true')
    args = parser.parse_args(argv)
    if not 0 < args.seconds <= 300:
        parser.error('--seconds must be 1..300')
    cancel = Event()
    signal.signal(signal.SIGINT, lambda *_: cancel.set())
    signal.signal(signal.SIGTERM, lambda *_: cancel.set())

    def emit(kind, **fields):
        print(json.dumps(dict(kind=kind, **fields)), flush=True)

    try:
        service = AudioClient.describe(10300)
        if args.health:
            emit('health', whisper_available=True,
                 local_only=True, microphone_capture=False)
            return 0
        result = subprocess.run(
            [args.ffmpeg, '-hide_banner', '-f', 'avfoundation',
             '-list_devices', 'true', '-i', ''],
            capture_output=True, text=True, timeout=15)
        index = audio_index(result.stderr, args.microphone)
        audio = AudioClient(SimpleNamespace(ffmpeg=args.ffmpeg,
                                           audio_device_index=index))
        emit('ready', pid=os.getpid(), seconds=args.seconds,
             microphone=args.microphone, audio_index=index,
             mode='local-asr-phrase-gate', controller_required=True)
        command = listen_once(audio, cancel, args.seconds)
        if cancel.is_set():
            emit('cancelled')
        elif command is None:
            emit('timeout')
        elif command.lower().rstrip('.!?') == 'stop':
            emit('cancelled')
        else:
            emit('request', text=command)
        return 0
    except (AudioError, OSError, subprocess.SubprocessError) as exc:
        emit('error', message=str(exc))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
