"""Hollie on Pipecat: the assembled pipeline and the M1 service entry point.

mic → echo cancel → wake gate → Whisper → record-only → "for me?" gate → fast paths → conversation → memory window
→ live tools → Studio watch → fast LLM → (watch) → claim guard → voice → speaker → speaker tap → assistant memory
"""
import asyncio
from dataclasses import dataclass
import logging
import os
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


def ordered(p):
    return [p.transport_in, p.recorder, p.gate, p.stt, p.record_only, p.directed, p.fast_paths, p.user_agg, p.history,
            p.answers, p.tools,
            p.watch.before, p.llm, p.watch.after, p.claim, p.tts, p.transport_out, p.tap, p.assistant_agg]


def to_tools_schema(tools):
    """OpenAI-style tool dicts (hollie_pipecat.brain, house.tool()) as Pipecat's ToolsSchema."""
    return ToolsSchema(standard_tools=[
        FunctionSchema(name=t['function']['name'], description=t['function'].get('description', ''),
                       properties=t['function']['parameters'].get('properties', {}),
                       required=t['function']['parameters'].get('required', []))
        for t in tools])


class LiveTools(FrameProcessor):
    """Before the LLM: the tool list for this turn (the house's device list changes when it loads or refreshes)."""

    def __init__(self, schemas, **kwargs):
        super().__init__(**kwargs)
        self.schemas = schemas

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            frame.context.set_tools(to_tools_schema(self.schemas()))
        await self.push_frame(frame, direction)


class Watchdog:
    """No microphone audio for stall_s, or a different default speaker: exit so launchd restarts us cleanly (the
    PortAudio streams are reopened on the new devices)."""

    def __init__(self, clock=time.monotonic, device_id=lambda: None, exit=os._exit, stall_s=5, start_grace_s=20):
        self.clock, self.device_id, self.exit, self.stall_s = clock, device_id, exit, stall_s
        self.last_audio, self.device = None, device_id()
        self.started, self.start_grace_s = clock(), start_grace_s

    def heard(self):
        self.last_audio = self.clock()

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


class Pulse(BaseAudioFilter):
    """The transport's input filter: tells the watchdog audio is arriving, then runs the echo canceller."""

    def __init__(self, inner, watchdog, every_s=60):
        self.inner, self.watchdog, self.every_s = inner, watchdog, every_s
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
        if audio:
            import numpy as np
            self.peak = max(self.peak, int(np.sqrt(np.mean(np.frombuffer(audio, np.int16).astype(np.float64) ** 2))))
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


async def run(settings):  # pragma: no cover - the live service; parts are tested one by one
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.pipeline.task import PipelineParams, PipelineTask
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.aggregators.llm_response_universal import (LLMContextAggregatorPair,
                                                                       LLMUserAggregatorParams)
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
    from .directed import DirectedGate, studio_classifier
    from .echo import EchoCanceller, Reference, SpeakerTap
    from .guards import ClaimGuard, FastPaths, HistoryWindow
    from .slow import BRIDGE, LOOK_BRIDGE, CloudBrain, StudioWatch, ask_cloud, register_slow_tools
    from .stt import make_stt
    from .tools import register_fast_tools
    from .turnlog import AnswerLog, RecordOnly, SessionRecorder, TurnLog
    from .turns import turn_strategies, vad_params
    from .voice import BilingualTTS, prerender
    from .wake_gate import WakeGate

    b = settings.base
    for d in (b.state_dir, b.work_dir):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)

    watchdog = Watchdog(device_id=default_output_id)
    from pipecat.transports.local.audio import LocalAudioInputTransport
    plain_callback = LocalAudioInputTransport._audio_in_callback
    overflows = OVERFLOWS

    def counted(self, in_data, frame_count, time_info, status):  # PortAudio input overflow: audio was dropped
        if status:
            overflows['n'] += 1
        return plain_callback(self, in_data, frame_count, time_info, status)
    LocalAudioInputTransport._audio_in_callback = counted
    reference = Reference()
    transport = LocalAudioTransport(LocalAudioTransportParams(
        audio_in_enabled=True, audio_out_enabled=True, audio_in_sample_rate=16000, audio_out_sample_rate=24000,
        audio_in_filter=Pulse(EchoCanceller(reference, settings.aec_delay_ms) if settings.echo_cancel else None,
                              watchdog),
        input_device_index=_input_device(b.microphone)))
    keepalive = SpeakerKeepAlive(transport._pyaudio, rate=24000)

    debug = lambda: b.debug_hearing or (b.state_dir/'record-only').exists()  # noqa: E731
    recorder = SessionRecorder(b.hearing_dir/'sessions', enabled=debug)
    plain_write = reference.write

    def write_reference(pcm):  # the echo reference, and in test sessions the speaker track
        plain_write(pcm)
        recorder.write_speaker(pcm)
    reference.write = write_reference

    def on_wake():
        recorder.event('wake')
        play_chime()
    wake = WakeClient(b.wake_names)
    gate = WakeGate(lambda chunk: wake.feed(chunk) is not None, follow_up_s=b.follow_up_listen_s,
                    turn_cap_s=settings.turn_cap_s, on_wake=on_wake)

    house = None
    if b.ha_url and b.ha_token_file.exists():
        from hollie_assistant.house import House
        house = House(b.ha_url, b.ha_token_file.read_text().strip())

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
    history = HistoryWindow(gap_s=b.follow_up_s)
    cloud = CloudBrain(Brain(b), usage, lambda dest: grab_frame(b, dest), b, history.recent)

    llm = OpenAILLMService(api_key=b.fast_brain_token or 'none', base_url=b.fast_brain_url.rstrip('/') + '/v1',
                           settings=OpenAILLMService.Settings(model='default_model', temperature=0, max_tokens=320))
    follow_up = lambda: gate.follow_up  # noqa: E731
    directed = DirectedGate(follow_up, studio_classifier(b.fast_brain_url, b.fast_brain_token),
                            lambda: (history.recent() or [None])[-1])
    # tools go by whether the turn they answer was woken, not by the gate's flag when they happen to run
    turn_follow_up = lambda: directed.turn_follow_up  # noqa: E731
    register_fast_tools(llm, house, calendar, b, turn_follow_up)

    async def say(text):
        await llm.push_frame(TTSSpeakFrame(text))
    register_slow_tools(llm, cloud, turn_follow_up, say)
    watch = StudioWatch(lambda q: ask_cloud(cloud, q, False), timeout_s=settings.studio_wait_s)

    context = LLMContext(messages=[{'role': 'system', 'content': SYSTEM}])
    aggregators = LLMContextAggregatorPair(context, user_params=LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(params=vad_params(settings)), user_turn_strategies=turn_strategies(settings)))
    hearing = HearingLog(b.hearing_dir, b.debug_keep)
    timer = Timer(path=b.state_dir/'timer.json')
    stt = make_stt(settings)
    turns = TurnLog(b.hearing_dir/'turns.jsonl', words=debug)
    stt.dump, stt.dump_dir = debug, b.hearing_dir/'segments'
    parts = Parts(
        transport_in=transport.input(), recorder=recorder, gate=gate, stt=stt,
        record_only=RecordOnly(b.state_dir/'record-only', hearing, active=lambda: gate.state != 'idle'),
        directed=directed,
        fast_paths=FastPaths(timer), user_agg=aggregators.user(), history=history, answers=AnswerLog(turns, turn_follow_up),
        tools=LiveTools(lambda: tool_schemas(house)), watch=watch, llm=llm, claim=ClaimGuard(),
        tts=BilingualTTS(str(b.home/'models/kokoro-v1.0.int8.onnx'), str(b.home/'models/voices-v1.0.bin'),
                         voice_en=settings.voice_en, voice_zh=settings.voice_zh, speed=b.voice_speed),
        transport_out=transport.output(), tap=SpeakerTap(reference), assistant_agg=aggregators.assistant())
    task = PipelineTask(Pipeline(ordered(parts)), params=PipelineParams(enable_metrics=True),
                        idle_timeout_secs=None)
    def on_verdict(verdict, text):
        if verdict == 'answer':
            gate.hold()  # the room is not heard until she answers
        else:
            turns.turn('follow_up' if gate.follow_up else 'woken', None,
                       'gate_silent' if verdict == 'silent' else 'gate_ask', gate.follow_up, {}, text=text)
    parts.directed.on_verdict = on_verdict

    async def prepare():  # first question, first fixed line: no waiting for a model to load
        try:
            await asyncio.to_thread(stt.warm)
            parts.tts.ready = await asyncio.to_thread(prerender, parts.tts, [
                PHRASES['status_ok'], 'Yes?', '嗯？', *BRIDGE.values(), *LOOK_BRIDGE.values()])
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
                    gate.request_listen()
                due = timer.due_message()
                if due:
                    await task.queue_frames([TTSSpeakFrame(due)])
            except Exception as exc:  # a full disk must not end the watchdog and the timer with it
                log.info('background step failed: %s', type(exc).__name__)
    loop_task = asyncio.get_running_loop().create_task(background())
    log.info('started wake=%s stt=%s', ','.join(b.wake_names), settings.stt_model)
    try:
        await PipelineRunner(handle_sigint=True).run(task)
    finally:
        loop_task.cancel()
        for t in warm_tasks:
            t.cancel()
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
