"""The speed line's "speech ended" time comes from Pipecat's own speech detector, deep in the user aggregator.
Unit tests hand AnswerLog a made-up VADUserStoppedSpeakingFrame; this one plays a recorded question through the
real aggregator and detector, so a Pipecat upgrade that stops passing the frame on (or drops its stop_secs) fails
here instead of quietly turning the scorecard back to model-only timing."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock
import wave

from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.frames.frames import (BotStartedSpeakingFrame, InputAudioRawFrame, STTMetadataFrame,
                                   VADUserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.tests.utils import SleepFrame, run_test

from hollie_assistant.service_config import ServiceSettings
from hollie_pipecat.settings import PipecatSettings
from hollie_pipecat.turnlog import AnswerLog, TurnLog
from hollie_pipecat.turns import user_aggregator_params
from test_long_turn import transcript

SAMPLE = Path(__file__).parent.parent/'data/question_16k.wav'
CHUNK = 320  # 20 ms at 16 kHz, as the microphone delivers it


def audio_frames(pcm, rate):
    step = CHUNK*2
    return [InputAudioRawFrame(audio=pcm[i:i+step], sample_rate=rate, num_channels=1)
            for i in range(0, len(pcm) - step + 1, step)]


class SpeechEndReachesTheTurnLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_recorded_question_is_timed_from_the_end_of_speech(self):
        with wave.open(str(SAMPLE)) as w:
            rate, speech = w.getframerate(), w.readframes(w.getnframes())
        silence = bytes(rate*2*2)  # 2 s: well past the detector's stop wait
        settings = PipecatSettings(base=ServiceSettings())
        params = user_aggregator_params(settings)  # Hollie's own detector (boosted Silero) and turn rules
        params.audio_idle_timeout = 0
        params.user_turn_strategies.stop[0].min_silence_s = 0
        params.user_turn_strategies.stop[0].text_done_s = 0
        params.user_turn_strategies.stop[0]._turn_analyzer.analyze_end_of_turn = AsyncMock(
            return_value=(EndOfTurnState.COMPLETE, None))
        agg = LLMContextAggregatorPair(LLMContext(messages=[{'role': 'system', 'content': 'Test'}]),
                                       user_params=params).user()
        path = Path(tempfile.mkdtemp())/'turns.jsonl'
        answers = AnswerLog(TurnLog(path, words=lambda: True), lambda: False)
        seen = []
        real = answers.process_frame

        async def watch(frame, direction):
            if isinstance(frame, VADUserStoppedSpeakingFrame):
                seen.append(frame.stop_secs)
            await real(frame, direction)
        answers.process_frame = watch

        await run_test(Pipeline([agg, answers]), frames_to_send=[
            STTMetadataFrame('fake', 1), *audio_frames(speech + silence, rate),
            transcript('What is the weather tomorrow?'), SleepFrame(sleep=.5),
            BotStartedSpeakingFrame(), SleepFrame(sleep=.1)])

        self.assertTrue(seen, "the detector's speech-ended frame never reached AnswerLog")
        self.assertAlmostEqual(seen[0], settings.vad_stop_s, places=3)  # its silence wait, to subtract
        (line,) = [json.loads(l) for l in path.read_text().splitlines()]
        self.assertEqual(line['text'], 'What is the weather tomorrow?')
        self.assertIn('speech_to_sound_s', line)
        self.assertGreaterEqual(line['speech_to_sound_s'], line['llm_to_sound_s'])


if __name__ == '__main__':
    unittest.main()
