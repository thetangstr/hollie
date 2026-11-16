"""A kitchen timer Hollie runs herself: no model, no network. One timer at a time, kept across restarts."""
import json
import os
from pathlib import Path
import re
import time

UNITS = {'second': 1, 'seconds': 1, 'sec': 1, 'secs': 1, 'minute': 60, 'minutes': 60, 'min': 60, 'mins': 60,
         'hour': 3600, 'hours': 3600}
ONES = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen ' \
       'seventeen eighteen nineteen'.split()
TENS = {'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50, 'sixty': 60, 'seventy': 70, 'eighty': 80, 'ninety': 90}
WORD_NUMBER = (r'(?:' + '|'.join(TENS) + r')(?:[ -](?:' + '|'.join(ONES[1:10]) + r'))?|'
               + '|'.join(sorted(ONES, key=len, reverse=True)))
DURATION = re.compile(
    r'(?<![\w.])(?P<num>\d+(?:\.\d+)?|an?|half|' + WORD_NUMBER + r')'
    r'(?P<pre>\s+and\s+a\s+half)?[\s-]+(?:an?\s+)?(?P<unit>' + '|'.join(UNITS) + r')\b(?P<post>\s+and\s+a\s+half)?')


def _number(word):
    word = word.replace('-', ' ')
    if re.fullmatch(r'\d+(?:\.\d+)?', word):
        return float(word)
    if word in ('a', 'an'):
        return 1
    if word == 'half':
        return 0.5
    parts = word.split()
    if parts[0] in TENS:
        return TENS[parts[0]] + (ONES.index(parts[1]) if len(parts) > 1 else 0)
    return ONES.index(word)


def parse_duration(text):
    total = 0.0
    for m in DURATION.finditer(text.lower()):
        n = _number(m.group('num')) + (0.5 if m.group('pre') or m.group('post') else 0)
        total += n * UNITS[m.group('unit')]
    return int(round(total)) or None


def spoken_duration(seconds):
    seconds = int(round(seconds))
    parts = []
    for name, size in (('hour', 3600), ('minute', 60), ('second', 1)):
        n, seconds = divmod(seconds, size)
        if n:
            parts.append(f'{n} {name}' + ('s' if n != 1 else ''))
    if not parts:
        return '0 seconds'
    return parts[0] if len(parts) == 1 else ', '.join(parts[:-1]) + ' and ' + parts[-1]


def _singular(spoken):
    return spoken.replace('hours', 'hour').replace('minutes', 'minute').replace('seconds', 'second')


def is_timer_request(normalized):
    t = normalized
    return ('timer' in t.split() or bool(re.match(r'(remind me|tell me) in ', t))
            or bool(re.search(r'\b(time is left|time left)\b', t)))


class Timer:
    def __init__(self, clock=None, path=None, wall=time.time):
        self.path, self.wall = (Path(path) if path else None), wall
        self.ends_at, self.length, self.label = None, 0, ''
        if self.path and self.path.exists():
            try:
                saved = json.loads(self.path.read_text())
                self.ends_at, self.length, self.label = float(saved['ends_at']), int(saved['length']), str(saved['label'])
            except (ValueError, KeyError, TypeError, OSError):
                self.path.unlink(missing_ok=True)

    def _save(self):
        if not self.path:
            return
        if self.ends_at is None:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps({'ends_at': self.ends_at, 'length': self.length, 'label': self.label}))
        os.replace(tmp, self.path)

    def handle(self, text):
        t = text.lower()
        seconds = parse_duration(t)
        if seconds is None and re.search(r'\b(cancel|stop|clear|turn off)\b', t):
            if self.ends_at is None:
                return 'There’s no timer running.'
            self.ends_at = None
            self._save()
            return 'Timer cancelled.'
        if seconds is None and re.search(r'\b(how (much|long)|left)\b', t):
            if self.ends_at is None:
                return 'There’s no timer running.'
            return f'{spoken_duration(max(0, self.ends_at - self.wall()))} left.'
        if seconds is None:
            return 'How long should the timer be?'
        replacing = '' if self.ends_at is None else f'Replacing your {_singular(spoken_duration(self.length))} timer. '
        m = re.search(r'\b(?:remind|tell) me\b.*?\bto (.+?)[.!?]?$', text.strip(), flags=re.I)
        self.label = m.group(1).strip() if m else ''
        self.length, self.ends_at = seconds, self.wall() + seconds
        self._save()
        if self.label:
            return f'{replacing}Okay, {spoken_duration(seconds)}. I’ll remind you to {self.label}.'
        return f'{replacing}Timer set for {spoken_duration(seconds)}.'

    def due_message(self):
        """The announcement for a timer that has run out (also one that ran out while Hollie was restarting)."""
        if self.ends_at is None or self.wall() < self.ends_at:
            return None
        self.ends_at = None
        self._save()
        if self.label:
            return f'Time’s up: {self.label}.'
        return f'Your {_singular(spoken_duration(self.length))} timer is done.'
