"""Was it said to Hollie? Speech heard in the follow-up window (no wake word) is answered only if Whisper was
confident it was speech and the fast model, shown the previous exchange, says it is a complete request to Hollie.
A turn that began with the wake word is always for her; if it is only a filler ("Um…") she asks "Yes?".
"""
import asyncio
import json
import re
from urllib.request import Request

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, TranscriptionFrame,
                                   TTSSpeakFrame)
from pipecat.processors.frame_processor import FrameProcessor

from hollie_assistant.fast_brain import FastBrain
from hollie_assistant.router import route
from hollie_assistant.service import STT_NOISE

from .stt import stt_confidence
from .turns import is_stop

FILLERS = {'um', 'uh', 'umm', 'hmm', 'so', 'yeah', 'yeah so', 'well', 'er', 'ah', 'oh', 'and', '嗯', '呃', '那个'}
MAX_NO_SPEECH, MIN_LOGPROB = 0.6, -1.0  # tuned on the labelled recordings (Task 13)
CLASSIFY = ("You decide whether speech heard by Hollie, a home robot, was said to her. Reply with one word, yes or no. "
            "Say yes only if the last utterance is a complete question or request for Hollie (a follow-up to the "
            "previous exchange counts). Say no for talk between people, TV or radio, thanks, goodbyes, fragments.")
# The wake-word model can miss a second "Hey Hollie": a greeting plus her name, or her name and a pause, at the start
# of the transcript counts. ("Holly's mum is picking them up" does not.)
NAMED = re.compile(r"^\W*(?:(?:hey|hi|ok|okay)\W+(?:hollie|holly)\b|(?:hollie|holly)\s*[,.!?，。！？])\W*", re.I)


def _plain(text):
    return ' '.join(re.sub(r"[^\w\s]", ' ', text.lower()).split())


def judge(text, follow_up, no_speech_prob, avg_logprob, previous, classify):
    """'answer', 'silent' (say nothing, keep listening) or 'ask' (say "Yes?")."""
    plain = _plain(text)
    if follow_up and NAMED.match(text):  # called by name: as good as the wake word
        plain, follow_up = _plain(NAMED.sub('', text, 1)), False
    if not follow_up:
        return 'ask' if not plain or plain in FILLERS else 'answer'
    if not plain or plain in STT_NOISE or plain in FILLERS:
        return 'silent'
    if (no_speech_prob is not None and no_speech_prob > MAX_NO_SPEECH) or (
            avg_logprob is not None and avg_logprob < MIN_LOGPROB):
        return 'silent'
    try:
        return 'answer' if classify(text, previous) else 'silent'
    except Exception:  # Studio slow or down: overheard speech stays unanswered
        return 'silent'


def studio_classifier(url, token='', opener=None, timeout_s=1.0):
    opener = opener or FastBrain(url, total_s=timeout_s, token=token).opener

    def classify(text, previous):
        context = f'Previous exchange: person: "{previous[0]}" Hollie: "{previous[1]}". ' if previous else ''
        body = {'model': 'default_model', 'max_tokens': 2, 'temperature': 0,
                'messages': [{'role': 'system', 'content': CLASSIFY},
                             {'role': 'user', 'content': f'{context}Last utterance: "{text}"'}]}
        request = Request(url.rstrip('/') + '/v1/chat/completions', data=json.dumps(body).encode(), method='POST',
                          headers={'Content-Type': 'application/json',
                                   **({'Authorization': f'Bearer {token}'} if token else {})})
        with opener(request, timeout_s) as f:
            reply = json.load(f)['choices'][0]['message'].get('content') or ''
        return reply.strip().lower().startswith('yes')
    return classify


class DirectedGate(FrameProcessor):
    """Between speech-to-text and the conversation: drops speech not meant for Hollie."""

    def __init__(self, follow_up, classify, last_exchange, **kwargs):
        super().__init__(**kwargs)
        self.follow_up, self.classify, self.last_exchange = follow_up, classify, last_exchange
        self.last_verdict = None
        self.speaking = False
        self.turn_follow_up = False  # whether the turn being answered came without the wake word (tools read this)
        self.on_verdict = None  # optional (verdict, text) callback: the turn log records silenced and asked turns

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame)):
            self.speaking = isinstance(frame, BotStartedSpeakingFrame)
        if not isinstance(frame, TranscriptionFrame):
            await self.push_frame(frame, direction)
            return
        if is_stop(frame.text) or route(frame.text).kind == 'stop':
            await self.push_frame(frame, direction)  # "stop" is never judged: it must always get through
            return
        if self.speaking:
            return  # her own echo or the room talking over her: not a question (the wake word still interrupts)
        nsp, alp = stt_confidence(frame)
        follow_up = self.follow_up()
        verdict = await asyncio.to_thread(judge, frame.text, follow_up, nsp, alp, self.last_exchange(), self.classify)
        self.last_verdict = verdict
        if self.on_verdict is not None:
            self.on_verdict(verdict, frame.text)
        if verdict == 'answer':
            self.turn_follow_up = follow_up
            await self.push_frame(frame, direction)
        elif verdict == 'ask':
            await self.push_frame(TTSSpeakFrame('嗯？' if re.search(r'[一-鿿]', frame.text) else 'Yes?'))
