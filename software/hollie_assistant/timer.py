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


# Mandarin (Whisper may write it in Traditional characters): the few characters a timer request uses.
SIMPLIFIED = str.maketrans('鐘個計時設後關還間兩幫鬧讓結數', '钟个计时设后关还间两帮闹让结数')
ZH_DIGITS = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
ZH_NUM = r'\d+(?:\.\d+)?|[零一二两三四五六七八九十百]+'
ZH_DURATION = re.compile(r'(?P<num>' + ZH_NUM + r'|半)(?P<ge>个)?(?P<pre>半)?'
                         r'(?P<unit>小时|钟头|分钟|分(?=半|$|[^\u4e00-\u9fff])|秒钟|秒)(?P<post>半)?')
ZH_UNITS = {'小时': 3600, '钟头': 3600, '分钟': 60, '分': 60, '秒钟': 1, '秒': 1}
_ZH_SPAN = r'(?:' + ZH_NUM + r'|半)个?半?(?:小时|钟头|分钟|秒钟?)'
# 计时/定时 also sit inside ordinary words (估计时间, 确定时间, 设计时): only as a timer word or next to a duration
ZH_TIMER = re.compile(r'计时器|定时器|倒计时|定个时|(?<![估统设会确固一规不])(?:计时|定时)\s*' + _ZH_SPAN
                      + '|' + _ZH_SPAN + r'的?(?:计时|定时)|' + _ZH_SPAN + r'(?:以)?后(?:再)?(?:提醒|叫)我')


def _zh_number(word):
    if re.fullmatch(r'\d+(?:\.\d+)?', word):
        return float(word)
    if word == '半':
        return 0.5
    total, current = 0, 0
    for ch in word:
        if ch == '百':
            total, current = total + (current or 1) * 100, 0
        elif ch == '十':
            total, current = total + (current or 1) * 10, 0
        else:
            current = ZH_DIGITS[ch]
    return total + current


def _zh(text):
    return bool(re.search(r'[\u4e00-\u9fff]', text))


def zh_spoken_duration(seconds):
    seconds = int(round(seconds))
    h, rest = divmod(seconds, 3600)
    m, sec = divmod(rest, 60)
    said = (f'{h}小时' if h else '') + (f'{m}分钟' if m else '') + (f'{sec}秒' if sec else '')
    return said or '0秒'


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
    for m in ZH_DURATION.finditer(text.translate(SIMPLIFIED)):
        n = _zh_number(m.group('num')) + (0.5 if m.group('pre') or m.group('post') else 0)
        total += n * ZH_UNITS[m.group('unit')]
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
            or bool(re.search(r'\b(time is left|time left)\b', t)) or bool(ZH_TIMER.search(t.translate(SIMPLIFIED))))


class Timer:
    def __init__(self, clock=None, path=None, wall=time.time):
        self.path, self.wall = (Path(path) if path else None), wall
        self.ends_at, self.length, self.label, self.lang = None, 0, '', 'en'
        if self.path and self.path.exists():
            try:
                saved = json.loads(self.path.read_text())
                self.ends_at, self.length, self.label = float(saved['ends_at']), int(saved['length']), str(saved['label'])
                self.lang = 'zh' if saved.get('lang') == 'zh' else 'en'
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
        tmp.write_text(json.dumps({'ends_at': self.ends_at, 'length': self.length, 'label': self.label,
                                  'lang': self.lang}))
        os.replace(tmp, self.path)

    def handle(self, text):
        if _zh(text):
            return self._handle_zh(text.translate(SIMPLIFIED))
        t = text.lower()
        seconds = parse_duration(t)
        # "cancel the five minute timer" names the timer, it doesn't set one; "set a timer for 10 minutes to turn
        # off the oven" does (review, 2026-12-15)
        about = seconds is None or not re.search(r'\b(set|start|make|remind|tell me|timer for)\b', t)
        if about and re.search(r'\b(cancel|stop|clear|turn off)\b', t):
            if self.ends_at is None:
                return 'There’s no timer running.'
            self.ends_at = None
            self._save()
            return 'Timer cancelled.'
        if about and re.search(r'\b(how (much|long)|left)\b', t):
            if self.ends_at is None:
                return 'There’s no timer running.'
            return f'{spoken_duration(max(0, self.ends_at - self.wall()))} left.'
        if seconds is None:
            return 'How long should the timer be?'
        replacing = '' if self.ends_at is None else f'Replacing your {_singular(spoken_duration(self.length))} timer. '
        m = re.search(r'\b(?:remind|tell) me\b.*?\bto (.+?)[.!?]?$', text.strip(), flags=re.I)
        self.label, self.lang = (m.group(1).strip() if m else ''), 'en'
        self.length, self.ends_at = seconds, self.wall() + seconds
        self._save()
        if self.label:
            return f'{replacing}Okay, {spoken_duration(seconds)}. I’ll remind you to {self.label}.'
        return f'{replacing}Timer set for {spoken_duration(seconds)}.'

    def _handle_zh(self, t):
        seconds = parse_duration(t)
        about = seconds is None or not re.search(r'设|定|开始|提醒|叫我|计时一下', t)  # "取消五分钟的计时器"
        if about and re.search(r'取消|停止|关掉|不要了|别计', t):
            if self.ends_at is None:
                return '现在没有计时器。'
            self.ends_at = None
            self._save()
            return '计时器取消了。'
        if about and re.search(r'还剩|剩多少|剩下|多久|几分钟', t):
            if self.ends_at is None:
                return '现在没有计时器。'
            return f'还剩{zh_spoken_duration(max(0, self.ends_at - self.wall()))}。'
        if seconds is None:
            return '要计时多久？'
        replacing = '' if self.ends_at is None else f'已替换你的{zh_spoken_duration(self.length)}计时器。'
        m = re.search(r'(?:提醒|叫)我(?:去|要)?(.+?)[。！？.!?]?$', t.strip())
        self.label, self.lang = (m.group(1).strip() if m else ''), 'zh'
        self.length, self.ends_at = seconds, self.wall() + seconds
        self._save()
        if self.label:
            return f'{replacing}好的，{zh_spoken_duration(seconds)}后提醒你{self.label}。'
        return f'{replacing}好的，{zh_spoken_duration(seconds)}计时开始。'

    def due_message(self):
        """The announcement for a timer that has run out (also one that ran out while Hollie was restarting)."""
        if self.ends_at is None or self.wall() < self.ends_at:
            return None
        self.ends_at = None
        self._save()
        if self.lang == 'zh':
            return f'时间到了：{self.label}。' if self.label else f'{zh_spoken_duration(self.length)}计时到了。'
        if self.label:
            return f'Time’s up: {self.label}.'
        return f'Your {_singular(spoken_duration(self.length))} timer is done.'
