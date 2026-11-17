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
    tools: Any
    watch: Any
    llm: Any
    claim: Any
    tts: Any
    transport_out: Any
    tap: Any
    assistant_agg: Any


def ordered(p):
    return [p.transport_in, p.recorder, p.gate, p.stt, p.record_only, p.directed, p.fast_paths, p.user_agg, p.history, p.tools,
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


def keep_warm(ping, sleep=time.sleep, every_s=240, running=lambda: True):
    """Ask the Studio a tiny question every few minutes so its prompt cache stays hot (cold: 2.5–5 s)."""
    while True:
        sleep(every_s)
        if not running():
            return
        try:
            ping()
        except Exception as exc:
            log.info('keep-warm failed: %s', type(exc).__name__)


def play_chime(popen=subprocess.Popen):
    """The wake chime, played beside the pipeline (not as Hollie's speech). It is not put in the echo reference:
    afplay starts a little late, and the misaligned canceller then suppressed the first words of the question."""
    popen(['/usr/bin/afplay', CHIME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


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
    from hollie_assistant.fast_brain import FastBrain
    from hollie_assistant.hearing import HearingLog
    from hollie_assistant.listen import WakeClient
    from hollie_assistant.timer import Timer
    from hollie_assistant.usage import UsageGate

    from .brain import SYSTEM, tool_schemas
    from .directed import DirectedGate, studio_classifier
    from .echo import EchoCanceller, Reference, SpeakerTap
    from .guards import ClaimGuard, FastPaths, HistoryWindow
    from .slow import CloudBrain, StudioWatch, ask_cloud, register_slow_tools
    from .stt import make_stt
    from .tools import register_fast_tools
    from .turnlog import RecordOnly, SessionRecorder, TurnLog
    from .turns import turn_strategies, vad_params
    from .voice import BilingualTTS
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

    debug = lambda: b.debug_hearing or (b.state_dir/'record-only').exists()  # noqa: E731
    recorder = SessionRecorder(b.hearing_dir/'sessions', enabled=debug)
    plain_write = reference.write

    def write_reference(pcm):  # the echo reference, and in test sessions the speaker track
        plain_write(pcm)
        recorder.write_speaker(pcm)
    reference.write = write_reference

    def wake():
        recorder.event('wake')
        play_chime()
    wake = WakeClient(b.wake_names)
    gate = WakeGate(lambda chunk: wake.feed(chunk) is not None, follow_up_s=b.follow_up_listen_s,
                    turn_cap_s=settings.turn_cap_s, on_wake=wake)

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
    register_fast_tools(llm, house, calendar, b, follow_up)

    async def say(text):
        await llm.push_frame(TTSSpeakFrame(text))
    register_slow_tools(llm, cloud, follow_up, say)
    watch = StudioWatch(lambda q: ask_cloud(cloud, q, False), timeout_s=b.fast_brain_total_s)

    context = LLMContext(messages=[{'role': 'system', 'content': SYSTEM}])
    aggregators = LLMContextAggregatorPair(context, user_params=LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(params=vad_params(settings)), user_turn_strategies=turn_strategies(settings)))
    hearing = HearingLog(b.hearing_dir, b.debug_keep)
    timer = Timer(path=b.state_dir/'timer.json')
    stt = make_stt(settings)
    stt.dump, stt.dump_dir = debug, b.hearing_dir/'segments'
    parts = Parts(
        transport_in=transport.input(), recorder=recorder, gate=gate, stt=stt,
        record_only=RecordOnly(b.state_dir/'record-only', hearing, active=lambda: gate.state != 'idle'),
        directed=DirectedGate(follow_up, studio_classifier(b.fast_brain_url, b.fast_brain_token),
                              lambda: (history.recent() or [None])[-1]),
        fast_paths=FastPaths(timer), user_agg=aggregators.user(), history=history,
        tools=LiveTools(lambda: tool_schemas(house)), watch=watch, llm=llm, claim=ClaimGuard(),
        tts=BilingualTTS(str(b.home/'models/kokoro-v1.0.int8.onnx'), str(b.home/'models/voices-v1.0.bin'),
                         voice_en=settings.voice_en, voice_zh=settings.voice_zh, speed=b.voice_speed),
        transport_out=transport.output(), tap=SpeakerTap(reference), assistant_agg=aggregators.assistant())
    task = PipelineTask(Pipeline(ordered(parts)), params=PipelineParams(enable_metrics=True),
                        idle_timeout_secs=None)
    turns = TurnLog(b.hearing_dir/'turns.jsonl', words=debug)
    parts.directed.on_verdict = lambda verdict, text: verdict in ('silent', 'ask') and turns.turn(
        'follow_up' if gate.follow_up else 'woken', None, 'gate_silent' if verdict == 'silent' else 'gate_ask',
        gate.follow_up, {}, text=text)

    ping_brain = FastBrain(b.fast_brain_url, b.fast_brain_connect_s, 15.0, token=b.fast_brain_token)
    threading.Thread(target=keep_warm, args=(lambda: ping_brain.decide('Hello'),), daemon=True).start()
    threading.Thread(target=lambda: ping_brain.decide('Hello'), daemon=True).start()  # warm at start too

    async def background():
        while True:
            await asyncio.sleep(0.5)
            watchdog.check()
            try:
                b.listen_request.unlink()  # a recording session or a check asked her to listen
                gate.request_listen()
            except FileNotFoundError:
                pass
            due = timer.due_message()
            if due:
                await task.queue_frames([TTSSpeakFrame(due)])
    loop_task = asyncio.get_running_loop().create_task(background())
    log.info('started wake=%s stt=%s', ','.join(b.wake_names), settings.stt_model)
    try:
        await PipelineRunner(handle_sigint=True).run(task)
    finally:
        loop_task.cancel()
        recorder.close()


def main():  # pragma: no cover
    from .settings import PipecatSettings
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    settings = PipecatSettings.load(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home()/'hollie-assistant/config.json',
                                    Path.home()/'hollie-pipecat/pipecat.json')
    from loguru import logger
    logger.remove()  # Pipecat's DEBUG lines include what people said: only in test sessions
    debug = settings.base.debug_hearing or (settings.base.state_dir/'record-only').exists()
    logger.add(sys.stderr, level='DEBUG' if debug else 'INFO')
    asyncio.run(run(settings))


if __name__ == '__main__':  # pragma: no cover
    main()
