"""Local self-control fast paths: speaker volume, repeat last reply, quiet/DND mode, and capabilities help.

All run locally without an LLM, in English and Mandarin, so they work instantly and even when both brains are offline.
"""
import re
import subprocess

from hollie_assistant.router import normalize
from hollie_assistant.timer import parse_duration, spoken_duration, zh_spoken_duration

_LEAD_EN = re.compile(r'^(?:(?:hey|hi|ok|okay|please|hollie|holly|can you|could you|would you)\s+)+')
_LEAD_ZH = re.compile(r'^(?:(?:嘿|嗨|喂|请问|请|帮我|麻烦你|hollie|holly)[，,\s]*)+', re.I)

_VOL_UP_EN = re.compile(
    r'^(?:(?:speak|talk)\s+(?:a\s+(?:little|bit)\s+)?louder|louder|volume\s+up'
    r'|turn\s+(?:up\s+)?(?:the\s+|your\s+)?volume\s+up|turn\s+up\s+(?:the\s+|your\s+)?volume'
    r'|(?:raise|increase)\s+(?:the\s+|your\s+)?volume)$'
)
_VOL_DOWN_EN = re.compile(
    r'^(?:(?:speak|talk)\s+(?:a\s+(?:little|bit)\s+)?(?:quieter|softer|lower)|quieter|softer|volume\s+down'
    r'|turn\s+(?:down\s+)?(?:the\s+|your\s+)?volume\s+down|turn\s+down\s+(?:the\s+|your\s+)?volume'
    r'|(?:lower|decrease)\s+(?:the\s+|your\s+)?volume)$'
)
_VOL_SET_EN = re.compile(
    r'^(?:(?:set\s+)?(?:the\s+|your\s+)?volume(?:\s+to)?\s+|volume\s+)(\d{1,3})(?:\s*(?:%|percent))?$'
)
_VOL_UP_ZH = re.compile(r'^(?:大声|声音大|音量大|调大音量|音量调大|把音量调大|声音调大)(?:一点|一些|点|吧)?$')
_VOL_DOWN_ZH = re.compile(r'^(?:小声|声音小|音量小|调小音量|音量调小|把音量调小|声音调小)(?:一点|一些|点|吧)?$')
_VOL_SET_ZH = re.compile(r'^(?:把)?(?:你的?)?(?:音量|声音)(?:调到|设到|调成|设为|调至)?(?:百分之)?(\d{1,3})%?$')

_REPEAT_EN = re.compile(
    r'^(?:(?:say|repeat)\s+(?:that|it)(?:\s+again)?|repeat|say\s+again'
    r'|what\s+did\s+you\s+(?:just\s+)?say|pardon(?:\s+me)?|come\s+again)$'
)
_REPEAT_ZH = re.compile(r'^(?:再说一遍|重复一遍|重复一下|你刚才说什么|你刚刚说什么|没听清再说一遍)$')

_QUIET_EN = re.compile(
    r'^(?:(?:go\s+into\s+|turn\s+on\s+|enable\s+)?(?:quiet\s+mode|do\s+not\s+disturb|dnd)'
    r'|(?:be\s+quiet|stay\s+quiet|mute(?:\s+yourself)?|don\'?t\s+listen|go\s+to\s+sleep))\b'
)
_UNMUTE_EN = re.compile(r'^(?:unmute|cancel\s+quiet\s+mode|turn\s+off\s+(?:quiet\s+mode|do\s+not\s+disturb|dnd))$')
_QUIET_ZH = re.compile(r'^(?:安静|静音|免打扰|别打扰我|不要听|先别听|静音模式|免打扰模式)')
_UNMUTE_ZH = re.compile(r'^(?:取消静音|关闭静音|取消免打扰|关闭免打扰)$')

_HELP_EN = re.compile(
    r'^(?:what\s+can\s+you\s+do|what\s+are\s+your\s+(?:features|capabilities|skills)'
    r'|how\s+can\s+you\s+help(?:\s+me)?|help)$'
)
_HELP_ZH = re.compile(r'^(?:你能做什么|你会做什么|你能干什么|你会干什么|你有什么功能|帮助)$')

CAPABILITIES = {
    'en': ('I can check the weather, read or add to the family calendar, set named timers and reminders, manage your '
           'shopping list, control lights, the thermostat, TVs and the vacuum, check the garage, alarms, and device '
           'batteries, look with my camera, remember household notes, run a health check, and wave or rest my arms.'),
    'zh': ('我可以查天气、查看或添加家庭日历、设多个计时器和提醒、管购物清单、控制灯光温控器和扫地机、检查车库门安防和设备电量、'
           '用摄像头看东西、记家里的小事、做系统自检，还可以让机械臂挥手或复位。'),
}


def macos_get_volume():
    """Current macOS output volume (0-100), or None if unavailable."""
    try:
        out = subprocess.check_output(['osascript', '-e', 'output volume of (get volume settings)'],
                                      text=True, timeout=3).strip()
        return int(out)
    except Exception:
        return None


def macos_set_volume(level):
    """Set macOS output volume (clamped 5-100 so Hollie doesn't silently mute herself)."""
    level = max(5, min(100, int(round(level))))
    subprocess.run(['osascript', '-e', f'set volume output volume {level}'], check=True, timeout=3)
    return level


def _lang(text):
    return 'zh' if re.search(r'[\u4e00-\u9fff]', text or '') else 'en'


def _clean_en(text):
    t = _LEAD_EN.sub('', normalize(text))
    return re.sub(r'\s+(?:please|now)$', '', t).strip()


def _clean_zh(text):
    return _LEAD_ZH.sub('', (text or '').strip()).strip(' ？?。！!，,')


class SelfControls:
    """Handles volume, repeat, quiet/DND, and capabilities locally."""

    def __init__(self, *, get_volume=macos_get_volume, set_volume=macos_set_volume,
                 last_reply=None, mute_for=None, unmute=None, step=15):
        self.get_volume = get_volume
        self.set_volume = set_volume
        self.last_reply = last_reply  # () -> last spoken reply string
        self.mute_for = mute_for      # (seconds) -> None
        self.unmute = unmute          # () -> None
        self.step = step

    def handle(self, text):
        """Return (kind, spoken_reply) if handled locally, else None."""
        if not text or not text.strip():
            return None
        lang = _lang(text)
        zh = lang == 'zh'
        cleaned = _clean_zh(text) if zh else _clean_en(text)
        if not cleaned:
            return None

        # 1. Repeat last reply
        if (zh and _REPEAT_ZH.fullmatch(cleaned)) or (not zh and _REPEAT_EN.fullmatch(cleaned)):
            prev = (self.last_reply() or '').strip() if self.last_reply is not None else ''
            if prev:
                return ('repeat', prev)
            return ('repeat', '我刚才还没说话呢。' if zh else "I haven't said anything yet.")

        # 2. Capabilities / help
        if (zh and _HELP_ZH.fullmatch(cleaned)) or (not zh and _HELP_EN.fullmatch(cleaned)):
            return ('help', CAPABILITIES[lang])

        # 3. Quiet / DND / Unmute
        if (zh and _UNMUTE_ZH.fullmatch(cleaned)) or (not zh and _UNMUTE_EN.fullmatch(cleaned)):
            if self.unmute is not None:
                self.unmute()
            return ('mute', '好了，我现在恢复监听了。' if zh else "Okay, I'm listening again.")
        if (zh and _QUIET_ZH.search(cleaned)) or (not zh and _QUIET_EN.search(cleaned)):
            # Require either an explicit duration or a clear quiet-mode phrase (avoid catching plain "be quiet" = stop)
            secs = parse_duration(text)
            explicit_mode = bool(re.search(r'quiet mode|do not disturb|\bdnd\b|mute|don\'?t listen|静音|免打扰|别打扰',
                                           cleaned, re.I))
            if secs or explicit_mode:
                secs = secs or 1800  # default 30 minutes
                secs = max(60, min(12 * 3600, secs))
                if self.mute_for is not None:
                    self.mute_for(secs)
                dur = zh_spoken_duration(secs) if zh else spoken_duration(secs)
                return ('mute', f'好的，我静音{dur}。' if zh else f"Okay, I'll stay quiet for {dur}.")

        # 4. Volume control (Hollie's own speaker only)
        delta, target = None, None
        if zh:
            if _VOL_UP_ZH.fullmatch(cleaned):
                delta = self.step
            elif _VOL_DOWN_ZH.fullmatch(cleaned):
                delta = -self.step
            else:
                m = _VOL_SET_ZH.fullmatch(cleaned)
                if m:
                    target = int(m.group(1))
        else:
            if _VOL_UP_EN.fullmatch(cleaned):
                delta = self.step
            elif _VOL_DOWN_EN.fullmatch(cleaned):
                delta = -self.step
            else:
                m = _VOL_SET_EN.fullmatch(cleaned)
                if m:
                    target = int(m.group(1))

        if delta is not None or target is not None:
            try:
                if target is None:
                    cur = self.get_volume()
                    cur = 60 if cur is None else cur
                    target = cur + delta
                actual = self.set_volume(target)
                return ('volume', f'音量已经调到百分之{actual}。' if zh else f'Volume set to {actual} percent.')
            except Exception:
                return ('volume', '抱歉，我现在调不了音量。' if zh else "Sorry, I couldn't change the volume right now.")

        return None
