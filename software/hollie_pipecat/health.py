"""Whether Hollie's two brains work: the main one (the model on the MacBook) and the backup (Gemini through agy).

2026-12-14: agy was signed out on the Mini and nothing said so, so the backup silently did not exist. A 30 s probe
of the main brain and an hourly test question to both feed this; the dashboard shows it, the fallback reads it, and
she says it once per outage after her next reply. Probes return '' when fine, else an error kind ('down', 'auth'...).
"""
import re
import subprocess
import threading

from hollie_assistant.router import normalize

NOTICE = {
    'studio': {'en': "Heads up: my main brain is offline, so I'm using my backup and can't control the house right "
                     "now.",
               'zh': '提醒一下：我的主脑离线了，现在用备用的，暂时不能控制家里的设备。'},
    'cloud': {'en': "Heads up: my backup brain isn't working, so if my main brain goes offline I won't be able to "
                    "answer.",
              'zh': '提醒一下：我的备用大脑不能用了，如果主脑离线我就答不了了。'},
    'both': {'en': "Heads up: both my brains are offline right now, so I can't answer questions. Timers and stop "
                   "still work.",
             'zh': '提醒一下：我的两个大脑现在都离线了，暂时回答不了问题。计时器和"停"还能用。'},
}


class BrainHealth:
    def __init__(self, probe_studio, probe_cloud, *, check_studio=None, fail_after=2):
        # probe_studio: is the MacBook reachable (every 30 s); check_studio: does it answer a question (hourly)
        self.probe_studio, self.probe_cloud, self.fail_after = probe_studio, probe_cloud, fail_after
        self.check_studio = check_studio or probe_studio
        self.studio_up = self.cloud_up = True
        self.studio_error = self.cloud_error = ''
        self._fails = 0  # main brain failures in a row: one slow answer while it is busy is not an outage
        self._probe_error = self._answer_error = ''  # reachable, and answers: a probe can't clear a bad answer
        self._told = set()  # brains whose outage has been announced
        self._lock = threading.Lock()

    @staticmethod
    def _run(probe):
        try:
            return probe() or ''
        except Exception as exc:
            return type(exc).__name__

    def probe(self):
        self._studio(self._run(self.probe_studio))

    def _studio(self, error, answer=False):
        with self._lock:
            if answer:  # the proxy can connect while the model behind it is gone: only an answer clears this
                self._answer_error = error
            else:
                self._fails = self._fails + 1 if error else 0
                if not error or self._fails >= self.fail_after:
                    self._probe_error = error
            down = self._probe_error or self._answer_error
            if down:
                self.studio_up, self.studio_error = False, down
            else:
                self.studio_up, self.studio_error = True, ''
                self._told.discard('studio')

    def check(self):
        error = self._run(self.check_studio)
        if error:  # one slow answer while it is busy is not an outage: ask once more
            error = self._run(self.check_studio)
        self._studio(error, answer=True)
        self._cloud(self._run(self.probe_cloud))  # rare, so one failure is enough

    def saw_cloud_ok(self):
        """A real cloud answer came back: the backup works, whatever the last check said."""
        self._cloud('')

    def _cloud(self, error):
        with self._lock:
            self.cloud_up, self.cloud_error = not error, error
            if not error:
                self._told.discard('cloud')

    def take_notice(self, lang):
        with self._lock:
            new = [k for k, up in (('studio', self.studio_up), ('cloud', self.cloud_up))
                   if not up and k not in self._told]
            self._told.update(new)
            both = not self.studio_up and not self.cloud_up
        if not new:
            return None
        return NOTICE['both'][lang] if both else ' '.join(NOTICE[k][lang] for k in new)

    def state(self):
        with self._lock:
            return {'studio': 'up' if self.studio_up else 'down', 'studio_error': self.studio_error,
                    'cloud': 'up' if self.cloud_up else 'down', 'cloud_error': self.cloud_error}


class NoticeTurns:
    """When the notice may be said: after the whole answer to a woken question (not after the bridge line while the
    cloud is still answering, a timer alarm, an apology, or speech heard without the wake word)."""

    def __init__(self):
        self.pending = False

    def turn_started(self, woken):
        self.pending = woken

    def reply_done(self, idle):
        if not (self.pending and idle):
            return False
        self.pending = False
        return True


_LEAD_EN = re.compile(r'^(?:(?:hey|hi|ok|okay|please|hollie|holly)\s+)+')
_HEALTH_EN = re.compile(
    r'^(?:'
    r'(?:system\s+|self\s+|your\s+)?(?:status|health)(?:\s+(?:check|report))?'
    r'|diagnostics?'
    r'|(?:run|do|give\s+me)\s+(?:a\s+)?(?:system\s+|self\s+)?(?:health|status)\s+(?:check|report)'
    r'|check\s+your\s+(?:own\s+)?(?:health|status|systems?|brains?)'
    r'|(?:what(?:\'s| is)|how(?:\'s| is))\s+your\s+(?:current\s+)?(?:health|status|system\s+status)'
    r'|are\s+you\s+healthy'
    r'|are\s+your\s+(?:brains?|systems?)\s+(?:up|online|working|okay|ok|healthy)'
    r'|is\s+your\s+(?:main|backup|local|cloud)\s+brain\s+(?:up|online|working|down|offline)'
    r'|is\s+your\s+brain\s+(?:up|online|working|down|offline)'
    r'|(?:which|what)\s+brain\s+are\s+you\s+(?:using|on|running\s+on)(?:\s+(?:right\s+)?now)?'
    r')$'
)
_LEAD_ZH = re.compile(r'^(?:(?:嘿|嗨|喂|请问|请|帮我|麻烦你|hollie|holly)[，,\s]*)+', re.I)
_HEALTH_ZH = re.compile(
    r'^(?:'
    r'(?:你的?)?(?:系统)?(?:状态|健康)(?:检查|报告)?'
    r'|自检|(?:做|跑|来)(?:个|一下)?(?:自检|健康检查|状态检查)'
    r'|(?:查|检查)一下(?:你的?)?(?:状态|健康|系统状态)'
    r'|你(?:现在)?(?:的)?(?:系统)?状态(?:怎么样|如何|好吗|正常吗|是什么)'
    r'|你(?:现在)?健康吗'
    r'|(?:你的?)?(?:主脑|备用大脑|两个大脑|大脑)(?:现在)?(?:在线吗|正常吗|好用吗|工作吗|连上了吗|离线了吗)'
    r'|你(?:现在)?(?:在)?用(?:哪个|什么)大脑'
    r')$'
)


def is_health_request(text):
    """Explicit self health-check / status queries (EN or ZH). Casual 'how are you' stays conversational."""
    if not text or not text.strip():
        return False
    if re.search(r'[\u4e00-\u9fff]', text):
        cleaned = _LEAD_ZH.sub('', text.strip()).strip(' ？?。！!，,')
        return bool(_HEALTH_ZH.fullmatch(cleaned))
    cleaned = _LEAD_EN.sub('', normalize(text))
    cleaned = re.sub(r'\s+(?:right\s+now|now|please)$', '', cleaned)
    return bool(_HEALTH_EN.fullmatch(cleaned))


def _format_uptime(uptime_s, lang):
    if uptime_s is None or uptime_s < 0:
        return ''
    mins = int(uptime_s // 60)
    if mins < 60:
        m = max(1, mins)
        return f'已运行{m}分钟' if lang == 'zh' else f'up for {m} minute{"s" if m != 1 else ""}'
    hours, rem = divmod(mins, 60)
    if hours < 24:
        if lang == 'zh':
            return f'已运行{hours}小时{rem}分钟' if rem else f'已运行{hours}小时'
        return f'up for {hours} hour{"s" if hours != 1 else ""}'
    days, rem_h = divmod(hours, 24)
    if lang == 'zh':
        return f'已运行{days}天{rem_h}小时' if rem_h else f'已运行{days}天'
    return f'up for {days} day{"s" if days != 1 else ""}'


def health_report(health, *, house=None, calendar=None, wake_connected=True, live_active=False,
                  uptime_s=None, lang='en'):
    """Plain spoken summary of Hollie's own health and subsystems (no secrets, IPs, or markdown)."""
    st = health.state() if health is not None else {'studio': 'up', 'studio_error': '', 'cloud': 'up', 'cloud_error': ''}
    studio_up = st.get('studio') == 'up'
    cloud_up = st.get('cloud') == 'up'

    if lang == 'zh':
        if studio_up and cloud_up:
            brain = '系统正常，我的主脑和备用大脑都在线。'
        elif not studio_up and cloud_up:
            brain = '我的主脑离线了，现在正在用备用大脑。'
        elif studio_up and not cloud_up:
            brain = '我的主脑在线，但备用大脑现在用不了。'
        else:
            brain = '我的主脑和备用大脑现在都离线了，目前只能用计时器和基本指令。'
        details = []
        if house is not None:
            if getattr(house, 'ready', False):
                n = len(getattr(house, 'devices', {}) or {})
                details.append(f'智能家居已连接，共{n}个设备' if studio_up else f'智能家居已连接{n}个设备，但主脑离线时暂时不能控制')
            else:
                details.append('智能家居未连接')
        if calendar is not None:
            details.append('日历已连接')
        if not wake_connected:
            details.append('唤醒词连接断开了')
        if live_active:
            details.append('连续对话模式开着')
        up = _format_uptime(uptime_s, 'zh')
        if up:
            details.append(up)
        return brain + ('，'.join(details) + '。' if details else '')

    if studio_up and cloud_up:
        brain = 'All systems look good. Both my main brain and backup brain are online.'
    elif not studio_up and cloud_up:
        brain = "My main brain is offline, so I'm using my backup brain right now."
    elif studio_up and not cloud_up:
        brain = "My main brain is online, but my backup brain isn't working right now."
    else:
        brain = "Both my main brain and backup brain are offline right now, so only timers and basic commands work."
    details = []
    if house is not None:
        if getattr(house, 'ready', False):
            n = len(getattr(house, 'devices', {}) or {})
            details.append(f'home control is connected with {n} device{"s" if n != 1 else ""}'
                           if studio_up else f'home control has {n} device{"s" if n != 1 else ""} loaded, '
                           "though I can't control the house while my main brain is offline")
        else:
            details.append('home control is disconnected')
    if calendar is not None:
        details.append('calendar is ready')
    if not wake_connected:
        details.append('wake word detection is disconnected')
    if live_active:
        details.append('live conversation mode is on')
    up = _format_uptime(uptime_s, 'en')
    if up:
        details.append(up)
    if not details:
        return brain
    tail = details[0][0].upper() + details[0][1:]
    if len(details) == 2:
        tail = f'{tail} and {details[1]}'
    elif len(details) > 2:
        tail = f"{tail}, {', '.join(details[1:-1])}, and {details[-1]}"
    return f'{brain} {tail}.'


def mini_power_status():
    """Parse macOS `pmset -g batt`. Returns ('ac', None, '') or ('battery', pct, state_str)."""
    try:
        out = subprocess.check_output(['pmset', '-g', 'batt'], text=True, timeout=3)
    except Exception:
        return ('unknown', None, '')
    m = re.search(r'(\d{1,3})%;\s*([^;]+)', out)
    if m:
        pct, state = int(m.group(1)), m.group(2).strip().lower()
        return ('battery', pct, state)
    if 'AC Power' in out:
        return ('ac', None, 'ac')
    return ('unknown', None, '')


def battery_report(house=None, power_fn=mini_power_status, lang='en'):
    """Plain spoken summary of Hollie's own power/battery plus Home Assistant device batteries."""
    kind, pct, state = power_fn() if power_fn is not None else ('unknown', None, '')
    parts = []
    if kind == 'battery' and pct is not None:
        if lang == 'zh':
            parts.append(f'我自己的电量是百分之{pct}')
        else:
            parts.append(f'My own battery is at {pct} percent' + (f' ({state})' if state else ''))
    elif kind == 'ac':
        parts.append('我正插着交流电源' if lang == 'zh' else "I'm plugged into AC power")

    if house is not None:
        try:
            batts = house.batteries()
        except Exception:
            batts = []
        if batts:
            if lang == 'zh':
                items = '，'.join(f'{name}百分之{val}' for name, val in batts)
                parts.append(f'家里的设备电量：{items}')
            else:
                items = ', '.join(f'{name} is at {val} percent' for name, val in batts)
                parts.append(f'Home devices: {items}')
    if not parts:
        return '目前没有检测到电池信息。' if lang == 'zh' else "I don't have any battery readings available right now."
    return ('。'.join(parts) + '。') if lang == 'zh' else ('. '.join(parts) + '.')


def architecture_report(*, stt_model='Qwen3-ASR-0.6B', main_model='Qwen3.5-9B',
                        backup_model='Gemini', tts_model='Kokoro', lang='en'):
    """Accurate spoken summary of Hollie's real machines, models, and pipeline."""
    stt_short = str(stt_model or 'Qwen3-ASR-0.6B').split('/')[-1]
    if lang == 'zh':
        return (
            f'我跑在三台设备上：车上的M1 Mac mini负责听和说，用openWakeWord检测唤醒词、WebRTC AEC3消除回声、'
            f'{stt_short}做语音转文字、{tts_model}做中英文语音合成，整条流水线用Pipecat串起来。'
            f'我的主脑是局域网MacBook上用MLX跑的{main_model}，负责日常对话和工具调用；'
            f'需要联网搜索、深度分析或主脑离线时，会切到云端的{backup_model}备用大脑。'
            f'记忆存在本地SQLite数据库里，智能家居通过Home Assistant连接，机械臂用的是SO-ARM101配合LeRobot。'
        )
    return (
        f'I run across three machines. On my cart, an M1 Mac mini handles hearing and speaking with a Pipecat pipeline: '
        f'openWakeWord for the wake word, WebRTC AEC3 for echo cancellation, {stt_short} via MLX for speech-to-text, '
        f'and {tts_model} for bilingual English and Mandarin voice. '
        f'My main brain is {main_model} running locally via MLX on a MacBook over the LAN for fast conversation and tools, '
        f'with {backup_model} in the cloud as my backup and web-search brain. '
        f'Long-term memory lives locally in SQLite, home control goes through Home Assistant, and my follower arm is an '
        f'SO-ARM101 driven through LeRobot.'
    )
