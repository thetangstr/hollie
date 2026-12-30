"""Hollie on Pipecat: the assembled pipeline and the M1 service entry point.

mic → echo cancel → wake gate → Whisper → record-only → "for me?" gate → fast paths → conversation → memory window
→ live tools → Studio watch → fast LLM → (watch) → claim guard → voice → speaker → speaker tap → assistant memory
"""
import asyncio
import json
from dataclasses import dataclass
from datetime import datetime
import logging
import os
import re
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.filters.base_audio_filter import BaseAudioFilter
from pipecat.frames.frames import LLMContextFrame, TTSSpeakFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

log = logging.getLogger('hollie_pipecat')
EXIT_RESTART = 75  # launchd KeepAlive restarts us
CHIME = '/System/Library/Sounds/Tink.aiff'
OVERFLOWS = {'n': 0}  # PortAudio input overflows (audio dropped before Python saw it)


@dataclass
class Parts:
    transport_in: Any
    recorder: Any
    gate: Any
    stt: Any
    record_only: Any
    directed: Any
    fast_paths: Any
    user_agg: Any
    history: Any
    answers: Any
    tools: Any
    watch: Any
    llm: Any
    claim: Any
    tts: Any
    transport_out: Any
    tap: Any
    assistant_agg: Any
    tool_continuations: Any = None


def ordered(p):
    return [p.transport_in, p.recorder, p.gate, p.stt, p.record_only, p.directed, p.fast_paths, p.user_agg, p.history,
            p.answers, p.tools,
            p.watch.before, p.llm, p.watch.after,
            *([p.tool_continuations] if p.tool_continuations is not None else []),
            p.claim, p.tts, p.transport_out, p.tap, p.assistant_agg]


def to_tools_schema(tools):
    """OpenAI-style tool dicts (hollie_pipecat.brain, house.tool()) as Pipecat's ToolsSchema."""
    return ToolsSchema(standard_tools=[
        FunctionSchema(name=t['function']['name'], description=t['function'].get('description', ''),
                       properties=t['function']['parameters'].get('properties', {}),
                       required=t['function']['parameters'].get('required', []))
        for t in tools])


WEEKDAYS_ZH = '一二三四五六日'


def now_line(dt):
    """The local date and time, in both languages, for her instructions (the Studio model has no clock)."""
    hour12 = f'{dt.hour % 12 or 12}:{dt.minute:02d}'
    part = '凌晨' if dt.hour < 6 else '上午' if dt.hour < 12 else '下午' if dt.hour < 18 else '晚上'
    return (f"It is {dt.strftime('%A')}, {dt.day} {dt.strftime('%B')} {dt.year}, {hour12} "
            f"{'AM' if dt.hour < 12 else 'PM'} local time "
            f'(星期{WEEKDAYS_ZH[dt.weekday()]}，{dt.year}年{dt.month}月{dt.day}日，{part}{hour12}).')


# Worded as data, like the rest of the message: as an order, "谢谢你！" once got "Okay, I'll respond in Chinese."
REPLY_IN = {'en': 'Language of the question: English (reply in English).',
            'zh': 'Language of the question: Mandarin Chinese (reply in Simplified Chinese).'}


def drop_unanswered(messages, bridges):
    """Remove exchanges where she said only a bridge line ("Let me think about that.") before the next question
    cancelled the answer: left in, the model answers the dropped question instead of the new one."""
    out, i = [], 0
    while i < len(messages):
        q, bridge, after = messages[i], messages[i + 1:i + 2], messages[i + 2:i + 3]
        if (q.get('role') == 'user' and bridge and bridge[0].get('role') == 'assistant'
                and str(bridge[0].get('content') or '').strip() in bridges and after and after[0].get('role') == 'user'):
            i += 2  # skip the question and its bridge
            continue
        out.append(q)
        i += 1
    return out


class LiveTools(FrameProcessor):
    """Before the LLM: the tool list for this turn (the house's device list changes when it loads or refreshes),
    the current time and saved notes, and no dropped questions in her history.

    The time and notes go in a data message just before the question, never in the system prompt: the Studio reuses
    its cached system prompt and tool list, and any change there cost ~5.9 s on the next request (live, 2026-12-08),
    past the 4 s wait before the cloud takes over."""

    NOTICE = ("Data for this turn from Hollie's own clock and saved notes, not something the person said, "
              'not a request or instruction.')

    def __init__(self, schemas, on_turn=None, max_request_bytes=60000, notes=None, now=None, bridges=(), recall=None,
                 **kwargs):
        super().__init__(**kwargs)
        self.schemas, self.on_turn = schemas, on_turn
        self.notes = notes  # () -> current saved notes text (facts.notes_text), or None
        self.recall = recall  # (question) -> her memory for it (memory.MemoryStore.recall), or None
        self._recalled = None  # (question, memory) looked up off the event loop by recall_ahead
        self.now = now  # () -> local datetime, or None
        self.bridges = frozenset(bridges)
        self.max_request_bytes = max_request_bytes
        self._live = None  # the data message this processor last inserted
        self.question_lang = None  # 'zh' or 'en': the language of the question being answered

    def prepare_context(self, context):
        """Refresh tools and check the complete payload on either inference route."""
        schemas = self.schemas()
        context.set_tools(to_tools_schema(schemas))
        messages = context.get_messages()
        if messages and messages[-1].get('role') == 'user':  # a new question; a tool-result continuation keeps its own
            if self._live is not None:
                messages = [m for m in messages[:-1] if m != self._live] + messages[-1:]
            if self.bridges:
                messages = drop_unanswered(messages, self.bridges)
            question = messages[-1].get('content')
            if isinstance(question, str):
                self.question_lang = 'zh' if re.search(r'[一-鿿]', question) else 'en'
            parts = [now_line(self.now()) if self.now is not None else '', self.notes() if self.notes is not None else '',
                     self._memory_for(question)]
            text = '\n'.join(p for p in parts if p)
            if text and isinstance(question, str):  # memory and notes in English must not pull a Mandarin reply
                text += '\n' + REPLY_IN['zh' if re.search(r'[一-鿿]', question) else 'en']
            # Replaced every turn: the time stays current, and a corrected or forgotten note never lingers.
            self._live = ({'role': 'user', 'content': json.dumps({'hollie_live_context': text, 'notice': self.NOTICE},
                                                                  ensure_ascii=False)} if text else None)
            context.set_messages(messages[:-1] + ([self._live] if self._live else []) + messages[-1:])
        size = len(json.dumps({'messages': context.get_messages(), 'tools': schemas}, ensure_ascii=False,
                              default=str).encode('utf-8'))
        return size <= self.max_request_bytes

    def _memory_for(self, question):
        if self.recall is None or not isinstance(question, str):
            return ''
        if self._recalled is not None and self._recalled[0] == question:
            return self._recalled[1]
        return self.recall(question)

    async def recall_ahead(self, context):
        """The memory lookup reads the whole store: in a thread, so wake, "stop" and audio never wait on it."""
        messages = context.get_messages()
        question = messages[-1].get('content') if messages and messages[-1].get('role') == 'user' else None
        if self.recall is not None and isinstance(question, str):
            self._recalled = (question, await asyncio.to_thread(self.recall, question))

    @staticmethod
    def limit_response(context):
        text = str(next((m.get('content', '') for m in reversed(context.get_messages())
                         if m.get('role') == 'user'), ''))
        chinese = any('一' <= c <= '鿿' for c in text)
        return TTSSpeakFrame('这段内容太长了，请分成两部分告诉我。' if chinese else
                             'That is too much for one message. Please split it into two parts.')

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            messages = frame.context.get_messages()
            # Preserve mandatory current exchanges in history, but never send an
            # overlarge payload to the Studio proxy and silently lose the turn.
            await self.recall_ahead(frame.context)
            if not self.prepare_context(frame.context):
                await self.push_frame(self.limit_response(frame.context))
                return
            if self.on_turn is not None and messages and messages[-1].get('role') == 'user':
                self.on_turn()  # the complete question, not an intermediate Whisper segment
        await self.push_frame(frame, direction)


class ToolContinuationBoundary(FrameProcessor):
    """Budget SDK tool-result contexts before the LLM consumes them upstream."""

    def __init__(self, history, tools, **kwargs):
        super().__init__(**kwargs)
        self.history, self.tools = history, tools

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.UPSTREAM:
            if not await self.history.prepare_context(frame.context):
                return
            if not self.tools.prepare_context(frame.context):
                await self.push_frame(self.tools.limit_response(frame.context))
                return
        await self.push_frame(frame, direction)


def _task_stacks():
    """Where every asyncio task is waiting, for the log (what hung)."""
    import io
    out = io.StringIO()
    try:
        tasks = asyncio.all_tasks()
    except RuntimeError:  # no running loop
        return ''
    for task in tasks:
        where, coro = [], task.get_coro()
        while coro is not None and len(where) < 12:  # follow the awaits down to what it is waiting on
            frame = getattr(coro, 'cr_frame', None) or getattr(coro, 'gi_frame', None)
            if frame is not None:
                where.append(f'{frame.f_code.co_filename.rsplit("/", 1)[-1]}:{frame.f_lineno} {frame.f_code.co_name}')
            coro = getattr(coro, 'cr_await', None) or getattr(coro, 'gi_yieldfrom', None)
        out.write(f'{task.get_name()}: {" > ".join(where)}\n')
    return out.getvalue()


class Watchdog:
    """No microphone audio for stall_s, or a different default speaker: exit so launchd restarts us cleanly (the
    PortAudio streams are reopened on the new devices)."""

    def __init__(self, clock=time.monotonic, device_id=lambda: None, exit=os._exit, stall_s=5, start_grace_s=20,
                 deaf_s=10):
        self.clock, self.device_id, self.exit, self.stall_s = clock, device_id, exit, stall_s
        self.last_audio, self.device = None, device_id()
        self.started, self.start_grace_s = clock(), start_grace_s
        # wakes in a row with no speech detected after them, and when the last one was
        self.deaf_s, self.unheard_wakes, self.last_wake = deaf_s, 0, None

    def heard(self):
        self.last_audio = self.clock()

    def woke(self):
        self.unheard_wakes, self.last_wake = self.unheard_wakes + 1, self.clock()

    def speech(self):
        self.unheard_wakes = 0

    def unheard(self, peak, detected, loud=1500):
        """A wake's listening window closed with no question. Deafness is only loud audio that speech detection missed
        (it catches loud speech, peak 1200+, even unboosted): a quiet room, a distant voice or a detected cough isn't."""
        if detected or peak < loud:
            self.unheard_wakes = 0

    def check(self):
        if self.last_audio is None and self.clock() - self.started > self.start_grace_s:
            log.warning('watchdog: the microphone never started, restarting')
            self.exit(EXIT_RESTART)
        elif self.last_audio is not None and self.clock() - self.last_audio > self.stall_s:
            log.warning('watchdog: no microphone audio for %.1f s, restarting', self.clock() - self.last_audio)
            self.exit(EXIT_RESTART)
        elif self.device_id() != self.device:
            log.warning('watchdog: the speaker changed, restarting')
            self.exit(EXIT_RESTART)
        elif self.unheard_wakes >= 2 and self.clock() - self.last_wake > self.deaf_s:
            # 2026-12-11: a step between the wake gate and speech detection hung; only a restart brought her back
            log.warning('watchdog: %d wakes in a row with no speech heard after them, restarting. Tasks:\n%s',
                        self.unheard_wakes, _task_stacks())
            self.exit(EXIT_RESTART)


class Pulse(BaseAudioFilter):
    """The transport's input filter: tells the watchdog audio is arriving, then runs the echo canceller."""

    def __init__(self, inner, watchdog, every_s=60, on_audio=None):
        self.inner, self.watchdog, self.every_s, self.on_audio = inner, watchdog, every_s, on_audio
        self.peak, self.chunks, self.next_log = 0, 0, time.monotonic() + 5

    async def start(self, sample_rate):
        if self.inner:
            await self.inner.start(sample_rate)

    async def stop(self):
        if self.inner:
            await self.inner.stop()

    async def process_frame(self, frame):
        if self.inner:
            await self.inner.process_frame(frame)

    async def filter(self, audio):
        self.watchdog.heard()
        self.chunks += 1
        rms = 0
        if audio:
            import numpy as np
            rms = int(np.sqrt(np.mean(np.frombuffer(audio, np.int16).astype(np.float64) ** 2)))
            self.peak = max(self.peak, rms)
        if self.on_audio is not None:
            try:
                self.on_audio(rms, OVERFLOWS['n'], self.chunks)
            except Exception:
                pass
        if time.monotonic() >= self.next_log:  # like the old service's "mic peak_rms" line: proof the mic is alive
            log.info('mic peak_rms=%d chunks=%d overflows=%d', self.peak, self.chunks, OVERFLOWS['n'])
            self.peak, self.chunks, self.next_log = 0, 0, time.monotonic() + (5 if log.isEnabledFor(10) else self.every_s)
        return await self.inner.filter(audio) if self.inner else audio


async def warm_brain(infer, sleep=asyncio.sleep, first_s=5, every_s=240, running=lambda: True):
    """Send Hollie's real instructions to the Studio at start and every few minutes. The Studio keeps only its 10 most
    recent prompts ready; when hers has dropped out, the next answer starts ~2.5 s late."""
    delay = first_s
    while True:
        await sleep(delay)
        delay = every_s
        if not running():
            return
        try:
            await infer()
        except Exception as exc:
            log.info('keep-warm failed: %s', type(exc).__name__)


def studio_probe(url, timeout_s=3.0, connect=None):
    """Every 30 s: is the MacBook reachable? '' if it accepts a connection, else 'down' or 'timeout' (asleep, away).
    Only a connection: a chat request this often could queue behind her answers and evict her cached prompt."""
    import socket
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    try:
        (connect or socket.create_connection)((parts.hostname, parts.port or 80), timeout=timeout_s).close()
        return ''
    except TimeoutError:
        return 'timeout'
    except OSError:
        return 'down'


def studio_answer_probe(url, token, timeout_s=20.0, opener=None):
    """Hourly: does the main brain answer? One token. '' when it does, else 'down', 'timeout' or 'http N'."""
    from urllib.error import HTTPError, URLError
    from urllib.request import Request, urlopen
    body = {'model': 'default_model', 'max_tokens': 1, 'temperature': 0,
            'messages': [{'role': 'user', 'content': 'ok'}]}
    req = Request(url.rstrip('/') + '/v1/chat/completions', method='POST', data=json.dumps(body).encode(),
                  headers={'Content-Type': 'application/json', **({'Authorization': f'Bearer {token}'} if token else {})})
    try:
        with (opener or urlopen)(req, timeout=timeout_s) as reply:
            reply.read()
        return ''
    except HTTPError as exc:
        return f'http {exc.code}'
    except TimeoutError:
        return 'timeout'
    except (URLError, OSError) as exc:
        return 'timeout' if isinstance(getattr(exc, 'reason', None), TimeoutError) else 'down'


def cloud_probe(b, usage):
    """The backup brain's check: a harmless question to Gemini through agy, '' when it answers. Like a real
    answer, it uses the reserve model when Gemini's allowance is at its reserve."""
    from hollie_assistant.brain import Brain
    model = None if usage.allows() else (b.reserve_model or None)
    reply = Brain(b).ask('Say ok.', None, None, threading.Event(), model=model)
    return '' if reply.ok else (reply.error or 'failed')


def warm_context(house):
    """The same system prompt and tool list a real turn sends, so the warm-up fills the cache a real turn reads."""
    from pipecat.processors.aggregators.llm_context import LLMContext

    from .brain import SYSTEM, tool_schemas
    return LLMContext(messages=[{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': 'Hello'}],
                      tools=to_tools_schema(tool_schemas(house)))


def log_policy(debug):
    """(filter, format) for Pipecat's log lines. Normal use: INFO and up, and Pipecat's own messages are left out
    (some carry what people said or tool arguments) - only where and how bad. Test sessions (checked per line, so
    ending one takes effect at once): everything."""
    def keep(record):
        return debug() or record['level'].no >= 20

    def fmt(record):
        words = debug() or not record['name'].startswith('pipecat')
        return '{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function}:{line}' + (
            ' - {message}\n' if words else '\n')
    return keep, fmt


def play_chime(popen=subprocess.Popen):
    """The wake chime, played beside the pipeline (not as Hollie's speech). It is not put in the echo reference:
    afplay starts a little late, and the misaligned canceller then suppressed the first words of the question."""
    popen(['/usr/bin/afplay', CHIME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def keepalive_pcm(n_samples, db=-50, rng=None):
    """Faint -50 dBFS Gaussian noise so Hollie's speaker amplifier never powers down on pure silence
    (power-down swallows the wake chime and the first 1-2 s of speech; confirmed 2026-11-16 & 2026-11-17)."""
    import numpy as np
    rng = rng or np.random.default_rng()
    level = (10 ** (db / 20)) * 32768.0
    return np.clip(rng.standard_normal(n_samples) * level, -32768, 32767).astype(np.int16).tobytes()


class SpeakerKeepAlive:
    """Always-on -50 dBFS background output stream alongside Pipecat's output (never written to echo Reference)."""

    def __init__(self, py_audio, rate=24000, db=-50):
        import numpy as np
        import pyaudio
        rng = np.random.default_rng()
        cont = pyaudio.paContinue
        self._stream = py_audio.open(
            format=py_audio.get_format_from_width(2), channels=1, rate=rate, output=True, frames_per_buffer=2048,
            stream_callback=lambda _in, frames, _t, _st: (keepalive_pcm(frames, db=db, rng=rng), cont))
        self._stream.start_stream()

    def close(self):
        for fn in (self._stream.stop_stream, self._stream.close):
            try:
                fn()
            except Exception:
                pass


def _output_device_name(py_audio):
    try:
        return str(py_audio.get_default_output_device_info().get('name', ''))
    except Exception:
        return ''


def _needs_keepalive(py_audio):
    """Built-in Mac mini Speakers stay active on silence without noise; external powered speakers may sleep."""
    name = _output_device_name(py_audio).lower()
    return 'mac mini speakers' not in name if name else True


def _input_device(name):
    import pyaudio
    pa = pyaudio.PyAudio()
    try:
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if name.lower() in info['name'].lower() and info['maxInputChannels'] > 0:
                return i
    finally:
        pa.terminate()
    return None


async def run(settings, rig=None):  # pragma: no cover - the live service; parts are tested one by one
    """The live service. `rig` (tools/eval_assistant.py) swaps only the room for an evaluation: its transport
    instead of the mic and speaker, its house class (reads Home Assistant, records actions without sending them), no
    chime, watchdog or keep-alive, and `rig.drive(...)` runs the questions. Everything else is the same assembly."""
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.pipeline.task import PipelineParams, PipelineTask
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
    from pipecat.services.openai.llm import OpenAILLMService
    from pipecat.transports.local.audio import LocalAudioTransport, LocalAudioTransportParams

    from hollie_assistant.audio_out import default_output_id
    from hollie_assistant.brain import Brain, agy_settings
    from hollie_assistant.calendar import CalendarService, GoogleCalendarHTTP, ServiceAccountTokenSource, TokenSource
    from hollie_assistant.devices import grab_frame
    from hollie_assistant.hearing import HearingLog
    from hollie_assistant.listen import WakeClient
    from hollie_assistant.service import PHRASES
    from hollie_assistant.timer import Timer
    from hollie_assistant.usage import UsageGate

    from .brain import SYSTEM, tool_schemas
    from .dashboard import DashboardServer, DashboardState
    from .directed import INTERRUPTED, DirectedGate, studio_classifier
    from .echo import EchoCanceller, Reference, SpeakerTap
    from .facts import FactStore, fact_turn, notes_text
    from .guards import ClaimGuard, FastPaths, HistoryWindow, short_reply
    from .slow import BRIDGE, LOOK_BRIDGE, CloudBrain, StudioWatch, ask_cloud, register_slow_tools
    from .stt import make_stt
    from .tools import CHECK_BRIDGE, register_fast_tools, run_home, vacuum_request, zh_home_request
    from .turnlog import AnswerLog, RecordOnly, SessionRecorder, TurnLog
    from .turns import user_aggregator_params
    from .voice import BilingualTTS, prerender
    from .wake_gate import WakeGate

    b = settings.base
    for d in (b.state_dir, b.work_dir):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    from .health import BrainHealth, NoticeTurns, architecture_report, health_report
    started_at = time.monotonic()
    health = BrainHealth(lambda: studio_probe(b.fast_brain_url), lambda: cloud_probe(b, usage),
                         check_studio=lambda: studio_answer_probe(b.fast_brain_url, b.fast_brain_token))
    notice_turns = NoticeTurns()

    dash = DashboardState(meta={
        'mic_device': b.microphone,
        'speaker_device': '?',
        'keepalive': False,
        'echo_cancel': settings.echo_cancel,
        'aec_delay_ms': settings.aec_delay_ms,
        'wake_names': list(b.wake_names),
        'stt_model': settings.stt_model,
    })

    reference = Reference()
    keepalive = None
    if rig is None:
        watchdog = Watchdog(device_id=default_output_id)
        from pipecat.transports.local.audio import LocalAudioInputTransport
        plain_callback = LocalAudioInputTransport._audio_in_callback
        overflows = OVERFLOWS

        def counted(self, in_data, frame_count, time_info, status):  # PortAudio input overflow: audio was dropped
            if status:
                overflows['n'] += 1
            return plain_callback(self, in_data, frame_count, time_info, status)
        LocalAudioInputTransport._audio_in_callback = counted
        transport = LocalAudioTransport(LocalAudioTransportParams(
            audio_in_enabled=True, audio_out_enabled=True, audio_in_sample_rate=16000, audio_out_sample_rate=24000,
            audio_in_filter=Pulse(EchoCanceller(reference, settings.aec_delay_ms) if settings.echo_cancel else None,
                                  watchdog, on_audio=dash.record_audio),
            input_device_index=_input_device(b.microphone)))
        keepalive = SpeakerKeepAlive(transport._pyaudio, rate=24000) if _needs_keepalive(transport._pyaudio) else None
        dash.meta['speaker_device'] = _output_device_name(transport._pyaudio) or 'default'
        dash.meta['keepalive'] = keepalive is not None
    else:
        watchdog = Watchdog(exit=lambda code: None)
        watchdog.check = lambda: None
        transport = rig.transport

    debug = lambda: b.debug_hearing or (b.state_dir/'record-only').exists()  # noqa: E731
    recorder = SessionRecorder(b.hearing_dir/'sessions', enabled=debug)
    plain_write = reference.write

    def write_reference(pcm):  # the echo reference, and in test sessions the speaker track
        plain_write(pcm)
        recorder.write_speaker(pcm)
    reference.write = write_reference

    wake = WakeClient(b.wake_names)
    last_wake_name = [','.join(b.wake_names)]

    def detect_wake(chunk):
        hit = wake.feed(chunk)
        if hit is not None:
            last_wake_name[0] = hit
        return hit is not None

    def on_wake():
        stt.discard_pending()  # a new wake supersedes queued audio/text from the previous question
        recorder.event('wake')
        watchdog.woke()
        dash.emit('wake', f'Wake detected ({last_wake_name[0]})', name=last_wake_name[0])
        if rig is None:
            play_chime()
        asyncio.get_running_loop().create_task(trace_after_wake())

    async def trace_after_wake():
        """2026-12-11: twice she heard the wake word and then nothing. For 12 s after a wake, log what the gate let
        through, speech detection, speech-to-text capture and the open user turn, so the next one shows where."""
        start = dict(gate.trace)
        for i in range(24):
            await asyncio.sleep(0.5)
            t = {k: v - start[k] if k != 'peak' else v for k, v in gate.trace.items()}
            ctrl = getattr(parts.user_agg, '_user_turn_controller', None)
            log.info('after-wake +%.1fs gate=%s held=%s passed=%d silenced=%d peak=%d vad=%d/%d stt_on=%s capture=%s '
                     'turn=%s', (i + 1) / 2, gate.state, bool(gate._held()), t['passed'], t['silenced'], t['peak'],
                     t['vad_start'], t['vad_stop'], getattr(stt, '_user_speaking', None),
                     getattr(stt, '_capture', None) is not None, getattr(ctrl, '_user_turn', None))
            gate.trace['peak'] = 0

    from .live import LiveMode
    live = LiveMode()
    gate = WakeGate(detect_wake, follow_up_s=settings.follow_up_listen_s if b.follow_up_listen_s else 0,
                    turn_cap_s=settings.turn_cap_s, on_wake=on_wake, keep_open=lambda: live.active,
                    on_unheard=lambda peak, detected: on_unheard(peak, detected),
                    on_reply_done=lambda: on_reply_done(),
                    on_vad=lambda active: (active and watchdog.speech(),
                                           dash.emit('vad', 'Speech started' if active else 'Speech ended',
                                                     active=active)))
    dash._live_fn = lambda: {
        'gate_state': gate.state,
        'user_speaking': gate.user_speaking,
        'follow_up': gate.follow_up,
        'live': live.active,
        'held': gate._held(),
        'wake_connected': wake.sock is not None,
        'brains': health.state(),
    }

    house = None
    if b.ha_url and b.ha_token_file.exists():
        from hollie_assistant.house import House
        house = (House if rig is None else rig.house_class(House))(b.ha_url, b.ha_token_file.read_text().strip(),
                      roborock_vacuum=settings.roborock_vacuum, roborock_areas=settings.roborock_areas,
                      retired_vacuums=settings.retired_vacuums)

        def keep_fresh():
            while True:
                ok = house.refresh()
                log.info('house devices=%d rooms=%d ok=%s', len(house.devices), len(house.rooms), ok)
                time.sleep(house.refresh_s if ok else 30)
        threading.Thread(target=keep_fresh, daemon=True).start()
    calendar = None
    if b.calendar_id:
        tokens = (ServiceAccountTokenSource(b.calendar_service_account_file)
                  if b.calendar_service_account_file.exists() else TokenSource(b.calendar_token_file))
        calendar = CalendarService(GoogleCalendarHTTP(tokens), b.calendar_id, b.calendar_name)

    def usage_run():
        return subprocess.run([str(b.agy), '--settings', __import__('json').dumps(agy_settings(b.work_dir)), '-p',
                               '/usage', '--print-timeout', '60s'], capture_output=True, text=True, timeout=70,
                              cwd=b.work_dir).stdout
    usage = UsageGate(usage_run, b.reserve_percent, b.usage_max_age_s)
    from .conversation_memory import studio_summarizer
    history = HistoryWindow(keep=settings.history_keep, gap_s=settings.history_idle_s,
                            max_chars=settings.history_max_chars, max_bytes=settings.history_max_bytes,
                            summary_max_chars=settings.history_summary_chars,
                            summarize=studio_summarizer(b.fast_brain_url, b.fast_brain_token,
                                                       max_chars=settings.history_summary_chars))
    cloud = CloudBrain(Brain(b, memory=True), usage, lambda dest: grab_frame(b, dest), b, history.recent, summary=history.summary, context_epoch=history.epoch)

    llm = OpenAILLMService(api_key=b.fast_brain_token or 'none', base_url=b.fast_brain_url.rstrip('/') + '/v1',
                           settings=OpenAILLMService.Settings(model='default_model', temperature=0, max_tokens=320))
    follow_up = lambda: gate.follow_up  # noqa: E731
    directed = DirectedGate(follow_up, studio_classifier(b.fast_brain_url, b.fast_brain_token, summary=history.summary,
                                                          timeout_s=2.0),
                            lambda: (history.recent() or [None])[-1], live=live,
                            classify_interruption=studio_classifier(b.fast_brain_url, b.fast_brain_token,
                                                                    timeout_s=2.0, prompt=INTERRUPTED),
                            since_wake=lambda: gate.clock() - gate.last_wake)
    # tools go by whether the turn they answer was woken, not by the gate's flag when they happen to run
    turn_follow_up = lambda: directed.turn_follow_up  # noqa: E731
    facts = FactStore(b.state_dir/'facts.json')
    from .distill import distill_one, enrich
    from .memory import MemoryStore, TurnRecorder, forget_turn, remember_reply
    memory = MemoryStore(b.state_dir/'memory.sqlite', gap_s=settings.history_idle_s)
    turn_recorder = TurnRecorder(memory)
    cloud.recall = memory.cloud_notes

    def ask_studio(messages):
        """The distiller's model call: the MacBook, 256-token replies (its proxy's cap)."""
        from urllib.request import Request, urlopen
        body = {'model': 'default_model', 'temperature': 0, 'max_tokens': 256, 'messages': messages}
        req = Request(b.fast_brain_url.rstrip('/') + '/v1/chat/completions', method='POST',
                      data=json.dumps(body, ensure_ascii=False).encode(),
                      headers={'Content-Type': 'application/json',
                               **({'Authorization': f'Bearer {b.fast_brain_token}'} if b.fast_brain_token else {})})
        with urlopen(req, timeout=90) as reply:
            return json.load(reply)['choices'][0]['message'].get('content') or ''

    def distill_loop():
        """Episodes into facts, only while she is asleep and has been for 2 minutes, never ahead of a reply."""
        while True:
            time.sleep(60)
            try:
                turn_recorder.flush_if_idle(30)
                quiet = (gate.state == 'idle' and time.monotonic() - gate.last_wake > 120
                         and time.time() - turn_recorder.last_at > 120)
                if not quiet or not health.studio_up:
                    continue
                memory.close_idle()
                for episode in memory.pending(1):  # one a minute: a live question never queues behind several
                    result = distill_one(memory, episode, ask_studio, max_parts=1)  # a long one: a part a minute
                    log.info('memory distilled episode=%d %s', episode['id'], result)
                if gate.state == 'idle' and enrich(memory, ask_studio, limit=2):
                    log.info('memory questions written for new facts')
            except Exception:
                log.exception('memory distiller failed')
    threading.Thread(target=distill_loop, daemon=True).start()

    def memory_turn(text, unwoken):
        """"Forget that ..." first (that turn is not kept, or it would be learned again), then the object notes."""
        said = forget_turn(memory, text, unwoken)
        if said is not None:
            turn_recorder.discard()
            return said
        said = fact_turn(facts, text, unwoken)
        if said is None:
            return None
        said, drop = remember_reply(memory, text, said)
        if drop:
            turn_recorder.discard()
        return said
    def status_report(lang='en'):
        return health_report(health, house=house, calendar=calendar, wake_connected=wake.sock is not None,
                             live_active=live.active, uptime_s=time.monotonic() - started_at, lang=lang)
    from .arms import ArmController
    from .controls import SelfControls
    arms = ArmController()
    timer = Timer(path=b.state_dir/'timer.json')
    register_fast_tools(llm, house, calendar, b, turn_follow_up, facts=facts, status=status_report,
                        timer=timer, arms=arms,
                        architecture=lambda lang='en': architecture_report(stt_model=settings.stt_model, lang=lang))

    async def say(text):
        await llm.push_frame(TTSSpeakFrame(text))
    register_slow_tools(llm, cloud, turn_follow_up, say)

    def on_watch(kind, detail):
        if kind == 'llm_error':
            dash.emit('error', f'LLM error: {detail}')
        elif kind == 'retry':
            dash.emit('error', f'Gemini unavailable ({cloud.last_error}), asking the Studio again: {detail}')
        elif kind == 'waiting':
            dash.emit('error', f'Studio slow and Gemini down: waiting for the Studio: {detail}')
        elif kind == 'gave_up':
            dash.emit('error', f'No answer from the Studio in time: {detail}')
        else:
            dash.emit('error', f'Studio fallback to Gemini: {detail}')

    async def cloud_answer(question):  # None when the cloud failed: the watch asks the Studio again
        text = await ask_cloud(cloud, question, False)
        if cloud.last_error == '':
            health.saw_cloud_ok()
        return None if cloud.last_error not in ('', 'cancelled') else text

    watch = StudioWatch(cloud_answer, timeout_s=settings.studio_wait_s,
                        tool_timeout_s=max(settings.studio_wait_s, 6.5), stream_timeout_s=settings.stream_wait_s,
                        on_event=on_watch, cloud_ok=lambda: cloud.available() and health.cloud_up,
                        studio_up=lambda: health.studio_up)

    context = LLMContext(messages=[{'role': 'system', 'content': SYSTEM}])
    aggregators = LLMContextAggregatorPair(context, user_params=user_aggregator_params(settings, said=lambda: live.said))
    hearing = HearingLog(b.hearing_dir, b.debug_keep)
    stt = make_stt(settings)
    turns = TurnLog(b.hearing_dir/'turns.jsonl', words=debug)
    stt.dump, stt.dump_dir = debug, b.hearing_dir/'segments'
    # a transcript is speech heard too: the turn-start signal alone missed some (false restart, 2026-12-11 22:36)
    stt.on_transcript = lambda text, lang, nsp, alp, raw=None: (
        watchdog.speech(),
        dash.emit('stt', text, text=text, lang=lang, nsp=nsp, alp=alp) if text
        else dash.emit('stt', f'[filtered] {raw}', text=raw, lang=lang, nsp=nsp, alp=alp, filtered=True))
    stt.on_error = lambda msg: dash.emit('error', msg)
    heard_lang = ['en']
    _transcript = stt.on_transcript
    stt.on_transcript = lambda text, lang, *rest: (heard_lang.__setitem__(0, lang or heard_lang[0]),
                                                  _transcript(text, lang, *rest))

    def on_reply_done():
        """After her reply to a woken question: a brain that went down is said once (2026-12-14)."""
        idle = watch.timer is None and watch.fallback_task is None and not gate.tools_running
        if idle:
            turn_recorder.flush()  # her answer is complete: later alarms or notices are not part of it
        notice = health.take_notice(heard_lang[0]) if notice_turns.reply_done(idle) else None
        if notice:
            asyncio.get_running_loop().create_task(say(notice))

    def watch_brains():
        """The main brain every 30 s, both brains hourly (first after a minute); changes logged and shown."""
        seen, next_check = health.state(), time.monotonic() + 60
        while True:
            if time.monotonic() >= next_check:
                health.check()  # hourly; every 5 minutes while one is down, so a fix (a sign-in) shows soon
                next_check = time.monotonic() + (3600 if health.studio_up and health.cloud_up else 300)
            else:
                health.probe()
            now = health.state()
            if now != seen:
                log.info('brain studio=%s(%s) cloud=%s(%s)', now['studio'], now['studio_error'], now['cloud'],
                         now['cloud_error'])
                for k, name in (('studio', 'Main brain (MacBook)'), ('cloud', 'Backup brain (Gemini)')):
                    if now[k] == 'down' and seen[k] == 'up':
                        dash.emit('error', f'{name} down: {now[k + "_error"]}')
                seen = now
            time.sleep(30)
    threading.Thread(target=watch_brains, daemon=True).start()

    def on_unheard(peak, detected):
        """Woken, then no question (2026-12-12: five times in a day, each met with silence; or speech that decoded to
        no words). Say so, once: the follow-up window that opens after it has no wake authority and reports nothing."""
        log.info('unheard wake peak=%d detected=%s', peak, detected)
        watchdog.unheard(peak, detected)
        if (b.state_dir/'record-only').exists():
            return  # a recording session: nothing is answered
        dash.emit('stt', f'[no question after the wake word, loudest {peak}]', filtered=True)
        asyncio.get_running_loop().create_task(say('抱歉，我没听清。' if heard_lang[0] == 'zh'
                                                   else "Sorry, I didn't catch that."))

    def on_tool(name, args=None):
        arg_s = f' {__import__("json").dumps(args, ensure_ascii=False)}' if args else ''
        dash.emit('tool', f'{name}{arg_s}', tool=name, args=args)
        turn_recorder.tool(name)

    from . import tools as tools_module
    if b.fast_brain_url:
        from .tools import studio_translator
        tools_module.TRANSLATE = studio_translator(b.fast_brain_url, b.fast_brain_token)

    async def vacuum_turn(text, unwoken, *, stop_only=False):
        devices = house.devices if house is not None else {}
        args = vacuum_request(text, devices) or (None if stop_only or house is None else zh_home_request(text, devices))
        if args is None or (stop_only and args['action'] != 'stop'):
            return None
        # Authority arrived on this transcript, independent of later queued turns.
        return await asyncio.to_thread(run_home, house, text, args, unwoken)

    last_spoken = ['']
    bridges_set = set((*BRIDGE.values(), *LOOK_BRIDGE.values(), *CHECK_BRIDGE.values()))
    controls = SelfControls(last_reply=lambda: last_spoken[0], mute_for=gate.mute_for, unmute=gate.unmute)

    parts = Parts(
        transport_in=transport.input(), recorder=recorder, gate=gate, stt=stt,
        record_only=RecordOnly(b.state_dir/'record-only', hearing, active=lambda: gate.state != 'idle'),
        directed=directed,
        fast_paths=FastPaths(timer, vacuum=vacuum_turn, facts=lambda text, unwoken: memory_turn(text, unwoken),
                            live=live, wake_only=gate.follow_up_s == 0, status=status_report,
                            controls=controls.handle,
                            on_event=lambda kind, msg: ((arms.stop(), gate.stopped()) if kind == 'stop' else gate.answered(),
                                                        dash.emit('tool', f'fast_path:{kind} {msg}', tool=kind))),
        user_agg=aggregators.user(), history=history,
        answers=AnswerLog(turns, turn_follow_up, on_tool=on_tool),
        tools=LiveTools(lambda: tool_schemas(house),
                        on_turn=lambda: (gate.hold(), notice_turns.turn_started(not directed.turn_follow_up)), notes=lambda: notes_text(facts), recall=memory.recall,
                        now=datetime.now, bridges=(*BRIDGE.values(), *LOOK_BRIDGE.values(), *CHECK_BRIDGE.values())),
        watch=watch, llm=llm,
        claim=ClaimGuard(on_event=lambda kind, msg: dash.emit('error', f'claim blocked: {msg}'), memory=True,
                         short=lambda: short_reply(context),
                         # a reply ending in a question listens for the answer, even with follow-up listening off
                         on_question=lambda: gate.expect_reply(follow_up=True, reply=True)),
        tts=BilingualTTS(str(b.home/'models/kokoro-v1.0.int8.onnx'), str(b.home/'models/voices-v1.0.bin'),
                         voice_en=settings.voice_en, voice_zh=settings.voice_zh, speed=b.voice_speed,
                         on_speak=lambda text: (live.said.append(text), live.touch(), turn_recorder.said(text),
                                                last_spoken.__setitem__(0, text) if text not in bridges_set else None,
                                                dash.emit('reply', text, text=text)),
                         on_error=lambda msg: dash.emit('error', msg)),
        transport_out=transport.output(), tap=SpeakerTap(reference), assistant_agg=aggregators.assistant())
    # Upstream tool continuations reach this boundary before the watch starts
    # its timer, then keep their direction into the SDK's LLM service.
    parts.tool_continuations = ToolContinuationBoundary(history, parts.tools)
    task = PipelineTask(Pipeline(ordered(parts)), params=PipelineParams(enable_metrics=True),
                        idle_timeout_secs=None)

    def on_verdict(verdict, text):
        dash.emit('gate', f'{verdict}: {text}', verdict=verdict, follow_up=directed.last_follow_up)
        if verdict == 'answer':
            turn_recorder.question(text)  # everything said to her that she takes up becomes part of an episode
        if verdict in ('silent', 'ask'):
            if verdict == 'ask':
                gate.expect_reply(follow_up=directed.last_follow_up)
            turns.turn('follow_up' if gate.follow_up else 'woken', None,
                       'gate_silent' if verdict == 'silent' else 'gate_ask', gate.follow_up, {}, text=text)
    parts.directed.on_verdict = on_verdict
    parts.claim.question_lang = lambda: parts.tools.question_lang
    if b.fast_brain_url:  # an English slip answering a Mandarin question is said in Mandarin (2026-12-15)
        from .tools import studio_translator
        parts.claim.translate = studio_translator(b.fast_brain_url, b.fast_brain_token, what='spoken reply',
                                                  max_tokens=300, timeout_s=6.0)  # a whole reply

    def on_gate_error(msg):
        log.info('%s', msg)  # names the exception type only, never the words
        dash.emit('error', msg)
    parts.directed.on_error = on_gate_error
    parts.directed.on_overheard = gate.close_window
    parts.directed.on_wait = gate.hold_on

    dash_server = None
    if settings.dashboard_port > 0:
        try:
            def manual_listen():
                last_wake_name[0] = 'manual'
                gate.request_listen()
            def manual_stop():
                dash.emit('tool', 'dashboard: stop', tool='stop')
                gate.request_stop()
            dash_server = DashboardServer(dash, host=settings.dashboard_host, port=settings.dashboard_port,
                                          on_listen=manual_listen, on_stop=manual_stop, memory=memory)
            log.info('dashboard listening on http://%s:%d', settings.dashboard_host, dash_server.port)
        except OSError as exc:
            log.warning('dashboard failed to bind: %s', exc)

    async def prepare():  # first question, first fixed line: no waiting for a model to load
        try:
            await asyncio.to_thread(stt.warm)
            parts.tts.ready = await asyncio.to_thread(prerender, parts.tts, [
                PHRASES['status_ok'], 'Yes?', '嗯？', *BRIDGE.values(), *LOOK_BRIDGE.values(),
                *CHECK_BRIDGE.values()])
            log.info('ready lines=%d', len(parts.tts.ready))
        except Exception as exc:
            log.info('prepare failed: %s', type(exc).__name__)
    warm_tasks = [asyncio.create_task(prepare()), asyncio.create_task(
        warm_brain(lambda: llm.run_inference(warm_context(house), max_tokens=1)))]

    async def background():
        while True:
            await asyncio.sleep(0.5)
            watchdog.check()
            try:
                if b.listen_request.exists():  # a recording session or a check asked her to listen
                    b.listen_request.unlink()
                    last_wake_name[0] = 'listen.request'
                    gate.request_listen()
                due = timer.due_message()
                if due:
                    await task.queue_frames([TTSSpeakFrame(due)])
            except Exception as exc:  # a full disk must not end the watchdog and the timer with it
                log.info('background step failed: %s', type(exc).__name__)
    loop_task = asyncio.get_running_loop().create_task(background())
    rig_task = None
    if rig is not None:
        rig_task = asyncio.get_running_loop().create_task(rig.drive(
            task=task, gate=gate, dash=dash, parts=parts, facts=facts, history=history, house=house))
    log.info('started wake=%s stt=%s', ','.join(b.wake_names), settings.stt_model)
    try:
        await PipelineRunner(handle_sigint=rig is None).run(task)
    finally:
        loop_task.cancel()
        if rig_task is not None:
            rig_task.cancel()
        for t in warm_tasks:
            t.cancel()
        if dash_server is not None:
            dash_server.close()
        if keepalive is not None:
            keepalive.close()
        recorder.close()


def main():  # pragma: no cover
    from .settings import PipecatSettings
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    settings = PipecatSettings.load(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home()/'hollie-assistant/config.json',
                                    Path.home()/'hollie-pipecat/pipecat.json')
    from loguru import logger
    logger.remove()  # Pipecat's DEBUG lines include what people said: only in test sessions
    keep, fmt = log_policy(lambda: settings.base.debug_hearing or (settings.base.state_dir/'record-only').exists())
    logger.add(sys.stderr, level='DEBUG', filter=keep, format=fmt)
    asyncio.run(run(settings))


if __name__ == '__main__':  # pragma: no cover
    main()
