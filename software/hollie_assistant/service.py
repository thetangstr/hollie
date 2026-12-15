"""Hollie's always-on voice loop: wake → capture → route → answer → speak.

Runs as a LaunchAgent in the M1's logged-in session. Logs route names and error
codes only; no audio, transcripts or frames are kept.
"""
import argparse
from collections import deque
from datetime import datetime, timezone
import json
import logging
import re
import signal
from logging.handlers import RotatingFileHandler
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock, Thread
from zoneinfo import ZoneInfo
import time

from .brain import Brain, agy_settings, speakable
from .calendar import CalendarDay
from .calendar_speech import calendar_lines, local_day, say_day, spoken_time
from .config import private_write
from .fast_brain import TOOLS as FAST_TOOLS
from .hearing import HearingLog
from .house import HouseError, blocked
from .devices import CameraError, LevelMeter, MicError, MicStream, grab_frame
from .router import Route, contains_stop, route
from .timer import Timer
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
    'home_unset': "House control isn't set up yet.",
    'home_down': "I can't reach the house controls right now.",
    'home_loading': "I'm still loading the house devices; try again in a moment.",
    'home_unclear': "I haven't sent a home-control command. Please try that again.",
    'home_blocked': "I'm not allowed to control the garage, alarms, locks, cameras or the oven.",
    'status_ok': "I'm here and listening.",
    'mic_lost': "My microphone is disconnected.",
    'bridge_en': "Let me check that with {name}.",
    'bridge_zh': "我问一下{name}。",
}
BRAIN_ERRORS = {'quota': 'quota', 'auth': 'auth'}
WAKE_REFRACTORY_S = 2.0
CALENDAR_DAYS = 14
STT_NOISE = {'thank you', 'thanks for watching', 'thank you for watching', 'thank you so much for watching',
             'please subscribe'}  # Whisper's usual inventions from non-speech; ignored in follow-up windows
CLAIM = re.compile(r"\b(?:(?:turned|turning|switched|switching|dimmed|dimming)\s+(?:(?:on|off|up|down)\s+)?(?:the|it|your|all|both)"
                   r"|(?:set|setting)\s+(?:(?:on|off|down)\s+)?(?:the|it|your|all|both)(?!\s+(?:kitchen\s+)?timers?\b|\s+up\b)"
                   # a recipe's "set the timer", "whoever set it up"; a timer she says she set is still a claim:
                   r"|\bI(?:['’]ve|['’]m| have| am)?\s+(?:just\s+|already\s+)?(?:set|setting|started|starting)\s+(?:up\s+)?"
                   r"(?:a|an|the|your)\s+(?:[\w-]+\s+){0,2}?timer"
                   r"|(?:started|starting|stopped|stopping|paused|pausing|resumed)\s+"
                   r"(?!the\s+(?:recording|episode|trial|demo|evaluation|training|arms?|cart)\b)(?:the|it|your|all|both))\b"
                   r"|\b(?:is|are) (?:now )?cleaning\b|\bsent the\b"
                   r"|\b(?:I(?:['’]ll| will|['’]m going to| am going to)|let me)\s+"
                   r"(?:send|start|run|dock|return|clean|vacuum)\b[^.!?。！？\n]{0,160}"
                   r"\b(?:vacuum|roborock|s7|robot|clean(?:ing)?)\b"
                   r"|\b(?:I(?:['’]ll| will|['’]m going to| am going to)|let me)\s+(?:clean|vacuum)\b"
                   r"|\bI(?:['’]ll| will|['’]m going to| am going to)\s+(?:send|start|run|dock|return)\s+"
                   r"(?:it|them)\b"
                   r"|\b(?:sending|dispatching)\s+[^.!?。！？\n]{0,80}\b(?:vacuum|roborock|s7|robot)\b"
                   r"|\b(?:vacuum|roborock|s7)[^.!?。！？\n]{0,60}\bis on (?:its|the) way\b"
                   r"|\bI(?:['’]ve| have)\s+(?:sent|started|dispatched)\s+(?:it|them)\b",
                   re.I)  # a house action said, not done
LEAD_IN = re.compile(r"^(?:(?:hey|hi|ok|okay|alright|all right|so|um|uh|please|hollie|holly)\b[\s,.!]*)+", re.I)
ECHO_TAIL_S = 1.5  # ignore wake words this long after Hollie stops talking (her own voice/echo)
CHIME_START = '/System/Library/Sounds/Tink.aiff'
CHIME_END = '/System/Library/Sounds/Pop.aiff'
log = logging.getLogger('hollie')


def _on_day(event, day, tz):
    """Does this event (all-day or timed) touch the given local day?"""
    if event.get('all_day'):
        return event['start'][:10] <= day.isoformat() < event['end'][:10]
    start = datetime.fromisoformat(event['start'].replace('Z', '+00:00')).astimezone(ZoneInfo(tz)).date()
    end = datetime.fromisoformat(event['end'].replace('Z', '+00:00')).astimezone(ZoneInfo(tz)).date()
    return start <= day <= end


def _spawn_thread(fn):
    Thread(target=fn, daemon=True).start()


class Hollie:
    def __init__(self, settings, stt, tts, brain, calendar, camera, usage, clock=time.monotonic, spawn=_spawn_thread,
                 fast=None, turn_log=None, ha=None, house=None):
        self.settings, self.stt, self.tts, self.brain = settings, stt, tts, brain
        self.ha = ha  # Home Assistant's built-in assistant: the fallback for house commands
        self.house = house  # Hollie's own house control (allowed devices only), or None
        self.calendar, self.camera, self.usage, self.clock, self.spawn = calendar, camera, usage, clock, spawn
        self.state, self.last_route, self.last_error = 'idle', '', ''
        self.conversation, self.last_answer_at = None, None
        self.current_cancel = None
        self.spoke_until = float('-inf')
        self.follow_up_until = float('-inf')  # end of the no-wake-word window after an answer
        self.history = deque(maxlen=3)  # (question, spoken answer, when) of this conversation, for both brains
        self.fast, self.turn_log = fast, turn_log
        self.last_brain, self.bridge_at = '', None
        self.timer = Timer(path=settings.state_dir/'timer.json')
        self.busy = False
        self.lock = Lock()

    # --- one request -------------------------------------------------------
    def _shadow(self, text, kind):
        """Record the fast brain's opinion on a keyword-routed turn, for labelling. Never acted on."""
        if self.fast is None or self.turn_log is None:
            return
        def run():
            try:
                self.turn_log.turn(text=text, route=kind, shadow=self.fast.opinion(text))
            except Exception as exc:
                log.warning('shadow failed error=%s', type(exc).__name__)
        self.spawn(run)

    def _bridge(self, text, cancel):
        """Speak a short line while agy works, so the house hears something within a few seconds."""
        key = 'bridge_zh' if re.search(r'[\u4e00-\u9fff]', text) else 'bridge_en'
        line = PHRASES[key].format(name=self.settings.big_brain_name)
        def run():
            try:
                self.tts.speak(line, cancel)
            finally:
                self.spoke_until = self.clock()
        self.bridge_at = self.clock()
        t = Thread(target=run, daemon=True)
        t.start()
        return t

    def answer(self, text, cancel, follow_up=False):
        r = route(text)
        self.last_route, self.last_error, self.last_brain, self.bridge_at = r.kind, '', 'local', None
        if r.kind == 'empty':
            return PHRASES['didnt_catch']
        if r.kind == 'stop':
            return ''
        if r.kind == 'status':
            return PHRASES['status_ok']
        if r.kind == 'timer':
            return self.timer.handle(text)
        if r.kind in ('calendar', 'vision'):
            self._shadow(text, r.kind)
        if r.kind == 'calendar':
            if not self.settings.calendar_id or self.calendar is None:
                return PHRASES['calendar_unset']
            return self._calendar(text, r, cancel)
        bridge = None
        if r.kind == 'general' and self.fast is not None:
            tools = None
            if self.house is not None and self.house.ready:  # the fast brain sees the live device list
                tools = [t for t in FAST_TOOLS if t['function']['name'] != 'control_home'] + [self.house.tool()]
            decision = self.fast.decide(r.question, history=self.recent(), tools=tools)
            if cancel.is_set():
                return ''
            if decision.kind == 'answer':
                self.last_brain = 'fast'
                if CLAIM.search(decision.text):  # it says it switched something, but only control_home can
                    self.last_route = 'home'
                    return PHRASES['home_unclear']
                return speakable(decision.text)
            if decision.tool == 'control_home':
                return self._home(text, decision.args, woken=not follow_up)
            if decision.tool == 'get_calendar' and self.settings.calendar_id and self.calendar is not None:
                self.last_route = 'calendar'  # the fast brain recognised a calendar question the keywords missed
                return self._calendar(text, Route('calendar', 1 if 'tomorrow' in text.lower() else 0, text), cancel)
            if decision.tool == 'look' and not follow_up:  # no photos from speech that never said the wake word
                self.last_route = 'vision'  # the fast brain wants to see: same path as "what do you see"
                r = Route('vision', question=r.question)
            if decision.kind in ('handoff', 'slow'):
                bridge = self._bridge(text, cancel)
        try:
            return self._ask_agy(r, cancel)
        finally:
            if bridge is not None:
                bridge.join()

    def _home(self, text, args=None, woken=True):
        """Do a house command: Hollie's own checked action when the fast brain named one, otherwise Home Assistant's
        built-in assistant. Never anything that touches the garage, alarms, locks, doors, cameras or the oven."""
        self.last_route = 'home'
        if blocked(text):
            return PHRASES['home_blocked']
        if self.house is not None:  # never the built-in assistant then: it can reach whatever HA exposes
            if not self.house.ready:
                return PHRASES['home_loading']
            if not (args and args.get('action')):
                return PHRASES['home_unclear']
            self.last_brain, self.last_house_args = 'house', args
            try:
                return self.house.act(args, woken=woken)
            except HouseError:
                self.last_error = 'home_unavailable'
                return PHRASES['home_down']
        if self.ha is None:
            return PHRASES['home_unset']
        self.last_brain = 'home_assistant'
        done, said = self.ha.converse(LEAD_IN.sub('', text.strip()) or text)
        if not said:
            self.last_error = 'home_unavailable'
            return PHRASES['home_down']
        return speakable(said)

    def _calendar(self, text, r, cancel):
        """Read 14 days of the Family calendar (read-only), then let the big brain answer the question from them.
        If the brain can't (reserve, outage), fall back to reading out today or tomorrow locally.
        The bridge starts first: a stale usage reading runs `agy -p /usage`, which takes seconds."""
        bridge = self._bridge(text, cancel)
        try:
            return self._calendar_answer(text, r, cancel)
        finally:
            bridge.join()

    def _calendar_answer(self, text, r, cancel):
        tz = self.settings.timezone
        today = local_day(0, tz)
        events = self.calendar.list_range(self.settings.calendar_id, today, CALENDAR_DAYS, tz)
        if not events.ok:
            self.last_error = events.error
            return say_day(events, 'today')
        target = local_day(r.day_offset, tz)
        local = say_day(CalendarDay(True, events.calendar_id, events.calendar_name, target.isoformat(), tz,
                                    events.fetched_at, [e for e in events.events if _on_day(e, target, tz)], ''),
                        'tomorrow' if r.day_offset else 'today')
        if not self.usage.allows():
            return local
        lines = calendar_lines(events.events, tz)
        now = spoken_time(datetime.now(timezone.utc).isoformat(), tz)
        question = (f"The household's calendars for the next {CALENDAR_DAYS} days (today is {today:%A %Y-%m-%d} and it is now "
                    f"{now}; times are local):\n" + ('\n'.join(lines) or 'No events.') +
                    "\nAnswer only from these events; if the answer isn't there, say it isn't on the calendar. "
                    "Do not search the web for this. "
                    f"Question: {text}")
        reply = self._ask_agy(Route('general', question=question), cancel)
        if cancel.is_set():
            return ''
        if self.last_error:
            return local
        return reply

    def _ask_agy(self, r, cancel):
        self.last_brain = 'agy'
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
            reply = self.brain.ask(self._with_history(r.question), frame, self.conversation if follow_up else None,
                                   cancel)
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

    def recent(self):
        """The last exchanges, while a follow-up is still likely (follow_up_s since the last answer)."""
        if not self.history or self.clock() - self.history[-1][2] > self.settings.follow_up_s:
            return []
        return [(q, a, *call) if call else (q, a) for q, a, _, call in self.history]

    def _with_history(self, question):
        """Gemini's own conversation only covers its answers; the fast brain and local replies are added here."""
        earlier = self.recent()
        if not earlier:
            return question
        lines = ''.join(f'Person: {q}\nHollie: {a}\n' for q, a, *_ in earlier)
        return f'Earlier in this conversation:\n{lines}Now the person asks: {question}'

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

    def follow_up_open(self, now):
        """After an answer, listen once more without the wake word, until follow_up_listen_s after she stopped
        talking. Returns the seconds left to wait for speech (and starts listening), or 0."""
        if self.busy or self.state != 'idle' or now < self.spoke_until + ECHO_TAIL_S:
            return 0
        remaining = self.follow_up_until - now
        self.follow_up_until = float('-inf')  # one capture per window; the next answer opens a new one
        if remaining <= 0:
            return 0
        self.set_state('listening')
        return remaining

    def on_utterance(self, text, heard_at=None, transcribed_at=None, busy_at_wake=False, follow_up=False):
        with self.lock:
            if self.busy or busy_at_wake:  # heard while she was working: only a stop counts
                if contains_stop(text) and self.current_cancel:
                    self.current_cancel.set()
                return
            self.busy = True
            self.current_cancel = Event()
        cancel = self.current_cancel
        self.spawn(lambda: self._turn(text, cancel, heard_at, transcribed_at, follow_up))

    def _turn(self, text, cancel, heard_at=None, transcribed_at=None, follow_up=False):
        try:
            self.set_state('thinking')
            started = heard_at if heard_at is not None else self.clock()
            asked = transcribed_at if transcribed_at is not None else started
            reply = self.answer(text, cancel, follow_up)
            ready = self.clock()
            answer_s = round(ready-started, 2)
            bridge_s = None if self.bridge_at is None else round(self.bridge_at-started, 2)
            log.info('turn route=%s brain=%s error=%s answer_s=%.2f', self.last_route, self.last_brain or '-',
                     self.last_error or '-', answer_s)
            voice_s = None
            if reply and not cancel.is_set():
                self.set_state('speaking')
                try:
                    self.tts.speak(reply, cancel)
                finally:
                    self.spoke_until = self.clock()
                if not cancel.is_set():
                    self.follow_up_until = self.spoke_until + self.settings.follow_up_listen_s
                    if self.history and self.clock() - self.history[-1][2] > self.settings.follow_up_s:
                        self.history.clear()  # a new conversation: never resurrect old exchanges
                    if text.strip() and not self.last_error and self.last_route not in ('empty', 'stop'):
                        call = ('control_home', self.last_house_args) if self.last_brain == 'house' else ()
                        self.history.append((text, reply, self.clock(), call))
                voice_s = getattr(self.tts, 'last_first_audio_s', None)
            first_sound_s = bridge_s if bridge_s is not None else (
                None if voice_s is None else round(answer_s+voice_s, 2))
            timing = {'stt_s': round(asked-started, 2), 'brain_s': round(ready-asked, 2), 'voice_s': voice_s,
                      'first_sound_s': first_sound_s}
            log.info('timing %s', ' '.join(f'{k}={v}' for k, v in timing.items()))
            if self.turn_log is not None:
                try:
                    self.turn_log.turn(text=text, route=self.last_route, brain=self.last_brain, answer=reply,
                                       error=self.last_error, answer_s=answer_s, bridge_s=bridge_s, **timing)
                except OSError as exc:
                    log.warning('turn log failed error=%s', type(exc).__name__)
        except Exception as exc:  # keep the loop alive; report the class only
            self.last_error = type(exc).__name__
            log.warning('turn failed error=%s', self.last_error)
        finally:
            with self.lock:
                self.busy = False
            self.set_state('idle')

    def check_timers(self):
        """Called on its own clock. A due timer is announced as a normal turn: it waits for Hollie to be idle,
        blocks other turns while it speaks, and "stop" can cut it short."""
        with self.lock:
            if self.busy or self.state != 'idle':
                return
            message = self.timer.due_message()
            if not message:
                return
            self.busy, self.current_cancel = True, Event()
        cancel = self.current_cancel
        log.info('timer done')

        def run():
            try:
                self.set_state('speaking')
                _chime(CHIME_START)
                self.tts.speak(message, cancel)
            except Exception as exc:
                log.warning('timer announcement failed error=%s', type(exc).__name__)
            finally:
                self.spoke_until = self.clock()
                with self.lock:
                    self.busy = False
                self.set_state('idle')
        self.spawn(run)

    def check_stop_request(self):
        path = self.settings.stop_request
        if path.exists():
            path.unlink(missing_ok=True)
            if self.current_cancel:
                self.current_cancel.set()

    def record_only(self):
        """Wake-word sample sessions: while state/record-only exists, captures are kept but never answered."""
        return (self.settings.state_dir/'record-only').exists()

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


def dispatch_capture(hollie, pcm, hearing, heard_at=None, early_only=False, busy_at_wake=False, follow_up=False):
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
    if getattr(hollie, 'record_only', lambda: False)():  # collecting wake-word samples: keep, never answer
        hollie.cancel_idle()
        return
    if (early_only or follow_up) and route(text).kind == 'empty':
        hollie.cancel_idle()  # only the chime, or only noise in a follow-up window: stay quiet
        return
    if follow_up and re.sub(r'[^a-z ]', '', text.lower()).strip() in STT_NOISE:
        hollie.cancel_idle()  # speech-to-text invents these from background sound
        return
    hollie.on_utterance(text, heard_at, time.monotonic(), busy_at_wake=busy_at_wake, follow_up=follow_up)


def build(settings):
    from .audio import AudioClient
    from .calendar import CalendarService, GoogleCalendarHTTP, ServiceAccountTokenSource, TokenSource
    from .usage import UsageGate

    def usage_run():
        return subprocess.run([str(settings.agy), '--settings', json.dumps(agy_settings(settings.work_dir)),
                               '-p', '/usage', '--print-timeout', '60s'], capture_output=True, text=True,
                              timeout=70, cwd=settings.work_dir).stdout

    calendar = None
    if settings.calendar_id:
        tokens = (ServiceAccountTokenSource(settings.calendar_service_account_file)
                  if settings.calendar_service_account_file.exists() else TokenSource(settings.calendar_token_file))
        calendar = CalendarService(GoogleCalendarHTTP(tokens),
                                   settings.calendar_id, settings.calendar_name)
    audio = AudioClient(settings)
    tts = audio
    if settings.tts_engine == 'kokoro':
        from .tts import FallbackTTS, KokoroVoice, play_samples
        try:
            try:  # one always-open output: no clipped first words, no start-up per sentence
                from .audio_out import ContinuousPlayer, default_output_id
                play, lead_s = ContinuousPlayer(24000, device_id=default_output_id).play, 0.0
                log.info('audio output=continuous')
            except Exception as exc:
                log.warning('audio output=afplay reason=%s', type(exc).__name__)
                play, lead_s = (lambda samples, rate, cancel: play_samples(samples, rate, cancel, settings.state_dir)), 0.25
            voice = KokoroVoice(settings.home/'models/kokoro-v1.0.int8.onnx', settings.home/'models/voices-v1.0.bin',
                                settings.voice, settings.voice_speed, play=play, lead_s=lead_s)
            t0 = time.monotonic()
            voice.warm()
            voice.prepare([PHRASES['bridge_en'].format(name=settings.big_brain_name)])  # Chinese voice comes with the bilingual work
            tts = FallbackTTS(voice, audio)
            log.info('voice engine=kokoro voice=%s warm_s=%.2f', settings.voice, time.monotonic()-t0)
        except Exception as exc:  # model or package missing: keep talking with Piper
            log.warning('voice engine=piper reason=%s', type(exc).__name__)
    fast = None
    if settings.fast_brain_url:
        from .fast_brain import FastBrain
        fast = FastBrain(settings.fast_brain_url, settings.fast_brain_connect_s, settings.fast_brain_total_s,
                         token=settings.fast_brain_token)

        def warm():  # the Studio server re-reads a new prompt slowly the first time (measured 2.5–5 s)
            t0 = time.monotonic()
            d = FastBrain(settings.fast_brain_url, settings.fast_brain_connect_s, 15.0,
                          token=settings.fast_brain_token).decide('Hello')
            log.info('fast brain warm kind=%s s=%.2f', d.kind, time.monotonic()-t0)
        _spawn_thread(warm)
    ha = house = None
    if settings.ha_url and settings.ha_token_file.exists():
        from .ha import HomeAssistant
        from .house import House
        token = settings.ha_token_file.read_text().strip()
        ha, house = HomeAssistant(settings.ha_url, token), House(settings.ha_url, token)

        def keep_fresh():  # the device list: now, then every refresh_s; a failure keeps the last one
            while True:
                ok = house.refresh()
                log.info('house devices=%d rooms=%d ok=%s', len(house.devices), len(house.rooms), ok)
                time.sleep(house.refresh_s if ok else 30)
        _spawn_thread(keep_fresh)
    return Hollie(settings, stt=audio, tts=tts, fast=fast, brain=Brain(settings), calendar=calendar,
                  camera=lambda dest: grab_frame(settings, dest), ha=ha, house=house,
                  usage=UsageGate(usage_run, settings.reserve_percent, settings.usage_max_age_s))


def run_forever(settings):
    from .listen import CHIME_IGNORE_S, VAD_SILENCE_S, UtteranceCollector, WakeClient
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
    hollie.turn_log = hearing

    def tick():  # timers run on their own clock, not on microphone audio
        while True:
            try:
                hollie.check_timers()
            except Exception as exc:
                log.warning('timer check failed error=%s', type(exc).__name__)
            time.sleep(0.5)
    Thread(target=tick, daemon=True).start()
    vad = load_vad(settings)
    log.info('started wake=%s hearing_log=%s vad=%s', ','.join(settings.wake_names), 'on' if hearing else 'off',
             'silero' if vad else 'loudness')

    def new_collector(wait_s=None):
        # after the wake chime: ignore the chime, wait 4 s for speech. Follow-up: no chime, wait out the window
        extra = {} if wait_s is None else {'no_speech_s': wait_s, 'max_s': wait_s + 8.0}
        ignore_s = CHIME_IGNORE_S if wait_s is None else 0.0
        if vad is None:
            return UtteranceCollector(ignore_s=ignore_s, **extra)
        vad.reset()
        return UtteranceCollector(is_speech=vad.is_speech, silence_s=VAD_SILENCE_S, ignore_s=ignore_s, **extra)

    while True:
        collector, last_detection, busy_at_wake, follow_up = None, float('-inf'), False, False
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
                        if collector.voiced or not follow_up:  # a follow-up window that heard nothing ends quietly
                            _chime(CHIME_END)
                        log.info('capture seconds=%.1f voiced=%s follow_up=%s', collector.total/32000,
                                 collector.voiced, follow_up)
                        if collector.voiced or hollie.record_only():  # sample sessions keep every capture
                            Thread(target=dispatch_capture, args=(hollie, collector.pcm, hearing, time.monotonic(),
                                                                  collector.early_only, busy_at_wake, follow_up),
                                   daemon=True).start()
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
                        busy_at_wake, follow_up = hollie.busy, False  # a capture that starts mid-turn may only stop it
                        _chime(CHIME_START)
                        collector = new_collector()
                    else:
                        log.info('wake ignored')
                elif not name:
                    wait_s = hollie.follow_up_open(time.monotonic())
                    if wait_s:
                        log.info('follow-up listening s=%.1f', wait_s)
                        busy_at_wake, follow_up = False, True
                        collector = new_collector(wait_s)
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
