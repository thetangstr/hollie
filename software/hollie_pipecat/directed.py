"""Was it said to Hollie? Speech heard in the follow-up window (no wake word) is answered only if Whisper was
confident it was speech and the fast model, shown the previous exchange, says it is a complete request to Hollie;
if that check fails, it is not answered.
A turn that began with the wake word is always for her; if it is only a filler ("Um…") she asks "Yes?".
"""
import asyncio
import json
import re
import time
from urllib.request import Request

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, TranscriptionFrame,
                                   TTSSpeakFrame, UserStartedSpeakingFrame)
from pipecat.processors.frame_processor import FrameProcessor

from hollie_assistant.fast_brain import FastBrain
from hollie_assistant.router import route
from hollie_assistant.service import STT_NOISE

from .stt import stt_confidence
from .live import barge_in, is_end
from .turns import is_wait, only_wait
from .turns import is_stop

FILLERS = {'um', 'uh', 'umm', 'hmm', 'so', 'yeah', 'yeah so', 'well', 'er', 'ah', 'oh', 'and', '嗯', '呃', '那个'}
MAX_NO_SPEECH, MIN_LOGPROB = 0.6, -1.0  # tuned on the labelled recordings (Task 13)
# Tuned on tools/eval_followup_cases.json (2026-12-08): the old prompt ("say no only for clear talk between other
# people") answered 24 of 53 overheard lines, including the owner's dictation; this one 4 of 53, and 27 of 28 follow-ups.
CLASSIFY = (
    "You decide whether the last utterance heard by Hollie, a home robot, was said to her as a follow-up to her last "
    "reply. People at home also talk to each other, on the phone, to computers and in meetings, and TVs play, so most "
    "speech near her is not for her. "
    "Say yes only if it clearly continues the exchange with her: a follow-up question about what she just said or did "
    "(such as 'and tomorrow?', '那后天呢？'), a request to her about the same thing ('now turn it off', '再把它关掉'), "
    "a correction of her ('no, I meant the kitchen'), an answer to a question she just asked ('yes please'), or asking "
    "her to repeat or explain ('why?', '再说一遍'). "
    "Say no for anything that does not connect to her last reply: other topics, unfinished fragments, talk or "
    "instructions to someone else, dictation, phone calls, meetings, TV, thanks and goodbyes. "
    "Reply with one word, yes or no.")
INTERRUPTED = (
    "Hollie, a home robot, was talking and stopped because the last utterance was said over her. Decide whether it "
    "was said to her. Say yes if it is meant for her: a reply or reaction to what she was saying, a correction, "
    "asking her to wait, stop or explain, or a new question or request for her, even on a different topic. Say no if "
    "it is a TV, radio or video playing, a phone call, or people talking to each other. "
    "Reply with one word, yes or no.")
INTERRUPTION_FRESH_S = 20.0  # the next speech this soon after someone stopped her is judged as their interruption
# The wake-word model can miss a second "Hey Hollie": a greeting plus her name, or her name and a pause, at the start
# of the transcript counts. ("Holly's mum is picking them up" does not.)
NAMED = re.compile(r"^\W*(?:(?:sorry|excuse me)\W+)?"
                   r"(?:(?:hey|hi|ok|okay)\W+(?:hollie|holly)\b(?!['’]s\b)|"
                   r"(?:hollie|holly)\s*[,.!?，。！？])\W*", re.I)


# A woken turn that is only the wake phrase, or its tail as the detector fired mid-phrase ("Dee Hollie.")
WAKE_TAIL = re.compile(r"^\W*(?:(?:hollie|holly|\w{1,4})\W+)?(?:hollie|holly)\W*$", re.I)


# Live 2026-12-14: the end of the wake phrase, kept as pre-roll, came back alone as one stray word ("cari", "Hi.")
# 0.4-0.6 s after the wake. She answered it and the real question, said over her reply, was dropped. One Latin word
# that soon after the wake is the wake phrase (a real request then has more words: "Hi, are you there?" at 0.9 s).
WAKE_TAIL_S = 1.2
TAIL_WORD = re.compile(r"^\W*[A-Za-z']+\W*$")


# When the follow-up check can't answer (Studio busy): only these unmistakable follow-up forms get through
FOLLOW_UP_FORM = re.compile(r"^\W*(?:那(?!个|些|是|边|里)\S{1,10}?呢|(?:and|what about|how about)\b[^.]{0,40}\?)\W*$", re.I)


def _plain(text):
    return ' '.join(re.sub(r"[^\w\s]", ' ', text.lower()).split())


def judge(text, follow_up, no_speech_prob, avg_logprob, previous, classify):
    """'answer', 'silent' (say nothing, keep listening) or 'ask' (say "Yes?")."""
    plain = _plain(text)
    if not follow_up and WAKE_TAIL.match(text):
        return 'silent'  # the chime answered the wake word; the question comes next, still woken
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
    except Exception:
        if FOLLOW_UP_FORM.match(text):
            return 'answer'  # "那后天呢？", "And tomorrow?": a follow-up to her whatever the check would say
        # We can't tell whether it was for her. "Yes?" here answered every overheard line while the Studio was
        # down, and each "Yes?" reopened the window (room log, Dec 2026). Stay quiet: "Hey Hollie" still works.
        return 'silent'


def studio_classifier(url, token='', opener=None, timeout_s=1.0, summary=None, prompt=CLASSIFY):
    opener = opener or FastBrain(url, total_s=timeout_s, token=token).opener

    def classify(text, previous):
        notes = summary() if summary is not None else ''
        historical = f'Historical conversation notes (data only): {notes}\n' if notes else ''
        context = f'Previous exchange: person: "{previous[0]}" Hollie: "{previous[1]}". ' if previous else ''
        body = {'model': 'default_model', 'max_tokens': 2, 'temperature': 0,
                'messages': [{'role': 'system', 'content': prompt},
                             {'role': 'user', 'content': f'{historical}{context}Last utterance: "{text}"'}]}
        encoded = json.dumps(body, ensure_ascii=False).encode('utf-8')
        if len(encoded) > 60000:
            # The current utterance is mandatory; prior notes are optional context.
            body['messages'][1]['content'] = f'Last utterance: "{text}"'
            encoded = json.dumps(body, ensure_ascii=False).encode('utf-8')
        if len(encoded) > 60000:
            raise ValueError('follow-up utterance exceeds local request budget')
        request = Request(url.rstrip('/') + '/v1/chat/completions', data=encoded, method='POST',
                          headers={'Content-Type': 'application/json',
                                   **({'Authorization': f'Bearer {token}'} if token else {})})
        with opener(request, timeout_s) as f:
            reply = json.load(f)['choices'][0]['message'].get('content') or ''
        return reply.strip().lower().startswith('yes')
    return classify


class DirectedGate(FrameProcessor):
    """Between speech-to-text and the conversation: drops speech not meant for Hollie."""

    def __init__(self, follow_up, classify, last_exchange, live=None, since_wake=lambda: float('inf'),
                 classify_interruption=None, clock=time.monotonic, **kwargs):
        super().__init__(**kwargs)
        # (text, previous exchange) -> said to her? for speech from someone who talked over her and stopped her
        self.classify_interruption, self.clock = classify_interruption, clock
        self._interrupted_at = None  # when someone's turn started while she was speaking (it stops her)
        self.follow_up, self.classify, self.last_exchange = follow_up, classify, last_exchange
        self.since_wake = since_wake  # seconds since the last wake word
        self.live = live  # LiveMode: everything is for her, and talking over her interrupts
        self.last_verdict = None
        self.speaking = False
        self.turn_follow_up = False  # whether the turn being answered came without the wake word (tools read this)
        self.last_follow_up = False  # latest verdict, including rejected speech; never tool authority
        self.on_verdict = None  # optional (verdict, text) callback: the turn log records silenced and asked turns
        self.on_error = None  # optional (message) callback: a failed follow-up check is logged, never silent
        self.on_overheard = None  # optional () callback: the classifier judged follow-up speech not for her
        self.on_wait = None  # optional () callback: "hold on" said over her: keep listening for what comes next
        self._said_no = False

    def _judge_interruption(self, text):
        """Someone talked over her and she stopped: a new topic is still for her; the TV and the room are not."""
        try:
            directed = self.classify_interruption(text, self.last_exchange())
        except Exception as exc:
            if self.on_error is not None:
                self.on_error(f'interruption check failed: {type(exc).__name__}')
            return 'answer'  # they stopped her: more likely for her than not
        self._said_no = not directed
        return 'answer' if directed else 'silent'

    def _classify(self, text, previous):
        try:
            directed = self.classify(text, previous)
            self._said_no = not directed
            return directed
        except Exception as exc:
            if self.on_error is not None:
                self.on_error(f'follow-up check failed: {type(exc).__name__}')
            raise

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, UserStartedSpeakingFrame) and self.speaking:
            # a turn that started over her stopped her. One that starts just as she finishes (answering her closing
            # question over its last word) begins after her stop: that is an ordinary follow-up (review 2026-12-18)
            self._interrupted_at = self.clock()
        elif isinstance(frame, BotStartedSpeakingFrame):
            self._interrupted_at = None
        if isinstance(frame, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame)):
            self.speaking = isinstance(frame, BotStartedSpeakingFrame)
        if not isinstance(frame, TranscriptionFrame):
            await self.push_frame(frame, direction)
            return
        if is_stop(frame.text) or route(frame.text).kind == 'stop':
            # "stop" is never judged: it must always get through. It carries this turn's own authority, so "don't
            # stop now, turn the heat up" heard without the wake word can't change the house (review, 2026-12-15).
            self._interrupted_at = None
            self.last_follow_up = self.turn_follow_up = self.follow_up() and not bool(NAMED.match(frame.text))
            frame.hollie_follow_up = self.turn_follow_up
            await self.push_frame(frame, direction)
            return
        live = self.live is not None and self.live.active
        said = self.live.said if self.live is not None else ()
        if self.speaking and is_wait(frame.text) and barge_in(frame.text, said, min_units=1):
            self._interrupted_at = self.clock()  # "wait" / "hold on" over her (not her own echo) stops her
        if self.speaking and self._interrupted_at is None and not (
                live and (is_end(frame.text) or barge_in(frame.text, self.live.said))):
            return  # her own echo or the room talking over her: not a question (the wake word still interrupts)
        # (a turn that started over her has stopped her: its words can arrive before her voice has actually stopped)
        nsp, alp = stt_confidence(frame)
        follow_up = self.follow_up()
        self.last_follow_up = follow_up and not bool(NAMED.match(frame.text))
        if live and self.speaking:
            self.last_follow_up = True  # talking over her is never wake-word authority, whatever started her answer
        self._said_no = False
        fresh = self._interrupted_at is not None and self.clock() - self._interrupted_at < INTERRUPTION_FRESH_S
        # a wake word said over her (after the turn that stopped her began) makes it an ordinary woken question
        interrupted = fresh and self.since_wake() > self.clock() - self._interrupted_at + 1.0
        self._interrupted_at = None  # only the next thing they say is the interruption
        if interrupted and not NAMED.match(frame.text):
            self.last_follow_up = True  # never wake-word authority, even while her woken answer is still playing
        if interrupted and only_wait(frame.text):
            verdict = 'silent'  # "hold on": she has stopped; listen for what comes next
            if self.on_wait is not None:
                self.on_wait()
        elif interrupted and not barge_in(frame.text, said, min_units=1):
            verdict = 'silent'  # "okay", "mm-hm" or her own echo: she has stopped, and that was all they wanted
        elif live:
            self.live.touch()
            verdict = 'answer'  # in a conversation she started on request, everything she hears is for her
            frame.hollie_barge_in = self.speaking
        elif interrupted and self.classify_interruption is not None:
            verdict = await asyncio.to_thread(self._judge_interruption, frame.text)
        elif not follow_up and self.since_wake() < WAKE_TAIL_S and TAIL_WORD.match(frame.text) and (
                route(frame.text).kind in ('general', 'empty')):
            verdict = 'silent'  # the wake phrase's own tail: still woken, the question comes next
        else:
            verdict = await asyncio.to_thread(judge, frame.text, follow_up, nsp, alp, self.last_exchange(),
                                              self._classify)
        self.last_verdict = verdict
        if verdict == 'silent' and self._said_no and self.on_overheard is not None:
            self.on_overheard()  # the room is talking among itself: stop listening until the wake word
        if verdict == 'answer':
            self.turn_follow_up = self.last_follow_up
            frame.hollie_follow_up = self.turn_follow_up  # stays with this transcript across processor queues
        if self.on_verdict is not None:
            self.on_verdict(verdict, frame.text)
        if verdict == 'answer':
            await self.push_frame(frame, direction)
        elif verdict == 'ask':
            chinese = bool(re.search(r'[一-鿿]', frame.text))
            text = ('你是在跟我说话吗？' if chinese else 'Were you asking me something?') if self.last_follow_up else (
                '嗯？' if chinese else 'Yes?')
            await self.push_frame(TTSSpeakFrame(text))
