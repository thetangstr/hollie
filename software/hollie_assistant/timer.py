"""A kitchen timer Hollie runs herself: no model, no network. One timer at a time."""
import re

UNITS = {'second': 1, 'seconds': 1, 'sec': 1, 'secs': 1, 'minute': 60, 'minutes': 60, 'min': 60, 'mins': 60,
         'hour': 3600, 'hours': 3600}
ONES = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen ' \
       'seventeen eighteen nineteen'.split()
TENS = {'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50, 'sixty': 60}
NUMBER = r"(\d+|an|a|(?:twenty|thirty|forty|fifty|sixty)(?:[ -](?:one|two|three|four|five|six|seven|eight|nine))?|" \
         + '|'.join(sorted(ONES, key=len, reverse=True)) + ')'


def _number(word):
    word = word.replace('-', ' ')
    if word.isdigit():
        return int(word)
    if word in ('a', 'an'):
        return 1
    parts = word.split()
    if parts[0] in TENS:
        return TENS[parts[0]] + (ONES.index(parts[1]) if len(parts) > 1 else 0)
    return ONES.index(word)


def parse_duration(text):
    t = text.lower()
    total = sum(_number(n) * UNITS[u] for n, u in re.findall(NUMBER + r'\s+(' + '|'.join(UNITS) + r')\b', t))
    return total or None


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


def is_timer_request(normalized):
    t = normalized
    return ('timer' in t.split() or bool(re.match(r'(remind me|tell me) in ', t))
            or bool(re.search(r'\b(time is left|time left)\b', t)))


class Timer:
    def __init__(self, clock, on_done):
        self.clock, self.on_done = clock, on_done
        self.ends_at, self.length, self.label = None, 0, ''

    def handle(self, text):
        t = text.lower()
        if re.search(r'\b(cancel|stop|clear|turn off)\b', t):
            if self.ends_at is None:
                return 'There’s no timer running.'
            self.ends_at = None
            return 'Timer cancelled.'
        if re.search(r'\b(how (much|long)|left)\b', t) and parse_duration(t) is None:
            if self.ends_at is None:
                return 'There’s no timer running.'
            return f'{spoken_duration(max(0, self.ends_at - self.clock()))} left.'
        seconds = parse_duration(t)
        if seconds is None:
            return 'How long should the timer be?'
        m = re.search(r'\bto (.+?)[.!?]?$', text.strip(), flags=re.I)
        self.label = m.group(1).strip() if m and not t.startswith('set') else ''
        self.length, self.ends_at = seconds, self.clock() + seconds
        if self.label:
            return f'Okay, {spoken_duration(seconds)}. I’ll remind you to {self.label}.'
        return f'Timer set for {spoken_duration(seconds)}.'

    def check(self):
        if self.ends_at is not None and self.clock() >= self.ends_at:
            self.ends_at = None
            if self.label:
                self.on_done(f'Time’s up: {self.label}.')
            else:
                self.on_done(f'Your {spoken_duration(self.length).replace("minutes", "minute").replace("seconds", "second").replace("hours", "hour")} timer is done.')
