"""Hollie's always-on voice loop: wake → capture → route → answer → speak.

Runs as a LaunchAgent in the M1's logged-in session. Logs route names and error
codes only; no audio, transcripts or frames are kept.
"""
import argparse
from datetime import datetime, timezone
import json
import logging
import signal
from logging.handlers import RotatingFileHandler
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock, Thread
import time

from .brain import Brain, agy_settings, speakable
from .calendar_speech import local_day, say_day
from .config import private_write
from .hearing import HearingLog
from .devices import CameraError, LevelMeter, MicError, MicStream, grab_frame
from .router import route
from .vad import load_vad
from .service_config import ServiceSettings

PHRASES = {
    'didnt_catch': "Sorry, I didn't catch that.",
    'brain_down': "I can't reach my brain right now.",
    'quota': "I've used up my thinking allowance. It resets later.",
    'reserve': "I'm saving the rest of today's allowance. Ask me again later.",
    'auth': "I need to be signed in again.",
    'camera': "My camera isn't working right now.",
    'calendar_unset': "The family calendar isn't set up yet.",
    'status_ok': "I'm here and listening.",
    'mic_lost': "My microphone is disconnected.",
}
BRAIN_ERRORS = {'quota': 'quota', 'auth': 'auth'}
WAKE_REFRACTORY_S = 2.0
ECHO_TAIL_S = 1.5  # ignore wake words this long after Hollie stops talking (her own voice/echo)
CHIME_START = '/System/Library/Sounds/Tink.aiff'
CHIME_END = '/System/Library/Sounds/Pop.aiff'
log = logging.getLogger('hollie')


def _spawn_thread(fn):
    Thread(target=fn, daemon=True).start()


class Hollie:
    def __init__(self, settings, stt, tts, brain, calendar, camera, usage, clock=time.monotonic, spawn=_spawn_thread):
        self.settings, self.stt, self.tts, self.brain = settings, stt, tts, brain
        self.calendar, self.camera, self.usage, self.clock, self.spawn = calendar, camera, usage, clock, spawn
        self.state, self.last_route, self.last_error = 'idle', '', ''
        self.conversation, self.last_answer_at = None, None
        self.current_cancel = None
        self.spoke_until = float('-inf')
        self.busy = False
        self.lock = Lock()

    # --- one request -------------------------------------------------------
    def answer(self, text, cancel):
        r = route(text)
        self.last_route, self.last_error = r.kind, ''
        if r.kind == 'empty':
            return PHRASES['didnt_catch']
        if r.kind == 'stop':
            return ''
        if r.kind == 'status':
            return PHRASES['status_ok']
        if r.kind == 'calendar':
            if not self.settings.calendar_id or self.calendar is None:
                return PHRASES['calendar_unset']
            day = self.calendar.list_day(self.settings.calendar_id, local_day(r.day_offset, self.settings.timezone),
                                         self.settings.timezone)
            self.last_error = '' if day.ok else day.error
            return say_day(day, 'tomorrow' if r.day_offset else 'today')
        if not self.usage.allows():
            self.last_error = 'reserve'
            return PHRASES['reserve']
        follow_up = (self.last_answer_at is not None
                     and self.clock() - self.last_answer_at <= self.settings.follow_up_s)
        frame = None
        try:
            if r.kind == 'vision':
                frame = self.settings.work_dir/f'frame-{time.time_ns()}.jpg'
                try:
                    self.camera(frame)
                except CameraError as exc:
                    self.last_error = str(exc)
                    return PHRASES['camera']
            reply = self.brain.ask(r.question, frame, self.conversation if follow_up else None, cancel)
        finally:
            if frame is not None:
                frame.unlink(missing_ok=True)
        self.usage.mark_stale()
        if cancel.is_set():
            return ''
        if not reply.ok:
            self.last_error = reply.error
            return '' if reply.error == 'cancelled' else PHRASES[BRAIN_ERRORS.get(reply.error, 'brain_down')]
        self.conversation = reply.conversation_id or self.conversation
        self.last_answer_at = self.clock()
        return speakable(reply.text)

    # --- turn coordination ---------------------------------------------------
    def set_state(self, state):
        self.state = state
        try:
            self.write_status()
        except OSError:
            pass

    def hears_wake(self, now):
        """False while Hollie is talking and for ECHO_TAIL_S after: the mic hears her own voice."""
        return self.state != 'speaking' and now >= self.spoke_until + ECHO_TAIL_S

    def on_detection(self):
        """Wake word heard. Returns True if the following speech should be captured."""
        if not self.hears_wake(self.clock()):
            return False
        if not self.busy:
            self.set_state('listening')
        return True

    def on_utterance(self, text):
        with self.lock:
            if self.busy:
                if route(text).kind == 'stop' and self.current_cancel:
                    self.current_cancel.set()
                return
            self.busy = True
            self.current_cancel = Event()
        cancel = self.current_cancel
        self.spawn(lambda: self._turn(text, cancel))

    def _turn(self, text, cancel):
        try:
            self.set_state('thinking')
            reply = self.answer(text, cancel)
            log.info('turn route=%s error=%s', self.last_route, self.last_error or '-')
            if reply and not cancel.is_set():
                self.set_state('speaking')
                try:
                    self.tts.speak(reply, cancel)
                finally:
                    self.spoke_until = self.clock()
        except Exception as exc:  # keep the loop alive; report the class only
            self.last_error = type(exc).__name__
            log.warning('turn failed error=%s', self.last_error)
        finally:
            with self.lock:
                self.busy = False
            self.set_state('idle')

    def check_stop_request(self):
        path = self.settings.stop_request
        if path.exists():
            path.unlink(missing_ok=True)
            if self.current_cancel:
                self.current_cancel.set()

    def check_listen_request(self):
        """Test hook: `hollie listen` starts a capture as if the wake word had been heard."""
        path = self.settings.listen_request
        if not path.exists():
            return False
        path.unlink(missing_ok=True)
        return True

    def cancel_idle(self):
        """No speech after the wake word: return to idle without saying anything."""
        if not self.busy:
            self.set_state('idle')

    # --- status ------------------------------------------------------------
    def status(self):
        return {'state': self.state, 'updated_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'last_route': self.last_route, 'last_error': self.last_error,
                'usage_min_percent': self.usage.gemini_min()}

    def write_status(self):
        private_write(self.settings.status_file, json.dumps(self.status()))


def _chime(path):
    try:
        subprocess.Popen(['/usr/bin/afplay', path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def dispatch_capture(hollie, pcm, hearing):
    """Transcribe one post-wake capture, optionally keep it (test mode), and hand the text to Hollie."""
    try:
        text = hollie.stt.transcribe(pcm[:256000])
    except Exception as exc:
        log.warning('transcribe failed error=%s', type(exc).__name__)
        hollie.cancel_idle()
        return
    if hearing is not None:
        try:
            hearing.record(pcm[:256000], text, route(text).kind)
        except OSError as exc:
            log.warning('hearing log failed error=%s', type(exc).__name__)
    hollie.on_utterance(text)


def build(settings):
    from .audio import AudioClient
    from .calendar import CalendarService, GoogleCalendarHTTP, TokenSource
    from .usage import UsageGate

    def usage_run():
        return subprocess.run([str(settings.agy), '--settings', json.dumps(agy_settings(settings.work_dir)),
                               '-p', '/usage', '--print-timeout', '60s'], capture_output=True, text=True,
                              timeout=70, cwd=settings.work_dir).stdout

    calendar = None
    if settings.calendar_id:
        calendar = CalendarService(GoogleCalendarHTTP(TokenSource(settings.calendar_token_file)),
                                   settings.calendar_id, settings.calendar_name)
    audio = AudioClient(settings)
    tts = audio
    if settings.tts_engine == 'kokoro':
        from .tts import FallbackTTS, KokoroVoice, play_samples
        try:
            voice = KokoroVoice(settings.home/'models/kokoro-v1.0.int8.onnx', settings.home/'models/voices-v1.0.bin',
                                settings.voice, settings.voice_speed,
                                play=lambda samples, rate, cancel: play_samples(samples, rate, cancel, settings.state_dir))
            t0 = time.monotonic()
            voice.warm()
            tts = FallbackTTS(voice, audio)
            log.info('voice engine=kokoro voice=%s warm_s=%.2f', settings.voice, time.monotonic()-t0)
        except Exception as exc:  # model or package missing: keep talking with Piper
            log.warning('voice engine=piper reason=%s', type(exc).__name__)
    return Hollie(settings, stt=audio, tts=tts, brain=Brain(settings), calendar=calendar,
                  camera=lambda dest: grab_frame(settings, dest),
                  usage=UsageGate(usage_run, settings.reserve_percent, settings.usage_max_age_s))


def run_forever(settings):
    from .listen import UtteranceCollector, WakeClient
    for d in (settings.state_dir, settings.work_dir):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    handler = RotatingFileHandler(settings.state_dir/'hollie.log', maxBytes=1_000_000, backupCount=3)
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # run finally-blocks so ffmpeg is reaped
    hollie = build(settings)
    hollie.set_state('idle')
    wake = WakeClient(settings.wake_names)
    mic = MicStream(settings)
    announced_mic_loss = False
    meter = LevelMeter()
    hearing = HearingLog(settings.hearing_dir, settings.debug_keep) if settings.debug_hearing else None
    vad = load_vad(settings)
    log.info('started wake=%s hearing_log=%s vad=%s', ','.join(settings.wake_names), 'on' if hearing else 'off',
             'silero' if vad else 'loudness')

    def new_collector():
        if vad is None:
            return UtteranceCollector()
        vad.reset()
        return UtteranceCollector(is_speech=vad.is_speech)

    while True:
        collector, last_detection = None, float('-inf')
        try:
            for chunk in mic.chunks():
                if announced_mic_loss:
                    announced_mic_loss = False
                    log.info('microphone back')
                    hollie.set_state('idle')
                hollie.check_stop_request()
                level = meter.feed(chunk)
                if level is not None:
                    log.info('mic peak_rms=%d', level)
                if collector is not None:
                    if collector.feed(chunk):
                        _chime(CHIME_END)
                        log.info('capture seconds=%.1f voiced=%s', collector.total/32000, collector.voiced)
                        if collector.voiced:
                            Thread(target=dispatch_capture, args=(hollie, collector.pcm, hearing), daemon=True).start()
                        else:
                            hollie.cancel_idle()
                        collector = None
                    continue
                name = wake.feed(chunk)
                if hollie.check_listen_request():
                    name = 'listen-request'
                if name and time.monotonic() - last_detection >= WAKE_REFRACTORY_S:
                    last_detection = time.monotonic()
                    log.info('wake name=%s state=%s', name, hollie.state)
                    if hollie.on_detection():
                        _chime(CHIME_START)
                        collector = new_collector()
                    else:
                        log.info('wake ignored')
        except MicError:
            log.warning('microphone unavailable')
            hollie.set_state('error')
            if not announced_mic_loss:
                announced_mic_loss = True
                try:
                    hollie.tts.speak(PHRASES['mic_lost'], Event())
                except Exception:
                    pass
            time.sleep(10)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='hollie')
    parser.add_argument('command', choices=['run', 'stop', 'status', 'listen'])
    parser.add_argument('--config', default=str(Path.home()/'hollie-assistant/config.json'))
    args = parser.parse_args(argv)
    path = Path(args.config)
    settings = ServiceSettings.load(path) if path.exists() else ServiceSettings().validate()
    if args.command == 'stop':
        settings.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        settings.stop_request.touch()
        return 0
    if args.command == 'listen':
        settings.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        settings.listen_request.touch()
        return 0
    if args.command == 'status':
        print(settings.status_file.read_text() if settings.status_file.exists() else '{"state": "unknown"}')
        return 0
    run_forever(settings)
    return 0


if __name__ == '__main__':
    sys.exit(main())
