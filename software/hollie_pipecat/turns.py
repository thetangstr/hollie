"""Turn taking: when Hollie is silent, a turn starts when the VAD hears speech (Pipecat's usual path, so no words
are lost); while she is speaking, a voice that keeps going over her for TALK_OVER_S starts one and interrupts her (a cough
doesn't; her echo, after the echo canceller, doesn't reach the detector), and so does a transcribed stop word. The end of a turn is decided by Smart Turn v3 on short VAD silences, with a silence fallback.
The wake word interrupts her too, through the wake gate."""
import asyncio
import time
import re

from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, InputAudioRawFrame, InterruptionFrame,
                                   TranscriptionFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
from pipecat.turns.user_start.base_user_turn_start_strategy import BaseUserTurnStartStrategy
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from hollie_assistant.router import normalize
from .live import barge_in

STOP_WORDS = ('stop', '停', '停下', '别说了', '算了')
# Seconds of microphone audio a voice must keep going over her, after the detector first hears it (itself 0.2 s
# in), before she stops: a cough ends before the detector's own 0.25 s stop wait would let this through.
TALK_OVER_S = 0.5
_ENGLISH = re.compile(r'\b(' + '|'.join(w for w in STOP_WORDS if w.isascii()) + r')\b')


# "Wait" / "hold on" (owner, 2026-12-18): stop her like "stop" does, but keep listening for what comes next.
WAIT = re.compile(r"\b(?:wait(?!\s+times?\b)|hold on|hang on|one sec(?:ond)?|one moment|just a (?:sec(?:ond)?|moment|minute)"
                  r"|pause)\b|等一下|等等|稍等|等会儿|等一会", re.I)
_WAIT_REST = re.compile(r"\b(?:a|sec(?:ond)?|minute|moment|please|hollie|holly|hey|ok(?:ay)?|um|uh)\b|[^\w]|_", re.I)


def is_wait(text):
    return bool(WAIT.search(text or ''))


def only_wait(text):
    """"Hold on." / "Wait, wait." / "等一下。": nothing else to answer."""
    return is_wait(text) and not _WAIT_REST.sub('', WAIT.sub('', text))


def is_stop(text):
    """A stop word anywhere: whole words for English, any occurrence for Chinese."""
    t = normalize(text)
    return bool(_ENGLISH.search(t)) or any(w in text for w in STOP_WORDS if not w.isascii())


class StopWordStartStrategy(BaseUserTurnStartStrategy):
    def __init__(self, talk_over_s=TALK_OVER_S, said=lambda: (), **kwargs):
        super().__init__(**kwargs)
        self.talk_over_s = talk_over_s
        self.said = said  # her latest sentences, so her own "wait" coming back through the echo doesn't stop her
        self._bot_speaking = False
        self._over = None  # seconds of audio heard since a voice started over her, or None

    async def handle_user_turn_started(self):
        self._bot_speaking, self._over = False, None

    async def process_frame(self, frame):
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            over, self._bot_speaking, self._over = self._over, False, None
            if over is not None:  # they started over her last words and are still talking: their turn
                await self.report_user_turn_started()
        elif isinstance(frame, VADUserStartedSpeakingFrame) and not self._bot_speaking:
            await self.report_user_turn_started()
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            self._over = 0.0  # someone over her: stop her if it keeps going
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._over = None
        elif isinstance(frame, InputAudioRawFrame) and self._over is not None:
            self._over += len(frame.audio) / (2 * frame.num_channels * frame.sample_rate)
            if self._over >= self.talk_over_s:
                self._over = None
                await self.report_user_turn_started()
        elif isinstance(frame, TranscriptionFrame) and getattr(frame, 'hollie_barge_in', False) and frame.text.strip():
            # live mode, talking over her: a turn even if her stop reached us first (a second start is ignored)
            await self.report_user_turn_started()
        elif isinstance(frame, TranscriptionFrame) and frame.text.strip() and self._bot_speaking:
            if is_stop(frame.text) or (is_wait(frame.text) and barge_in(frame.text, self.said(), min_units=1)):
                await self.report_user_turn_started()
            else:
                await self.trigger_reset_aggregation()  # TV or chatter over her voice: forget it


class BoostedSilero(SileroVADAnalyzer):
    """Silero hearing the mic boosted (only the detector: speech-to-text keeps the plain audio). Quiet speech from
    across the room scored under Silero's threshold (field 2026-12-12); see tests BoostedSileroTests."""

    def __init__(self, *, gain, **kwargs):
        super().__init__(**kwargs)
        self.gain = gain

    def voice_confidence(self, buffer):
        import numpy as np
        loud = np.clip(np.frombuffer(buffer, np.int16).astype(np.float32) * self.gain, -32768, 32767)
        return super().voice_confidence(loud.astype(np.int16).tobytes())


def turn_aggregator_vad(settings):
    return BoostedSilero(gain=settings.vad_gain, params=vad_params(settings))


def vad_params(settings):
    # Real speech in the room measures 0.11-0.14 on Pipecat's smoothed_volume scale (Silero confidence 0.75-1.00),
    # so Pipecat's default min_volume=0.6 dropped normal-distance speech. Match the old service's Silero threshold 0.5.
    return VADParams(confidence=0.5, stop_secs=settings.vad_stop_s, min_volume=0.0)


# A finished sentence as Whisper punctuates it: final 。？！?! (not "." : English Whisper ends thinking pauses with it)
TEXT_DONE = re.compile(r'[。？！?!]["”’\')）]*\s*$')


class PatientTurnStopStrategy(TurnAnalyzerUserTurnStopStrategy):
    """Allow thinking pauses on long turns without delaying every short question.

    Smart Turn often calls a finished Mandarin question unfinished (then the turn waits its 6 s fallback): when the
    final transcript after the person stopped is a finished sentence, the turn ends after `text_done_s` of silence."""
    def __init__(self, *, min_silence_s=.8, long_silence_s=3, long_after_s=15, text_done_s=1.2, clock=time.monotonic,
                 **kwargs):
        super().__init__(**kwargs)
        self.min_silence_s, self.long_silence_s, self.long_after_s = min_silence_s, long_silence_s, long_after_s
        self.text_done_s = text_done_s
        self.clock = clock
        self._began = None
        self._earliest_stop = 0.0
        self._stopped_at = None
        self._patient_task = None

    @property
    def decision_scheduled(self):
        return self._patient_task is not None and not self._patient_task.done()

    async def _cancel_patient(self):
        task, self._patient_task = self._patient_task, None
        if task is not None and task is not asyncio.current_task():
            await self.task_manager.cancel_task(task)

    async def handle_user_turn_started(self):
        await self._cancel_patient()
        self._began = self.clock()
        await super().handle_user_turn_started()

    async def handle_user_turn_stopped(self):
        await self._cancel_patient()
        self._began = None
        await super().handle_user_turn_stopped()

    async def process_frame(self, frame):
        if isinstance(frame, (VADUserStartedSpeakingFrame, InterruptionFrame, BotStartedSpeakingFrame)):
            await self._cancel_patient()
            if isinstance(frame, VADUserStartedSpeakingFrame) and self._began is None:
                self._began = self.clock()
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            elapsed = self.clock() - self._began if self._began is not None else 0
            minimum = self.long_silence_s if elapsed >= self.long_after_s else self.min_silence_s
            self._earliest_stop = self.clock() + max(0, minimum - frame.stop_secs)
            self._stopped_at = self.clock() - frame.stop_secs
        elif (isinstance(frame, TranscriptionFrame) and getattr(frame, 'hollie_barge_in', False)
              and not self._vad_user_speaking):
            # Live mode: Whisper's text of speech over her arrives after the speech ended, and starts the turn. That
            # start cleared the speech-ended state, so the turn would wait for an end that already passed (30 s).
            self._vad_stopped = self._turn_complete = True
            self._stopped_at = self._earliest_stop = self.clock()
        await super().process_frame(frame)

    async def _handle_transcription(self, frame):
        await super()._handle_transcription(frame)
        if (self._vad_stopped and not self._vad_user_speaking and not self._turn_complete and frame.finalized
                and self._stopped_at is not None and TEXT_DONE.search(frame.text or '')):
            self._turn_complete = True
            self._earliest_stop = max(self._earliest_stop, self._stopped_at + self.text_done_s)
            await self._maybe_report_user_turn_stopped()

    async def report_user_turn_stopped(self, **kwargs):
        if self._vad_user_speaking:
            return
        delay = self._earliest_stop - self.clock()
        if delay <= 0:
            await super().report_user_turn_stopped(**kwargs)
        elif not self.decision_scheduled:
            async def finish():
                try:
                    await asyncio.sleep(delay)
                    if not self._vad_user_speaking:
                        await super(PatientTurnStopStrategy, self).report_user_turn_stopped(**kwargs)
                finally:
                    if self._patient_task is asyncio.current_task():
                        self._patient_task = None
            self._patient_task = self.task_manager.create_task(finish(), f'{self}::patient-stop')

    async def cleanup(self):
        await self._cancel_patient()
        await super().cleanup()


def turn_strategies(settings, said=lambda: ()):
    analyzer = LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=settings.turn_fallback_s))
    return UserTurnStrategies(start=[StopWordStartStrategy(said=said)],
                              stop=[PatientTurnStopStrategy(turn_analyzer=analyzer, min_silence_s=settings.turn_min_silence_s,
                                                            long_silence_s=settings.turn_long_silence_s,
                                                            long_after_s=settings.turn_long_after_s,
                                                            text_done_s=getattr(settings, 'turn_text_done_s', 1.2))])


def user_aggregator_params(settings, said=lambda: ()):
    """Keep a turn open while local Whisper finishes; finalized text still releases immediately."""
    from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregatorParams
    # empty_user_turn=None: a turn with no words never makes her ask "could you repeat that?" (Pipecat's default for
    # a turn that interrupted her): someone who stopped her with a cough or "okay" wanted her to stop.
    return LLMUserAggregatorParams(vad_analyzer=turn_aggregator_vad(settings),
                                   user_turn_strategies=turn_strategies(settings, said), empty_user_turn=None,
                                   user_turn_stop_timeout=settings.stt_wait_s + 1.0)
