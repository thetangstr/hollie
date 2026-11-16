"""Deterministic first routing for spoken requests. No model involved."""
from dataclasses import dataclass
import re

from .timer import is_timer_request

FILLER = {'you', 'uh', 'um', 'hmm'}
STOP = {'stop', 'cancel', 'never mind', 'nevermind', 'be quiet', 'quiet', 'shut up', 'can you stop talking',
        'please stop', 'stop please', 'quiet please', "that's enough", 'shush'}
NAMES = {'hollie', 'holly'}
STATUS = {'are you there', 'are you awake', 'status'}
CALENDAR = ('calendar', 'schedule', 'agenda', 'plans', 'happening today', 'happening tomorrow')
VISION = ('what do you see', 'what can you see', 'what am i holding', 'look at', "what's this",
          'what is this', 'in front of you', 'how many fingers')


@dataclass(frozen=True)
class Route:
    kind: str
    day_offset: int = 0
    question: str = ''


def normalize(text):
    text = re.sub(r"[^\w\s']", ' ', text.lower())
    return ' '.join(text.split())


def route(text):
    question = text.strip()
    t = normalize(text)
    bare = ' '.join(w for w in t.split() if w not in NAMES)  # "Hollie, are you there?" → "are you there"
    if not t or t in FILLER:
        return Route('empty', question=question)
    if t in STOP or bare in STOP or t.startswith(('stop talking', 'stop it')):
        return Route('stop', question=question)
    if is_timer_request(t):
        return Route('timer', question=question)
    if t in STATUS or bare in STATUS:
        return Route('status', question=question)
    if any(w in t for w in CALENDAR):
        return Route('calendar', 1 if 'tomorrow' in t.split() else 0, question)
    if any(w in t for w in VISION):
        return Route('vision', question=question)
    return Route('general', question=question)
