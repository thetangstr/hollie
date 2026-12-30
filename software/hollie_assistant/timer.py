"""A kitchen timer Hollie runs herself: no model, no network. One timer at a time, kept across restarts."""
from datetime import datetime, timedelta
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
ZH_TIMER = re.compile(r'计时器|定时器|倒计时|定个时|闹钟|(?<![估统设会确固一规不])(?:计时|定时)\s*' + _ZH_SPAN
                      + '|' + _ZH_SPAN + r'的?(?:计时|定时)|' + _ZH_SPAN + r'(?:以)?后(?:再)?(?:提醒|叫)我'
                      + r'|(?:今[天晚]|明[天早晚]|早上|上午|中午|下午|晚上)?\s*(?:\d{1,2}|[零一二两三四五六七八九十]{1,3})点(?:半|\d{1,2}分?)?(?:提醒|叫)我')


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


_CLOCK_EN = re.compile(r'\b(?:at|for)\s+(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\b', re.I)
_CLOCK_ZH = re.compile(
    r'(明天)?(早上|上午|中午|下午|晚上)?\s*(\d{1,2}|[零一二两三四五六七八九十]{1,3})点(半|(\d{1,2})分?)?'
)
_NAMED_TIMER_EN = re.compile(
    r'\b(?:set|start|make|add)\s+(?:an?\s+)?([a-z][a-z0-9 ]{0,24}?)\s+timer\b', re.I
)
_NAMED_CANCEL_EN = re.compile(r'\b(?:cancel|stop|clear|turn off)\s+(?:the\s+)?([a-z][a-z0-9 ]{0,24}?)\s+timer\b', re.I)
_NAMED_LEFT_EN = re.compile(r'\b(?:left|remaining)\s+on\s+(?:the\s+)?([a-z][a-z0-9 ]{0,24}?)\s+timer\b', re.I)
_IGNORE_NAMES = {'a', 'an', 'the', 'my', 'new', 'another', 'kitchen', 'countdown', 'minute', 'minutes', 'hour',
                 'hours', 'second', 'seconds', 'all'}


def _parse_clock_target(text, now_ts):
    """Parse a wall-clock time ('at 7 pm', '晚上7点半') into (target_ts, spoken_time) or (None, '')."""
    now = datetime.fromtimestamp(now_ts)
    if _zh(text):
        t = text.translate(SIMPLIFIED)
        m = _CLOCK_ZH.search(t)
        if not m:
            return None, ''
        tomorrow, period, h_raw, min_part, min_digits = m.groups()
        hour = int(_zh_number(h_raw))
        minute = 30 if min_part == '半' else (int(min_digits) if min_digits else 0)
        if period in ('下午', '晚上') and 1 <= hour < 12:
            hour += 12
        elif period == '中午' and 1 <= hour < 11:
            hour += 12
        elif period in ('早上', '上午') and hour == 12:
            hour = 0
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None, ''
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if tomorrow or target <= now:
            target += timedelta(days=1)
        spoken = f'{hour}点{minute:02d}分' if minute else f'{hour}点'
        return target.timestamp(), spoken

    m = _CLOCK_EN.search(text)
    if not m:
        return None, ''
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    ampm = (m.group(3) or '').replace('.', '').lower()
    if ampm == 'pm' and 1 <= hour < 12:
        hour += 12
    elif ampm == 'am' and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None, ''
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        if not ampm and hour < 12 and target + timedelta(hours=12) > now:
            target += timedelta(hours=12)
        else:
            target += timedelta(days=1)
    h12 = target.hour % 12 or 12
    suffix = 'AM' if target.hour < 12 else 'PM'
    spoken = f'{h12}:{target.minute:02d} {suffix}' if target.minute else f'{h12} {suffix}'
    return target.timestamp(), spoken


def _is_timer_name(cand):
    cand = (cand or '').strip().lower()
    if not cand or cand in _IGNORE_NAMES:
        return False
    return not re.search(r'\b(second|seconds|sec|minute|minutes|min|hour|hours)\b', cand)


def _extract_timer_name(text):
    m = _NAMED_TIMER_EN.search(text)
    if not m:
        return ''
    cand = m.group(1).strip().lower()
    return cand if _is_timer_name(cand) else ''


def is_timer_request(normalized):
    t = normalized
    words = t.split()
    return ('timer' in words or 'timers' in words
            or bool(re.match(r'(remind me|tell me) (in|at) ', t))
            or bool(re.search(r'\b(remind me at|set an? alarm)\b', t))
            or bool(re.search(r'\b(time is left|time left)\b', t))
            or bool(ZH_TIMER.search(t.translate(SIMPLIFIED))))


class Timer:
    def __init__(self, clock=None, path=None, wall=time.time):
        self.path, self.wall = (Path(path) if path else None), wall
        self.items = []  # list of dicts: {ends_at, length, label, name, lang, kind}
        if self.path and self.path.exists():
            try:
                saved = json.loads(self.path.read_text())
                if isinstance(saved, dict) and 'timers' in saved:
                    for it in saved['timers']:
                        self.items.append({
                            'ends_at': float(it['ends_at']),
                            'length': int(it.get('length', 0)),
                            'label': str(it.get('label', '')),
                            'name': str(it.get('name', '')),
                            'lang': 'zh' if it.get('lang') == 'zh' else 'en',
                            'kind': str(it.get('kind', 'timer')),
                        })
                elif isinstance(saved, dict) and 'ends_at' in saved:
                    self.items.append({
                        'ends_at': float(saved['ends_at']),
                        'length': int(saved['length']),
                        'label': str(saved['label']),
                        'name': '',
                        'lang': 'zh' if saved.get('lang') == 'zh' else 'en',
                        'kind': 'timer',
                    })
            except (ValueError, KeyError, TypeError, OSError):
                self.path.unlink(missing_ok=True)

    @property
    def ends_at(self):
        return self.items[0]['ends_at'] if self.items else None

    @property
    def length(self):
        return self.items[0]['length'] if self.items else 0

    @property
    def label(self):
        return self.items[0]['label'] if self.items else ''

    @property
    def lang(self):
        return self.items[0]['lang'] if self.items else 'en'

    def _save(self):
        if not self.path:
            return
        if not self.items:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps({'timers': self.items}))
        os.replace(tmp, self.path)

    def _find_by_name(self, name):
        key = (name or '').strip().lower()
        for i, it in enumerate(self.items):
            if it['name'] and it['name'].lower() == key:
                return i
        return None

    def summary(self, lang='en'):
        """Short summary of active timers/reminders for daily briefings."""
        if not self.items:
            return ''
        now = self.wall()
        parts = []
        for it in sorted(self.items, key=lambda x: x['ends_at']):
            rem = max(0, it['ends_at'] - now)
            tag = it['name'] or it['label']
            if lang == 'zh':
                parts.append(f'{tag}还有{zh_spoken_duration(rem)}' if tag else f'计时器还有{zh_spoken_duration(rem)}')
            else:
                parts.append(f'{tag} in {spoken_duration(rem)}' if tag else f'timer with {spoken_duration(rem)} left')
        return ('当前提醒：' + '，'.join(parts) + '。') if lang == 'zh' else ('Active timers: ' + ', '.join(parts) + '.')

    def handle(self, text):
        if _zh(text):
            return self._handle_zh(text.translate(SIMPLIFIED))
        t = text.lower()
        seconds = parse_duration(t)
        is_clock_cmd = bool(re.search(r'\b(remind me at|set an? alarm)\b', t))
        # "cancel the five minute timer" names the timer, it doesn't set one; "set a timer for 10 minutes to turn
        # off the oven" does (review, 2026-12-15)
        about = (seconds is None and not is_clock_cmd) or not re.search(r'\b(set|start|make|add|remind|tell me|timer for)\b', t)
        if about and re.search(r'\b(cancel|stop|clear|turn off)\b', t):
            if not self.items:
                return 'There’s no timer running.'
            if re.search(r'\ball\b', t):
                self.items.clear()
                self._save()
                return 'All timers cancelled.'
            nm = _NAMED_CANCEL_EN.search(t)
            if nm and _is_timer_name(nm.group(1)):
                idx = self._find_by_name(nm.group(1))
                if idx is None:
                    return f"I couldn't find a {nm.group(1).strip()} timer."
                removed = self.items.pop(idx)
                self._save()
                return f"Cancelled the {removed['name']} timer."
            self.items.pop(0)
            self._save()
            return 'Timer cancelled.'
        if about and (re.search(r'\b(how (much|long)|left|remaining)\b', t)
                      or re.search(r'\b(what|which|list|any)\b.*\b(timers?|alarms?|reminders?)\b', t)):
            if not self.items:
                return 'There’s no timer running.'
            nm = _NAMED_LEFT_EN.search(t)
            if nm and _is_timer_name(nm.group(1)):
                idx = self._find_by_name(nm.group(1))
                if idx is None:
                    return f"There's no {nm.group(1).strip()} timer running."
                it = self.items[idx]
                return f"{spoken_duration(max(0, it['ends_at'] - self.wall()))} left on the {it['name']} timer."
            if len(self.items) == 1:
                it = self.items[0]
                rem = spoken_duration(max(0, it['ends_at'] - self.wall()))
                return f"{rem} left on the {it['name']} timer." if it['name'] else f'{rem} left.'
            parts = []
            for it in sorted(self.items, key=lambda x: x['ends_at']):
                rem = spoken_duration(max(0, it['ends_at'] - self.wall()))
                tag = it['name'] or it['label'] or f"{_singular(spoken_duration(it['length']))} timer"
                parts.append(f'{tag}: {rem} left')
            return '. '.join(parts) + '.'

        # Wall-clock reminder or alarm ("remind me at 7 PM to take out the trash", "set an alarm for 6:30 AM")
        if seconds is None and is_clock_cmd:
            target_ts, spoken_t = _parse_clock_target(text, self.wall())
            if target_ts is None:
                return 'What time should I set that for?'
            m = re.search(r'\bto (.+?)[.!?]?$', text.strip(), flags=re.I)
            label = m.group(1).strip() if m else ''
            length = max(1, int(round(target_ts - self.wall())))
            self.items.append({'ends_at': target_ts, 'length': length, 'label': label, 'name': '',
                               'lang': 'en', 'kind': 'alarm'})
            self._save()
            if label:
                return f'Okay, I’ll remind you at {spoken_t} to {label}.'
            return f'Alarm set for {spoken_t}.'

        if seconds is None:
            return 'How long should the timer be?'
        name = _extract_timer_name(text)
        m = re.search(r'\b(?:remind|tell) me\b.*?\bto (.+?)[.!?]?$', text.strip(), flags=re.I)
        label = m.group(1).strip() if m else ''
        new_item = {'ends_at': self.wall() + seconds, 'length': seconds, 'label': label,
                    'name': name, 'lang': 'en', 'kind': 'timer'}

        replacing = ''
        if name:
            idx = self._find_by_name(name)
            if idx is not None:
                old = self.items[idx]
                replacing = f"Replacing your {name} timer. "
                self.items[idx] = new_item
            else:
                self.items.append(new_item)
        else:
            # Preserve legacy behavior: a new unnamed timer replaces an existing unnamed timer
            unnamed_idx = next((i for i, it in enumerate(self.items) if not it['name'] and it['kind'] == 'timer'), None)
            if unnamed_idx is not None:
                old = self.items[unnamed_idx]
                replacing = f"Replacing your {_singular(spoken_duration(old['length']))} timer. "
                self.items[unnamed_idx] = new_item
            else:
                self.items.append(new_item)
        self._save()
        if label:
            return f'{replacing}Okay, {spoken_duration(seconds)}. I’ll remind you to {label}.'
        if name:
            return f'{replacing}{name.capitalize()} timer set for {spoken_duration(seconds)}.'
        return f'{replacing}Timer set for {spoken_duration(seconds)}.'

    def _handle_zh(self, t):
        seconds = parse_duration(t)
        is_clock_cmd = bool(_CLOCK_ZH.search(t) and re.search(r'提醒|叫我|闹钟', t))
        about = (seconds is None and not is_clock_cmd) or not re.search(r'设|定|开始|提醒|叫我|计时一下', t)
        if about and re.search(r'取消|停止|关掉|不要了|别计', t):
            if not self.items:
                return '现在没有计时器。'
            if re.search(r'全部|所有|都', t):
                self.items.clear()
                self._save()
                return '所有计时器都取消了。'
            self.items.pop(0)
            self._save()
            return '计时器取消了。'
        if about and re.search(r'还剩|剩多少|剩下|多久|几分钟|有什么计时|几个计时', t):
            if not self.items:
                return '现在没有计时器。'
            if len(self.items) == 1:
                return f"还剩{zh_spoken_duration(max(0, self.items[0]['ends_at'] - self.wall()))}。"
            return self.summary('zh')
        if seconds is None and is_clock_cmd:
            target_ts, spoken_t = _parse_clock_target(t, self.wall())
            if target_ts is None:
                return '要设在几点？'
            m = re.search(r'(?:提醒|叫)我(?:去|要)?(.+?)[。！？.!?]?$', t.strip())
            label = m.group(1).strip() if m else ''
            length = max(1, int(round(target_ts - self.wall())))
            self.items.append({'ends_at': target_ts, 'length': length, 'label': label, 'name': '',
                               'lang': 'zh', 'kind': 'alarm'})
            self._save()
            return f'好的，{spoken_t}提醒你{label}。' if label else f'好的，闹钟设在{spoken_t}。'
        if seconds is None:
            return '要计时多久？'
        m = re.search(r'(?:提醒|叫)我(?:去|要)?(.+?)[。！？.!?]?$', t.strip())
        label = m.group(1).strip() if m else ''
        new_item = {'ends_at': self.wall() + seconds, 'length': seconds, 'label': label,
                    'name': '', 'lang': 'zh', 'kind': 'timer'}
        replacing = ''
        unnamed_idx = next((i for i, it in enumerate(self.items) if not it['name'] and it['kind'] == 'timer'), None)
        if unnamed_idx is not None:
            old = self.items[unnamed_idx]
            replacing = f"已替换你的{zh_spoken_duration(old['length'])}计时器。"
            self.items[unnamed_idx] = new_item
        else:
            self.items.append(new_item)
        self._save()
        if label:
            return f'{replacing}好的，{zh_spoken_duration(seconds)}后提醒你{label}。'
        return f'{replacing}好的，{zh_spoken_duration(seconds)}计时开始。'

    def due_message(self):
        """The announcement for a timer that has run out (also one that ran out while Hollie was restarting)."""
        now = self.wall()
        for i, it in enumerate(self.items):
            if now >= it['ends_at']:
                self.items.pop(i)
                self._save()
                if it['lang'] == 'zh':
                    return f"时间到了：{it['label']}。" if it['label'] else f"{zh_spoken_duration(it['length'])}计时到了。"
                if it['label']:
                    return f"Time’s up: {it['label']}."
                if it['name']:
                    return f"Your {it['name']} timer is done."
                return f"Your {_singular(spoken_duration(it['length']))} timer is done."
        return None
