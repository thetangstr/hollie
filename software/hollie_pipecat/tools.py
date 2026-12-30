"""The fast brain's quick tools: house control (Hollie's own checked action) and the calendar (answered locally from
the events, which stay inside the house)."""
import asyncio
from datetime import date, datetime, time as dtime, timedelta
import json
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo

from pipecat.frames.frames import FunctionCallResultProperties, TTSSpeakFrame

from hollie_assistant.calendar_speech import calendar_lines, local_day
from hollie_assistant.house import DEEBOT, DEEBOT_ROOM_KEYS, HouseError, blocked
from hollie_assistant.service import PHRASES

from .facts import remember_tool
from .weather import fetch_json, weather_context
from .directed import NAMED

MAX_CALENDAR_BYTES = 12 * 1024  # the Studio proxy takes 64 KB per request
MORE = '(more events not shown)\n'
NOT_PLACES = {'home', 'here', 'house', 'local', 'outside', 'now', 'today', 'tonight', 'tomorrow', 'weekend',
              'this weekend', '家', '这里', '今天', '明天'}  # the model sometimes fills 'place' with these
DETAIL = ('The person asked to hear everything: go through the events day by day in plain spoken sentences. No lists, '
          'no markdown.')
SUMMARIZE = ('There are many events: do not read them all out. If the person asked about something specific, answer '
             'just that. Otherwise say how many events there are and name only the two or three that matter most '
             '(appointments and one-off events before daily routines), in at most two plain sentences, then ask if '
             'they want to hear the rest. No lists, no markdown.')
WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')
TRAINING_GUIDE = {
    'prep': ('Prep: pick a spot with steady indoor light not facing a window, tape where the cart wheels sit, and '
             'tape five block spots and two bowl spots inside single-arm reach. Clamp the orange leader arm to the '
             'table edge, fold both arms into the same starting pose so every joint is within ten units, and run '
             'camera-lock.command in ~/hollie-hardware-check on the M1 desktop screen before recording. Do not ask '
             'Hollie "what do you see" while record-demos is running, because both use the head camera.'),
    'record': ('Recording: all launchers are in ~/hollie-hardware-check on the M1 desktop screen (camera access does '
               'not work over SSH). Double-click record-trial.command for a two-episode dry run (15 seconds each, '
               '10 second reset). Double-click record-demos.command for 25 episodes of "Put the block in the bowl" '
               '(20 seconds each, 15 second reset). Running record-demos.command again automatically resumes and '
               'adds 25 more. Targets: 25 demos for pi 0.5 cloud fine-tuning, or 75 to 100 demos for local ACT '
               'training on the Studio.'),
    'controls': ('Controls during recording: right arrow ends the current episode early and moves to reset; left '
                 'arrow redoes the current episode; Escape stops recording and saves. Wait for a reset phase or '
                 'support the follower arm before pressing Escape, because motor torque disables on exit.'),
    'train': ('Studio training: on the Mac Studio inside /Users/Kailor/Storage/Projects/hollie-training, run '
              '"./sync-training.sh pull block_bowl" to copy demos from the M1, then '
              '"./train-act.sh block_bowl 50000 block_bowl_act" to train ACT locally on MPS (about 3 to 5 hours), '
              'then "./sync-training.sh push" to send the checkpoint back to ~/hollie-models/block_bowl_act on the M1.'),
    'eval': ('Evaluation: double-click eval-policy.command in ~/hollie-hardware-check on the M1 desktop screen to run '
             '20 autonomous trials (30 seconds max per trial, max_relative_target 3.0). Keep kids clear and keep the '
             '12 volt plug or e-stop within reach. Gate to pass is at least 16 of 20.'),
}


def _dataset_episodes(data_dir):
    info = Path(data_dir) / 'meta' / 'info.json'
    if not info.exists():
        return None
    try:
        data = json.loads(info.read_text())
        episodes = int(data.get('total_episodes', 0))
        frames = int(data.get('total_frames', 0))
        return episodes, frames
    except (OSError, ValueError, TypeError):
        return None


def arm_training_context(topic='all', data_root=None):
    """Read-only cheat sheet and live dataset progress for Hollie arm training."""
    root = Path(data_root) if data_root is not None else (Path.home() / 'hollie-data')
    main_stats = _dataset_episodes(root / 'block_bowl')
    trial_stats = _dataset_episodes(root / 'block_bowl_trial')
    if main_stats is None:
        main_line = 'Main dataset block_bowl: 0 episodes recorded yet'
    else:
        main_line = f'Main dataset block_bowl: {main_stats[0]} episodes recorded ({main_stats[1]} frames)'
    if trial_stats is not None:
        main_line += f'; trial dataset block_bowl_trial has {trial_stats[0]} episodes'
    status = f'{main_line}. Targets are 25 episodes for pi 0.5 or 75 to 100 episodes for ACT.'

    key = str(topic or 'all').strip().lower()
    if key == 'status':
        return status
    if key == 'record':
        return f"{TRAINING_GUIDE['record']} {TRAINING_GUIDE['controls']} {status}"
    if key in TRAINING_GUIDE:
        return f'{TRAINING_GUIDE[key]} {status}'
    return ' '.join([TRAINING_GUIDE[k] for k in ('prep', 'record', 'controls', 'train', 'eval')] + [status])


def _vacuum_name(target, devices):
    """Resolve an exact name or brand/model alias to one discovered vacuum."""
    def key(name):
        return ' '.join(re.sub(r'[\W_]+', ' ', name.casefold()).split())

    target = key(target)
    target = re.sub(r'\brobo rock\b', 'roborock', target)
    target = re.sub(r'\bs 7\b', 's7', target)
    aliases = {'ecovacs': r'ecovacs|deebot|tr90s|t90s', 'deebot': r'ecovacs|deebot|tr90s|t90s',
               'tr90s': 'tr90s', 't90s': 't90s', 'roborock': r'roborock|s7', 's7': 's7'}
    matches = []
    for name, entities in (devices or {}).items():
        vacuums = [entity for entity, kind in entities if kind == 'vacuum']
        if not vacuums:
            continue
        catalog = key(name + ' ' + ' '.join(vacuums))
        alias = target in aliases and re.search(r'\b(?:' + aliases[target] + r')\b', catalog)
        if target == key(name) or alias:
            matches.append(name)
    if len(matches) == 1 and len(devices[matches[0]]) == 1:
        return matches[0]
    return None  # duplicate friendly names must never broadcast a run


def vacuum_request(text, devices=None):
    """Parse a clear cleaning command without inventing its target. Questions and
    reported/background speech stay with the conversational gate/model."""
    # Basic commands must name exactly one discovered vacuum. Brand aliases are
    # derived from the catalog, never from an assumed entity ID or the only robot.
    command = NAMED.sub('', text, count=1).strip(' ,.!?')
    if re.fullmatch(r"(?:what(?: is|'s) (?:the )?(?:deebot|ecovacs|t90s|robot(?: vacuum)?) doing"
                    r"|is (?:the )?(?:deebot|ecovacs|t90s|robot(?: vacuum)?) busy)", command, re.I):
        names = [name for name, entities in (devices or {}).items() if entities == [(DEEBOT, 'vacuum')]]
        if len(names) == 1:
            return {'action': 'status', 'devices': names}
    dinner = re.fullmatch(r'(?:please\s+)?(?:(?:start|run|do)\s+)?(?:the\s+)?'
                          r'after[-\s]+dinner\s+clean\s*up', command, re.I)
    basic = re.fullmatch(r'(?:please\s+)?(start|pause|resume|stop|dock|status)\s+(?:the\s+)?(.+)', command, re.I)
    status = re.fullmatch(r'what(?: is|\'s) the status of\s+(?:the\s+)?(.+)', command, re.I)
    if (basic or status) and not dinner:
        action, target = basic.groups() if basic else ('status', status[1])
        action = action.lower()
        if action != 'status' and '?' in text:
            return None
        name = _vacuum_name(target, devices)
        if name is None and target.casefold() in ('robot', 'robot vacuum', 'vacuum'):
            names = [name for name, entities in (devices or {}).items() if entities == [(DEEBOT, 'vacuum')]]
            name = names[0] if len(names) == 1 else None
        return {'action': action, 'devices': [name]} if name is not None else None

    command = NAMED.sub('', text, count=1).strip(' ,.!?')
    command = re.sub(r'^(?:what I mean is|I mean|I meant)\s+', '', command, flags=re.I)
    command = re.sub(r'^(?:(?:please|(?:can|could|would|will) you)\s+)+', '', command, flags=re.I)
    # Reserve the short room phrases for the installed Deebot, without
    # selecting a different vacuum if it disappears from the catalog.
    if '?' not in text:
        target = re.fullmatch(
            r'(?:(?:send|tell|ask|have|get)\s+(?:the\s+)?(?:deebot|ecovacs|t90s)\s+to\s+)?'
            r'(?:clean|vacuum)\s+(.+?)(?:\s+(?:with|using)\s+(?:the\s+)?(?:deebot|ecovacs|t90s))?'
            r'(?:\s+(?:now|please))?', command, flags=re.I)
        if dinner:
            rooms = ['kitchen', 'dining area']
        elif target:
            rooms = [re.sub(r'^the\s+', '', room.casefold().strip())
                     for room in re.split(r'\s+and\s+', target[1], flags=re.I)]
        else:
            rooms = []
        if rooms and all(room in DEEBOT_ROOM_KEYS for room in rooms):
            names = [name for name, entities in (devices or {}).items()
                     if entities == [(DEEBOT, 'vacuum')]]
            if len(names) == 1:
                return {'action': 'clean_rooms', 'devices': names, 'rooms': rooms}
            return None
    device = r'(?:robo\s*rock|s\s*7(?:\s+max(?:\s+ultra)?)?|(?:robot\s+)?vacuum)'
    patterns = (
        r'(?:send|sent|tell|ask|have|get|use|operate|run)\s+(?:(?:the|their|our|my|your)\s+)?'
        + device + r'(?:\s+robot)?\s+(?:to\s+)?(?:clean|vacuum)\s+(?:the\s+)?(.+)',
        r'clean\s+(?:the\s+)?(.+?)\s+(?:with|using)\s+(?:the\s+)?' + device,
        r'vacuum\s+the\s+(.+)',
        device + r'\s*[,，]?\s+(?:clean|vacuum)\s+(?:the\s+)?(.+)',
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, command, flags=re.I)
        if match:
            target = re.sub(r'(?:\s+(?:now|please))+$', '', match[1], flags=re.I).strip()
            if target:
                args = {'action': 'clean_rooms', 'rooms': re.split(r'\s+and\s+', target, flags=re.I)}
                # Inspect only the device words, never a brand inside a room name.
                spoken_device = command[:match.start(1)] + command[match.end(1):]
                brand = re.search(r'\b(?:robo\s*rock|s\s*7)\b', spoken_device, re.I)
                if brand is not None and devices is not None:
                    name = _vacuum_name(brand[0], devices)
                    if name is None:
                        return None
                    args['devices'] = [name]
                return args
    return None


# Mandarin for the house's fixed English lines (a Mandarin question gets a Mandarin answer). Unknown lines stay as is.
ZH_PLACES = [('Master Bedroom', '主卧'), ('Guest Bedroom', '客房'), ('Living Room 2', '客厅2'), ('Small Living Room', '小客厅'),
             ('Living Room', '客厅'), ('Family Room', '家庭室'), ('Dining Room', '餐厅'), ('Front Foyer', '前厅'),
             ('Hallway 2', '走廊2'), ('Hallway', '走廊'), ('Kitchen', '厨房'), ('Office', '办公室'), ('Den', '书房'),
             ("'s Bedroom", '的卧室'), ("'s room", '的房间'), ('Bathroom 3', '三号浴室'), ('Bathroom', '浴室')]
ZH_THINGS = [('Main Lights', '的灯'), ('Accent Lights', '的氛围灯'), ('Lights', '的灯'), ('Thermostat', '的温控器'),
             ('speakers', '的音箱'), ('speaker', '的音箱'), ('Speaker', '的音箱'), ('display', '的屏幕'), ('TV', '的电视')]
ZH_FIXED = {
    'All the lights are off.': '所有的灯都关着。',
    'Which one?': '哪一个？',
    "I couldn't find that device.": '我没找到这个设备。',
    "The Deebot is offline right now, so I haven't sent it.": '扫地机器人现在离线了，所以我没派它去。',
    'Say "Hey Hollie" first for that.': '这个要先叫一声“Hey Hollie”。',
    'Say "Hey Hollie" followed by the cleaning command.': '请先叫“Hey Hollie”，再说要扫哪里。',
    "I couldn't work out what to do.": '我没听明白要做什么。',
    'Which area should the vacuum clean?': '要扫哪个区域？',
    'That vacuum has been retired.': '那台扫地机已经不用了。',
    'I can send the Deebot to the kitchen and dining area.': '扫地机可以去扫厨房和餐厅。',
    'Brightness can be from 1 to 100 percent.': '亮度可以调到百分之1到100。',
    'Volume can be from 0 to 100 percent.': '音量可以调到百分之0到100。',
    'The thermostat can be set between 50 and 85 degrees.': '温度可以设在50到85度之间。',
}


def _zh_name(name):
    out = name
    for en, zh in ZH_PLACES:
        out = out.replace(en, zh)
    for en, zh in ZH_THINGS:
        if out.endswith(' ' + en) or out.endswith(en):
            out = out[:len(out) - len(en)].rstrip() + zh
            break
    out = out.replace('的的', '的')
    return out if not re.search(r'[A-Za-z]{3,}', re.sub(r"[A-Za-z]+(?=的)", '', out)) else name


def _zh_names(text):
    return '和'.join(_zh_name(n) for n in re.split(r',? and the |, the ', text))


# Plain Mandarin light and thermostat requests go straight to the house (the Studio model claimed them, or invented
# device names). As Whisper writes them: Traditional characters and its usual homophones are normalized first.
ZH_ROOMS = {'主卧室': 'Master Bedroom', '主卧': 'Master Bedroom', '主握': 'Master Bedroom', '客房': 'Guest Bedroom',
            '客厅': 'Living Room', '厨房': 'Kitchen', '办公室': 'Office', '二号走廊': 'Hallway 2', '走廊2': 'Hallway 2',
            '走廊': 'Hallway', '前厅': 'Front Foyer', '门厅': 'Front Foyer', '前听': 'Front Foyer', '餐厅': 'Dining Room',
            '家庭室': 'Family Room', '书房': 'Den'}
ZH_HEARD = [('衣下', '一下'), ('衣厦', '一下'), ('一点要到', '一点调到'), ('掉按', '调暗'), ('掉暗', '调暗'), ('掉亮', '调亮'), ('掉到', '调到'), ('掉成', '调成'), ('射程', '设成'),
            ('射成', '设成'), ('灯光', '灯')]
_ROOM = '(?P<room>' + '|'.join(sorted(ZH_ROOMS, key=len, reverse=True)) + ')'
_PLEASE = r'(?:请|帮我|麻烦你|你)?'
_ON, _OFF = r'打开|开开|开一下|开上|点亮|开', r'关掉|关了|关上|关一下|关闭|关'
_NUM = r'(?P<num>百分之[零一二两三四五六七八九十百]+|\d+|[零一二两三四五六七八九十百]+)'
ZH_LIGHT = [re.compile(r'^' + _PLEASE + r'(?:把|将)' + _ROOM + r'的?灯(?P<act>' + _ON + '|' + _OFF + r')(?:吧)?$'),
            re.compile(r'^' + _PLEASE + r'(?P<act>' + _ON + '|' + _OFF + r')' + _ROOM + r'的?灯(?:吧)?$'),
            re.compile(r'^' + _ROOM + r'的?灯(?P<act>' + _ON + '|' + _OFF + r')(?:吧)?$')]
ZH_DIM = re.compile(r'^' + _PLEASE + r'(?:把|将)?' + _ROOM + r'的?灯(?:调暗|调亮|调)(?:一点)?(?:调)?(?:到|成)?' + _NUM + r'%?$')
ZH_LIGHT_STATUS = re.compile(r'^(?:现在)?' + _ROOM + r'的?灯(?:现在)?(?:是)?(?:开着|亮着|关着)的?(?:吗|呢|没有)?$')
ZH_LIGHTS_ON = re.compile(r'^(?:现在)?(?:哪些|哪几个|哪个|有哪些)灯(?:现在)?(?:是)?(?:开着|亮着)的?(?:呢)?$')
ZH_TEMP_STATUS = re.compile(r'^(?:现在)?(?:走廊|家里|屋里)?(?:现在)?(?:是)?(?:多少度|几度|温度是多少|温度多少)(?:了)?$')
ZH_CLEAN_ROOMS = {'厨房': 'kitchen', '餐厅': 'dining area', '饭厅': 'dining area'}
_CLEAN_ROOM = '(?:' + '|'.join(ZH_CLEAN_ROOMS) + ')'
ZH_CLEAN = re.compile(r'^(?:请|让|叫)?(?:扫地机器人|扫地机|机器人)?(?:去)?(?:扫|打扫|清扫|吸)(?:一下|一扫)?(?P<rooms>'
                      + _CLEAN_ROOM + r'(?:(?:和|跟)' + _CLEAN_ROOM + r')*)(?:吧)?$')
# "再把它关掉": the lights Hollie switched within LAST_S (set by _run_home)
_ACT = r'(?P<act>' + _ON + '|' + _OFF + ')'
ZH_IT_LIGHT = re.compile(r'^(?:请|你)?(?:再|那|那就)?(?:把)?(?:它|那个灯|这个灯)(?:也|再)?' + _ACT + r'(?:吧)?$'
                         r'|^(?:请|你)?(?:那就)?再' + _ACT.replace('act', 'act2') + r'(?:它)?(?:吧)?$'
                         r'|^' + _ACT.replace('act', 'act3') + r'它(?:吧)?$')
LAST_LIGHTS, LAST_S = None, 120.0
ZH_VACUUM_STATUS = re.compile(r'^(?:扫地机器人|扫地机|机器人)(?:现在)?在(?:干嘛|干吗|干什么|做什么|忙什么)(?:呢)?$')
ZH_TEMP_SET = re.compile(r'^' + _PLEASE + r'(?:把|将)?(?:走廊的?)?(?:温度|空调|暖气|温控器)(?:调|设|设置|定)(?:到|成|为|在)'
                         + _NUM + r'度?$')


def _zh_value(word):
    from hollie_assistant.timer import _zh_number
    return int(_zh_number(word.removeprefix('百分之')))


def zh_home_request(text, devices):
    """control_home arguments for a plain Mandarin light/thermostat request, or None to leave it to the model."""
    if not re.search(r'[\u4e00-\u9fff]', text or ''):
        return None
    from zhconv import convert
    asking = bool(re.search(r'[？?吗]', text))  # a question may ask about the house, never change it
    t = re.sub(r'[\s。！？!?，,、.]', '', convert(text, 'zh-cn'))
    t = re.sub(r'^巴', '把', t)
    for heard, meant in ZH_HEARD:
        t = t.replace(heard, meant)

    def light(m):
        name = f"{ZH_ROOMS[m['room']]} Main Lights"
        return [name] if name in devices else None

    def thermostat():
        names = [n for n, ds in devices.items() if all(k == 'climate' for _, k in ds)]
        return names if len(names) == 1 else None
    for pattern in ZH_LIGHT:
        m = pattern.match(t)
        if m and light(m) and not asking:
            return {'action': 'turn_on' if re.match(_ON, m['act']) and not re.match(_OFF, m['act']) else 'turn_off',
                    'devices': light(m)}
    m = ZH_IT_LIGHT.match(t)
    if m and not asking and LAST_LIGHTS is not None and time.monotonic() - LAST_LIGHTS[1] <= LAST_S:
        act = m['act'] or m['act2'] or m['act3']
        return {'action': 'turn_on' if re.match(_ON, act) and not re.match(_OFF, act) else 'turn_off',
                'devices': list(LAST_LIGHTS[0])}
    m = ZH_DIM.match(t)
    if m and light(m) and not asking:
        return {'action': 'dim', 'devices': light(m), 'value': _zh_value(m['num'])}
    m = ZH_LIGHT_STATUS.match(t)
    if m and light(m):
        return {'action': 'status', 'devices': light(m)}
    if ZH_LIGHTS_ON.match(t):
        return {'action': 'status'}
    if ZH_TEMP_STATUS.match(t) and thermostat():
        return {'action': 'status', 'devices': thermostat()}
    if ZH_VACUUM_STATUS.match(t):
        names = [n for n, ds in devices.items() if ds == [(DEEBOT, 'vacuum')]]
        return {'action': 'status', 'devices': names} if len(names) == 1 else None
    m = ZH_CLEAN.match(t)
    if m and not asking:
        names = [n for n, ds in devices.items() if ds == [(DEEBOT, 'vacuum')]]
        rooms = [ZH_CLEAN_ROOMS[r] for r in re.split('和|跟', m['rooms'])]
        return {'action': 'clean_rooms', 'devices': names, 'rooms': rooms} if len(names) == 1 else None
    m = ZH_TEMP_SET.match(t)
    if m and thermostat() and not asking:
        return {'action': 'set_temperature', 'devices': thermostat(), 'value': _zh_value(m['num'])}
    return None


ZH_STATES = {'unavailable': '现在连不上', 'idle': '现在闲着', 'playing': '正在播放', 'paused': '暂停着', 'standby': '在待机',
             'docked': '在充电座上', 'cleaning': '正在打扫', 'returning': '正在回充电座', 'heat': '在制热', 'cool': '在制冷',
             'unknown': '状态不明'}


TRANSLATE = None  # set by bot.run: line -> Mandarin, by the Studio (for house lines with no template)


def _translated(said, translate):
    if translate is None:
        return said
    try:
        zh = (translate(said) or '').strip()
    except Exception:
        return said
    ok = re.search(r'[\u4e00-\u9fff]', zh) and len(zh) <= 2 * len(said) + 10
    return zh if ok else said


def studio_translator(url, token='', timeout_s=2.5, opener=None, what='home-device message', max_tokens=80):
    """Translate a house line (or, with `what`, any line of hers) into spoken Mandarin with the Studio model. Hollie's own system prompt goes first, so the
    Studio's cached prompt prefix is reused (another system prompt would slow the next turn)."""
    from urllib.request import Request
    from hollie_assistant.fast_brain import FastBrain
    from .brain import SYSTEM
    opener = opener or FastBrain(url, total_s=timeout_s, token=token).opener

    def translate(line):
        body = {'model': 'default_model', 'max_tokens': max_tokens, 'temperature': 0, 'messages': [
            {'role': 'system', 'content': SYSTEM},
            {'role': 'user', 'content': f'Translate this {what} into Simplified Chinese, faithfully and '
                                        'plainly: same meaning, no greeting, nothing added. For example "The kitchen '
                                        'display is paused." -> "厨房的屏幕暂停了。" Reply with only the translation.'
                                        '\n' + line}]}
        request = Request(url.rstrip('/') + '/v1/chat/completions', method='POST',
                          data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                          headers={'Content-Type': 'application/json',
                                   **({'Authorization': f'Bearer {token}'} if token else {})})
        with opener(request, timeout_s) as f:
            return json.load(f)['choices'][0]['message'].get('content') or ''
    return translate


def localize(said, question, translate=None):
    """The house's English line in Mandarin when the question was Mandarin; a line with no template goes to
    `translate` (kept in English if that fails)."""
    if not said or not re.search(r'[\u4e00-\u9fff]', question or ''):
        return said
    for english, chinese in {**ZH_FIXED, **{PHRASES[k]: v for k, v in ZH_PHRASES.items()}}.items():
        if said == english:
            return chinese
    patterns = [
        (r'Turned on the (.+)\.', lambda m: f'好的，{_zh_names(m[1])}打开了。'),
        (r'Turned off the (.+)\.', lambda m: f'好的，{_zh_names(m[1])}关掉了。'),
        (r'Set the (.+) volume to (\d+(?:\.\d+)?) percent\.', lambda m: f'好的，{_zh_names(m[1])}音量调到百分之{m[2]}了。'),
        (r'Set the (.+) to (\d+(?:\.\d+)?) percent\.', lambda m: f'好的，{_zh_names(m[1])}调到百分之{m[2]}了。'),
        (r'Set the (.+) to (\d+(?:\.\d+)?) degrees\.', lambda m: f'好的，{_zh_names(m[1])}设到{m[2]}度了。'),
        (r"The (.+?) is set to (\S+) degrees; it's (\S+) now\.", lambda m: f'{_zh_names(m[1])}设在{m[2]}度，现在是{m[3]}度。'),
        (r'The (.+?) (?:is|are) on\.', lambda m: f'{_zh_names(m[1])}开着。'),
        (r'The (.+?) (?:is|are) off\.', lambda m: f'{_zh_names(m[1])}关着。'),
        (r'The (.+?) (?:is|are) (' + '|'.join(ZH_STATES) + r')\.', lambda m: f'{_zh_names(m[1])}{ZH_STATES[m[2]]}。'),
        (r'These lights are on: (.+)\.', lambda m: f'这些灯开着：{_zh_names(m[1])}。'),
        (r'(?:Paused|Stopped) the (.+)\.', lambda m: f'好的，{_zh_names(m[1])}停下了。'),
        (r'(?:Started|Resumed) the (.+)\.', lambda m: f'好的，{_zh_names(m[1])}开始了。'),
        (r'Sent the (.+) back to its dock\.', lambda m: f'好的，{_zh_names(m[1])}回去充电了。'),
        (r"The (.+) is offline right now, so I couldn't do that\.", lambda m: f'{_zh_names(m[1])}现在离线了，所以没办法操作。'),
    ]
    parts = re.split(r'(?<=\.) (?=The )', said)  # several status sentences
    out = []
    for part in parts:
        for pattern, fill in patterns:
            m = re.fullmatch(pattern, part)
            if m:
                out.append(fill(m))
                break
        else:
            return _translated(said, translate)
    return ''.join(out)


ZH_PHRASES = {'home_blocked': '车库、警报、门锁、摄像头和烤箱我不能控制。', 'home_unset': '家里的设备还没设置好。',
              'home_down': '我现在连不上家里的设备。', 'home_loading': '我还在加载家里的设备，请稍等一下再说。'}


def run_home(house, text, args, follow_up, *, allow_vacuum=True):
    return localize(_run_home(house, text, args, follow_up, allow_vacuum=allow_vacuum), text, TRANSLATE)


LIGHT_ACTIONS = ('turn_on', 'turn_off', 'dim')
NOT_FOUND = {'en': "I couldn't find that device.", 'zh': '我没找到这个设备。'}
KIND_WORDS = {  # words that point at a kind of device; review, 2026-12-15 added the everyday commands
    'light': r'灯|\blights?\b|\blamps?\b|bright|\bdim|亮|暗|percent|%|百分之',
    'climate': r'温度|空调|暖气|冷气|温控|恒温|\d+\s*度|[一二三四五六七八九十]+度|thermostat|\bheat|\bcool|\bac\b|temperature'
               r'|degrees?|warm|cold|\bhot\b(?!\s+tub)|冷|热(?!水)|调高|调低|\bset (?:it )?to \d{2}\b(?!\s*(?:percent|%))',
    'media_player': r'电视|音箱|音响|喇叭|音乐|歌|投影|音量|\btv\b|television|speaker|music|songs?|\bplay|volume|projector'
                    r'|pause|暂停|mute|静音|louder|quieter|大声|小声|调高|调低|\bnext\b|\bskip\b|下一首|上一首',
    'vacuum': r'扫|吸尘|拖地|充电|石头|科沃斯|机器人|vacuum|clean|mop|\bdock|robot|deebot|ecovacs|roborock|\bs7\b|t?r?90s',
    'fan': r'风扇|\bfans?\b',
    'switch': r'开关|插座|\bplugs?\b|\bswitch|outlet',
}
REFERS_BACK = re.compile(r"\b(?:it|them|that|those|this|these|all|everything)\b|它|这个|那个|这些|那些|都|全部|所有", re.I)
COMMAND_WORDS = re.compile(r"\b(?:hey|hollie|holly|please|now|again|turn|switch|on|off|up|down|the|back)\b|打开|关掉|关上|"
                           r"关闭|开启|关|开|把|了|吧|请|再|一下|现在|给我|帮我", re.I)
ROOM_WORDS = {w for en, _ in ZH_PLACES for w in en.lower().split()} | {'main', 'room', 'pro'}
ZH_ROOM_WORDS = sorted({zh for _, zh in ZH_PLACES} | set(ZH_ROOMS) | {'的'}, key=len, reverse=True)


def _grounded(house, text, names):
    """The person's words point at these devices (eval, 2026-12-14: "洒水器" switched on a speaker called gambit): a
    word of the device's own name, or a word for its kind. A bare "turn it off" / "再把它关掉" is the device just
    discussed. A room alone is not enough: "the sprinkler in the living room" is not the Living Room TV."""
    text = text or ''
    rest = REFERS_BACK.sub(' ', COMMAND_WORDS.sub(' ', text))
    if not re.sub(r'[\W\d_]+', '', rest):
        return True
    low = text.lower()
    for name in names:
        words = [w for w in re.findall(r'[a-z0-9]+', name.lower()) if len(w) >= 3 and w not in ROOM_WORDS]
        zh = ''.join(re.findall(r'[一-鿿]', name))
        for room in ZH_ROOM_WORDS:
            zh = zh.replace(room, ' ')
        pairs = {run[i:i + 2] for run in zh.split() for i in range(max(1, len(run) - 1))}
        kinds = {k for _, k in getattr(house, 'devices', {}).get(name, [])}
        if not kinds:
            continue  # not in the house's catalog: house.act refuses it itself
        if (any(re.search(rf'\b{re.escape(w)}', low) for w in words) or any(p in text for p in pairs)
                or any(re.search(KIND_WORDS[k], text, re.I) for k in kinds if k in KIND_WORDS)):
            continue
        return False
    return True


def _run_home(house, text, args, follow_up, *, allow_vacuum=True):
    """What Hollie says for a house command. Never anything that touches the garage, alarms, locks, cameras or oven;
    no thermostat changes or vacuum runs from follow-up speech (house.act enforces that with woken=False)."""
    if blocked(text) or any(blocked(str(d)) for d in (args or {}).get('devices', []) or []):
        return PHRASES['home_blocked']
    if house is None:
        return PHRASES['home_unset']
    if not house.ready:
        return PHRASES['home_loading']
    if not allow_vacuum and (args or {}).get('action') in ('start', 'resume', 'clean_rooms'):
        # A late model tool call cannot borrow permission from a newer utterance.
        # Clear vacuum requests run before the model with their own frozen authority.
        return 'Say "Hey Hollie" followed by the cleaning command.'
    if (args or {}).get('action') == 'set_temperature':
        try:
            if 10 <= float(args.get('value')) <= 32:  # Celsius ("调到二十二度"): the thermostat takes °F
                args = {**args, 'value': round(float(args['value']) * 9 / 5 + 32)}
        except (TypeError, ValueError):
            pass
    names = [str(d) for d in (args or {}).get('devices') or []]
    kinds = {k for n in names for _, k in getattr(house, 'devices', {}).get(n, [])}
    if (re.search(r'灯|\blights?\b|\blamps?\b', text or '', re.I) and (args or {}).get('action') in LIGHT_ACTIONS
            and kinds and kinds != {'light'}):
        return 'Which one?'  # a light was asked for: never switch a TV, speaker or projector instead
    if names and (args or {}).get('action') != 'status' and not _grounded(house, text, names):  # reading changes nothing
        return NOT_FOUND['en']
    try:
        said = house.act(args or {}, woken=not follow_up)
    except HouseError:
        return PHRASES['home_down']
    global LAST_LIGHTS
    if (args or {}).get('action') in LIGHT_ACTIONS and kinds == {'light'} and said.startswith(('Turned', 'Set')):
        LAST_LIGHTS = (names, time.monotonic())
    elif (args or {}).get('action') != 'status':  # "it" is now the TV or the heat, not those lights (review)
        LAST_LIGHTS = None
    return said


def resolve_start(start, today):
    s = str(start or '').strip().lower()
    if s == 'tomorrow':
        return today + timedelta(days=1)
    if s in WEEKDAYS:
        return today + timedelta(days=(WEEKDAYS.index(s) - today.weekday()) % 7)
    try:
        return date.fromisoformat(s)
    except ValueError:
        return today


def calendar_context(service, settings, start, days, today, detail=False):
    """The events in the range, as plain lines for the fast brain to answer from."""
    first = resolve_start(start, today)
    try:
        days = min(max(int(days), 1), 14)
    except (TypeError, ValueError):
        days = 1
    events = service.list_range(settings.calendar_id, first, days, settings.timezone)
    if not events.ok:
        return "I couldn't reach the family calendar just now."
    head = (f'Calendar events from {first:%a %Y-%m-%d} for {days} day{"s" if days > 1 else ""} '
            f'(today is {today:%A %Y-%m-%d}; times are local). Answer only from these; if the answer is not here, '
            'say it is not on the calendar. ' + (DETAIL if detail else SUMMARIZE if len(events.events) > 3 else '') + '\n')
    text = head
    for line in calendar_lines(events.events, settings.timezone) or ['No events.']:
        if len((text + line + '\n' + MORE).encode()) > MAX_CALENDAR_BYTES:
            return text + MORE
        text += line + '\n'
    return text


CHECK_BRIDGE = {'en': 'Let me check.', 'zh': '我查一下。'}  # said while weather or the calendar is looked up


def _check(params):
    """The bridge in the question's language: first sound in about a second instead of seven (2026-12-14)."""
    zh = re.search(r'[一-鿿]', _last_user_text(params.context))
    return params.llm.push_frame(TTSSpeakFrame(CHECK_BRIDGE['zh' if zh else 'en'], append_to_context=False))


def _last_user_text(context):
    for m in reversed(context.get_messages()):
        if m.get('role') == 'user' and isinstance(m.get('content'), str):
            return m['content']
    return ''


def register_fast_tools(llm, house, calendar, settings, follow_up, facts=None, status=None,
                        timer=None, arms=None, power_fn=None, architecture=None):
    async def control_home(params):
        said = await asyncio.to_thread(run_home, house, _last_user_text(params.context), params.arguments,
                                       follow_up(), allow_vacuum=False)
        await params.llm.push_frame(TTSSpeakFrame(said))  # Hollie's own words: the model doesn't reword them
        await params.result_callback(said, properties=FunctionCallResultProperties(run_llm=False))

    async def get_calendar(params):
        if not settings.calendar_id or calendar is None:
            await params.result_callback(PHRASES['calendar_unset'])
            return
        today = local_day(0, settings.timezone)
        await _check(params)
        text = await asyncio.to_thread(calendar_context, calendar, settings, params.arguments.get('start', 'today'),
                                       params.arguments.get('days', 1), today,
                                       params.arguments.get('detail') is True)
        await params.result_callback(text)

    places, recent = {}, {}  # place -> coordinates; place -> (when, forecast) for ten minutes

    async def get_weather(params):
        place = str(params.arguments.get('place') or '').strip()
        if not place or place.lower() in NOT_PLACES or place.lower() in WEEKDAYS:
            place = settings.home_location
        if not place:
            await params.result_callback("I don't know where home is yet.")
            return
        when, text = recent.get(place, (float('-inf'), ''))  # never looked up (the clock starts at boot, not at 0)
        if time.monotonic() - when > 600:
            await _check(params)
            text = await asyncio.to_thread(weather_context, place, fetch_json, local_day(0, settings.timezone), places)
            if text.startswith('Weather for'):
                recent[place] = (time.monotonic(), text)
        await params.result_callback(text)

    async def arm_training_help(params):
        topic = (params.arguments or {}).get('topic', 'all')
        text = await asyncio.to_thread(arm_training_context, topic)
        await params.result_callback(text)

    async def get_status(params):
        zh = bool(re.search(r'[一-鿿]', _last_user_text(params.context)))
        lang = 'zh' if zh else 'en'
        topic = str((params.arguments or {}).get('topic') or 'status').strip().lower()
        if topic == 'architecture':
            from .health import architecture_report
            text = architecture(lang) if architecture is not None else architecture_report(lang=lang)
        else:
            text = status(lang) if status is not None else ('系统状态正常。' if zh else 'All systems look good.')
        await params.result_callback(text)

    async def add_calendar_event(params):
        zh = bool(re.search(r'[一-鿿]', _last_user_text(params.context)))
        if follow_up():
            said = '这个要先叫一声“Hey Hollie”。' if zh else 'Say "Hey Hollie" first to add a calendar event.'
            await params.llm.push_frame(TTSSpeakFrame(said))
            await params.result_callback(said, properties=FunctionCallResultProperties(run_llm=False))
            return
        if not settings.calendar_id or calendar is None:
            said = PHRASES['calendar_unset']
            await params.llm.push_frame(TTSSpeakFrame(said))
            await params.result_callback(said, properties=FunctionCallResultProperties(run_llm=False))
            return
        args = params.arguments or {}
        title = str(args.get('title') or '').strip()
        day = resolve_start(args.get('date', 'today'), local_day(0, settings.timezone))
        raw_time = str(args.get('start_time') or '').strip()
        m = re.fullmatch(r'(\d{1,2}):(\d{2})', raw_time)
        if not title or not m:
            said = '请告诉我事件名称和开始时间。' if zh else 'Please tell me the event title and start time.'
            await params.result_callback(said)
            return
        hour, minute = int(m.group(1)), int(m.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            await params.result_callback('时间格式不对。' if zh else 'That start time does not look valid.')
            return
        dur = int(args.get('duration_minutes') or 60)
        dur = max(15, min(480, dur))
        zone = ZoneInfo(settings.timezone)
        start_dt = datetime.combine(day, dtime(hour, minute), zone)
        end_dt = start_dt + timedelta(minutes=dur)
        res = await asyncio.to_thread(calendar.create_event, settings.calendar_id, title, start_dt, end_dt,
                                      settings.timezone)
        if res.get('ok'):
            said = (f'已经把“{title}”添加到{day:%m月%d日}{hour:02d}:{minute:02d}的日历里了。' if zh
                    else f'Added "{title}" to the calendar on {day:%A %B %d} at {start_dt:%I:%M %p}.'.replace(' 0', ' '))
        elif res.get('error') == 'calendar_write_not_authorized':
            said = ('我的日历目前只有只读权限，需要重新授权写入权限后才能添加日程。' if zh
                    else 'My calendar access is read-only right now, so please re-authorize write access before I can add events.')
        else:
            said = '抱歉，我现在无法写入日历。' if zh else "Sorry, I couldn't add that to the calendar right now."
        await params.llm.push_frame(TTSSpeakFrame(said))
        await params.result_callback(said, properties=FunctionCallResultProperties(run_llm=False))

    async def shopping_list(params):
        zh = bool(re.search(r'[一-鿿]', _last_user_text(params.context)))
        if house is None:
            said = '智能家居还没连接，暂时用不了购物清单。' if zh else "Home Assistant isn't connected, so I can't reach the shopping list."
            await params.result_callback(said)
            return
        args = params.arguments or {}
        action = str(args.get('action') or 'list').strip().lower()
        item = str(args.get('item') or '').strip()
        try:
            res = await asyncio.to_thread(house.shopping_list, action, item)
        except Exception:
            said = '抱歉，现在连不上购物清单。' if zh else "Sorry, I couldn't reach the shopping list right now."
            await params.result_callback(said)
            return
        if action == 'list':
            if not res:
                said = '购物清单现在是空的。' if zh else 'Your shopping list is empty.'
            elif zh:
                said = f'购物清单上有：{ "、".join(res) }。'
            else:
                said = f"On your shopping list: {', '.join(res)}."
        elif action == 'add':
            said = (f'已把{res}加入购物清单。' if zh else f'Added {res} to your shopping list.') if res else (
                '要加什么到购物清单？' if zh else 'What should I add to the shopping list?')
        else:
            said = (f'已把{res}从购物清单移除了。' if zh else f'Removed {res} from your shopping list.') if res else (
                '要移除哪一项？' if zh else 'What should I remove from the shopping list?')
        await params.llm.push_frame(TTSSpeakFrame(said))
        await params.result_callback(said, properties=FunctionCallResultProperties(run_llm=False))

    async def house_check(params):
        from .health import battery_report, mini_power_status
        zh = bool(re.search(r'[一-鿿]', _last_user_text(params.context)))
        lang = 'zh' if zh else 'en'
        scope = str((params.arguments or {}).get('scope') or 'all').strip().lower()
        if scope == 'batteries':
            text = await asyncio.to_thread(battery_report, house, power_fn or mini_power_status, lang)
            await params.result_callback(text)
            return
        parts = []
        if house is not None:
            try:
                snap = await asyncio.to_thread(house.house_check)
            except Exception:
                snap = None
            if snap is not None:
                if scope in ('all', 'lights'):
                    on = snap['lights_on']
                    if zh:
                        parts.append(f'开着的灯有：{"、".join(on)}' if on else '所有灯都关着')
                    else:
                        parts.append(f"Lights on: {', '.join(on)}" if on else 'All lights are off')
                if scope in ('all', 'garage') and snap['covers']:
                    if zh:
                        parts.append('，'.join(f'{n}是{s}' for n, s in snap['covers']))
                    else:
                        parts.append(', '.join(f'{n} is {s}' for n, s in snap['covers']))
                if scope in ('all', 'alarm') and snap['alarms']:
                    if zh:
                        parts.append('，'.join(f'{n}状态是{s}' for n, s in snap['alarms']))
                    else:
                        parts.append(', '.join(f'{n} is {s.replace("_", " ")}' for n, s in snap['alarms']))
                if scope == 'all' and snap['locks']:
                    parts.append(', '.join(f'{n} is {s}' for n, s in snap['locks']))
        if scope == 'all':
            batt = await asyncio.to_thread(battery_report, house, power_fn or mini_power_status, lang)
            parts.append(batt.rstrip('.。'))
        if not parts:
            text = '现在连不上智能家居。' if zh else "I can't reach Home Assistant right now."
        else:
            text = ('。'.join(parts) + '。') if zh else ('. '.join(parts) + '.')
        await params.result_callback(text)

    async def daily_briefing(params):
        zh = bool(re.search(r'[一-鿿]', _last_user_text(params.context)))
        lang = 'zh' if zh else 'en'
        await _check(params)
        today = local_day(0, settings.timezone)
        sections = []
        if settings.home_location:
            w = await asyncio.to_thread(weather_context, settings.home_location, fetch_json, today, places)
            sections.append(w)
        if settings.calendar_id and calendar is not None:
            c = await asyncio.to_thread(calendar_context, calendar, settings, 'today', 1, today, False)
            sections.append(c)
        if timer is not None:
            tsum = timer.summary(lang)
            if tsum:
                sections.append(tsum)
        if house is not None:
            try:
                snap = await asyncio.to_thread(house.house_check)
                open_covers = [n for n, s in snap['covers'] if s != 'closed']
                if open_covers:
                    sections.append(f"Alert: {', '.join(open_covers)} currently open.")
            except Exception:
                pass
        await params.result_callback('\n'.join(sections) or 'Nothing scheduled for today.')

    async def control_arm(params):
        zh = bool(re.search(r'[一-鿿]', _last_user_text(params.context)))
        lang = 'zh' if zh else 'en'
        action = str((params.arguments or {}).get('action') or 'status').strip().lower()
        if arms is None:
            said = '机械臂还没配置好。' if zh else "My arm controller isn't configured."
        else:
            said = await asyncio.to_thread(arms.run, action, not follow_up(), lang)
        await params.llm.push_frame(TTSSpeakFrame(said))
        await params.result_callback(said, properties=FunctionCallResultProperties(run_llm=False))

    async def remember(params):
        if facts is None:
            said = "I can't remember things yet."
        else:
            said = await asyncio.to_thread(remember_tool, facts, params.arguments, follow_up(),
                                           _last_user_text(params.context))
        await params.llm.push_frame(TTSSpeakFrame(said))  # the stored outcome, not the model's paraphrase
        await params.result_callback(said, properties=FunctionCallResultProperties(run_llm=False))

    llm.register_function('control_home', control_home)
    llm.register_function('remember', remember)
    llm.register_function('get_weather', get_weather)
    llm.register_function('get_calendar', get_calendar)
    llm.register_function('add_calendar_event', add_calendar_event)
    llm.register_function('shopping_list', shopping_list)
    llm.register_function('house_check', house_check)
    llm.register_function('daily_briefing', daily_briefing)
    llm.register_function('arm_training_help', arm_training_help)
    llm.register_function('get_status', get_status)
    llm.register_function('control_arm', control_arm)
