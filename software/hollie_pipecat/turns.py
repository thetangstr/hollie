"""Turn taking: when Hollie is silent, a turn starts when the VAD hears speech (Pipecat's usual path, so no words
are lost); while she is speaking, only a transcribed stop word starts one (and interrupts her). The end of a turn is decided by Smart Turn v3 on short VAD silences, with a silence fallback.
The wake word interrupts her too, through the wake gate."""
import re

from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, TranscriptionFrame,
                                   VADUserStartedSpeakingFrame)
from pipecat.turns.user_start.base_user_turn_start_strategy import BaseUserTurnStartStrategy
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import TurnAnalyzerUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from hollie_assistant.router import normalize

STOP_WORDS = ('stop', '停', '停下', '别说了', '算了')
_ENGLISH = re.compile(r'\b(' + '|'.join(w for w in STOP_WORDS if w.isascii()) + r')\b')


def is_stop(text):
    """A stop word anywhere: whole words for English, any occurrence for Chinese."""
    t = normalize(text)
    return bool(_ENGLISH.search(t)) or any(w in text for w in STOP_WORDS if not w.isascii())


class StopWordStartStrategy(BaseUserTurnStartStrategy):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._bot_speaking = False

    async def handle_user_turn_started(self):
        self._bot_speaking = False

    async def process_frame(self, frame):
        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self._bot_speaking = False
        elif isinstance(frame, VADUserStartedSpeakingFrame) and not self._bot_speaking:
            await self.report_user_turn_started()
        elif isinstance(frame, TranscriptionFrame) and frame.text.strip() and self._bot_speaking:
            if is_stop(frame.text):
                await self.report_user_turn_started()
            else:
                await self.trigger_reset_aggregation()  # TV or chatter over her voice: forget it


def vad_params(settings):
    # Real speech in the room measures 0.11-0.14 on Pipecat's smoothed_volume scale (Silero confidence 0.75-1.00),
    # so Pipecat's default min_volume=0.6 dropped normal-distance speech. Match the old service's Silero threshold 0.5.
    return VADParams(confidence=0.5, stop_secs=settings.vad_stop_s, min_volume=0.0)


def turn_strategies(settings):
    analyzer = LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=settings.turn_fallback_s))
    return UserTurnStrategies(start=[StopWordStartStrategy()],
                              stop=[TurnAnalyzerUserTurnStopStrategy(turn_analyzer=analyzer)])
