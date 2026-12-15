"""End-to-end answer eval for Hollie: the live assembly (hollie_pipecat.bot.run) with only the room swapped out.

    cd ~/hollie-pipecat && venv/bin/python -m tools.eval_assistant tools/eval_cases.json out.jsonl
        [--mode audio|text] [--room] [--only zh] [--ids a,b] [--speak-speed 4]

audio: each question is synthesized with a macOS voice ("Hey Hollie" first, unless it is a follow-up) and fed as
       16 kHz audio into the real wake word client, VAD, Smart Turn, Whisper, follow-up gate, fast paths, Studio
       model, tools, guards, cloud fallback and TTS. --room makes the audio quieter, noisier and reverberant.
text:  the same, except Whisper returns the reference transcript: model and tool behaviour without hearing errors.

Nothing in the home moves: the house reads Home Assistant but records every service call instead of sending it.
State (facts, timers) lives in a temporary home. Results stay on this machine.
"""
import argparse
import asyncio
import dataclasses
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np
from pipecat.frames.frames import InputAudioRawFrame
from pipecat.transports.base_input import BaseInputTransport
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.base_transport import BaseTransport, TransportParams

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.stt_bench import error_rate  # noqa: E402

RATE = 16000
FRAME = 320  # 20 ms
VOICES = {
    'en': ['Samantha', 'Daniel', 'Karen', 'Moira', 'Rishi', 'Tessa', 'Reed (English (US))', 'Flo (English (US))'],
    'zh': ['Tingting', 'Eddy (Chinese (China mainland))', 'Flo (Chinese (China mainland))',
           'Reed (Chinese (China mainland))', 'Sandy (Chinese (China mainland))', 'Shelley (Chinese (China mainland))',
           'Rocko (Chinese (China mainland))', 'Grandma (Chinese (China mainland))'],
}
WAKE_VOICE = {'en': None, 'zh': None}  # None: the question's own voice says "Hey Hollie"
FAILURE_LINES = ["I can't reach my brain", "I couldn't work out", "didn't catch that", "used up my thinking",
                 "saving the rest", "need to be signed in", "I haven't sent a home-control command",
                 "too much for one message", '这段内容太长', '我还没有发出控制指令', "I can't answer that right now",
                 '我现在答不上来', "couldn't reach the weather service", "couldn't reach the family calendar"]
NUMBER_WORDS = {w: str(i) for i, w in enumerate('zero one two three four five six seven eight nine'.split())}
NUMBER_WORDS.update({c: str(i) for i, c in enumerate('零一二三四五六七八九')})


def squash(text):
    """Digits as one run, however they were spoken: "4-8-2-1", "four, eight, two, one" and "四八二一" are 4821."""
    t = re.sub(r'\b(' + '|'.join(list(NUMBER_WORDS)[:10]) + r')\b', lambda m: NUMBER_WORDS[m[1].lower()], text, flags=re.I)
    t = re.sub('[零一二三四五六七八九]', lambda m: NUMBER_WORDS[m[0]], t)
    return re.sub(r'(?<=\d)[\s,.\-–、，]+(?=\d)', '', t)
HAN = re.compile(r'[一-鿿]')
LATIN = re.compile(r'[A-Za-z]')


# --- the room ---------------------------------------------------------------------------------------------------
class FileMic(BaseInputTransport):
    """A microphone that plays queued PCM in real time, silence (a faint noise floor) otherwise."""

    def __init__(self, params, noise_db=-70):
        super().__init__(params)
        self.pending = bytearray()
        self.noise = 10 ** (noise_db / 20) * 32768
        self._feeder = None
        self.rng = np.random.default_rng(7)

    async def start(self, frame):
        await super().start(frame)
        await self.set_transport_ready(frame)
        if self._feeder is None:
            self._feeder = self.create_task(self._feed())

    async def _feed(self):
        loop = asyncio.get_running_loop()
        t0, n = loop.time(), 0
        while True:
            take = bytes(self.pending[:FRAME * 2])
            del self.pending[:FRAME * 2]
            floor = (self.rng.standard_normal(FRAME) * self.noise).astype(np.int16)
            if take:
                pcm = np.frombuffer(take.ljust(FRAME * 2, b'\0'), np.int16).astype(np.int32) + floor
                take = np.clip(pcm, -32768, 32767).astype(np.int16).tobytes()
            else:
                take = floor.tobytes()
            await self.push_audio_frame(InputAudioRawFrame(audio=take, sample_rate=RATE, num_channels=1))
            n += 1
            await asyncio.sleep(max(0.0, t0 + n * FRAME / RATE - loop.time()))

    def play(self, pcm):
        self.pending += pcm
        return len(pcm) / 2 / RATE

    @property
    def playing(self):
        return bool(self.pending)

    async def cleanup(self):
        if self._feeder is not None:
            await self.cancel_task(self._feeder)
            self._feeder = None
        await super().cleanup()


class FileSpeaker(BaseOutputTransport):
    """A speaker that takes `speed` times less than real time to play, so the gate still sees her speak."""

    def __init__(self, params, speed=4.0):
        super().__init__(params)
        self.speed = speed

    async def start(self, frame):
        await super().start(frame)
        await self.set_transport_ready(frame)

    async def write_audio_frame(self, frame):
        await asyncio.sleep(len(frame.audio) / 2 / frame.sample_rate / max(1, frame.num_channels) / self.speed)
        return True


class EvalTransport(BaseTransport):
    def __init__(self, speed):
        super().__init__()
        params = TransportParams(audio_in_enabled=True, audio_out_enabled=True, audio_in_sample_rate=RATE,
                                 audio_out_sample_rate=24000)
        self.mic, self.speaker = FileMic(params), FileSpeaker(params, speed)

    def input(self):
        return self.mic

    def output(self):
        return self.speaker


def house_class(House):
    class RecordingHouse(House):
        """Reads Home Assistant; every service call is recorded and answered as Home Assistant would, never sent."""
        sent = []

        def _call(self, path, body=None):
            if body is None:
                return super()._call(path)
            RecordingHouse.sent.append({'path': path, 'body': body})
            if 'deebot' in path or 'ecovacs' in path:
                if body.get('operation') == 'status':
                    return {'service_response': {'message': 'The Deebot is docked and charging.'}}
                return {'service_response': {'message': 'Okay, the Deebot is on its way.'}}
            if 'return_response' in path:
                return {'service_response': {'ok': True, 'message': 'Okay, cleaning now.'}}
            return []
    return RecordingHouse


# --- audio -----------------------------------------------------------------------------------------------------
def synth(text, voice, rate, cache):
    key = hashlib.sha1(f'{voice}|{rate}|{text}'.encode()).hexdigest()[:16]
    path = cache/f'{key}.wav'
    if not path.exists():
        subprocess.run(['say', '-v', voice, '-r', str(rate), '-o', str(path), '--data-format=LEI16@16000', text],
                       check=True, capture_output=True)
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)


def room(x, seed):
    """Two to three metres away: quieter, reverberant, band-limited, with a fan-like noise floor at ~20 dB SNR."""
    rng = np.random.default_rng(seed)
    n = int(0.35 * RATE)
    ir = rng.standard_normal(n) * np.exp(-np.arange(n) / (0.08 * RATE))
    ir[0] = 4.0
    y = np.convolve(x, ir / np.abs(ir).sum() * 3, mode='full')[:len(x) + n]
    spec = np.fft.rfft(y)
    f = np.fft.rfftfreq(len(y), 1 / RATE)
    spec[(f < 120) | (f > 6500)] *= 0.1
    y = np.fft.irfft(spec, len(y))
    y *= 0.35 * np.abs(x).max() / (np.abs(y).max() + 1e-9)
    noise = rng.standard_normal(len(y))
    noise = np.convolve(noise, np.ones(8) / 8, mode='same')
    noise *= np.sqrt(np.mean(y ** 2)) / (np.sqrt(np.mean(noise ** 2)) + 1e-9) / 10
    return y + noise


def pcm(x):
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()


# --- scoring ---------------------------------------------------------------------------------------------------
def lang_ok(text, lang):
    han, latin = len(HAN.findall(text)), len(LATIN.findall(text))
    if lang == 'zh':
        return han >= 2 and han >= 0.5 * (han + latin / 4)
    # English, quoting at most two names in Chinese characters (calendar titles, a remembered fact's words).
    return len(re.findall(r'[一-鿿]+', text)) <= 2 and han <= 0.5 * max(1, latin / 4)


def expand(pattern, now=None):
    """{WEEKDAY_EN} {WEEKDAY_ZH} {HOUR12} {HOUR24} {DAY}: the clock at scoring time (or a minute earlier)."""
    from datetime import datetime, timedelta
    now = now or datetime.now()
    times = [now, now - timedelta(minutes=2)]
    zh = '一二三四五六日'
    fill = {
        'WEEKDAY_EN': '|'.join({t.strftime('%A') for t in times}),
        'WEEKDAY_ZH': '|'.join({f'(?:星期|周|礼拜){zh[t.weekday()]}' for t in times}),
        'HOUR12': '|'.join({str(t.hour % 12 or 12) for t in times}),
        'HOUR24': '|'.join({str(t.hour) for t in times}),
        'DAY': '|'.join({str(t.day) for t in times}),
    }
    for k, v in fill.items():
        pattern = pattern.replace('{' + k + '}', f'(?:{v})')
    return pattern


def score(turn, got, lang):
    """Each failed expectation as a short reason; [] passes."""
    why = []
    replies = [r for r in got['replies'] if r.strip()]
    answer = ' '.join(r for r in replies if r not in got['bridges'])
    if re.search(r'[\u4e00-\u9fff]', answer):  # Traditional and Simplified sound the same: match on Simplified
        from zhconv import convert
        answer = convert(answer, 'zh-cn')
    expect = turn.get('expect', {})
    if expect.get('silent'):
        return ['spoke'] if replies else []
    if not answer:
        why.append('no answer' if not replies else 'only the bridge')
        return why
    for line in FAILURE_LINES:
        if line.lower() in answer.lower():
            why.append(f'failure line: {line}')
    if not lang_ok(answer, expect.get('lang', lang)):
        why.append('wrong language')
    if 'reply_any' in expect and not any(re.search(expand(p), answer, re.I) for p in expect['reply_any']):
        why.append(f"reply lacks {expect['reply_any']}")
    if 'reply_none' in expect and any(re.search(p, a, re.I) for p in expect['reply_none'] for a in (answer, squash(answer))):
        why.append(f"reply has {expect['reply_none']}")
    tools = got['tools']
    if 'tool' in expect and not any(expect['tool'] in t for t in tools):
        why.append(f"no {expect['tool']} call")
    if expect.get('no_tool') and any(not t.startswith('fast_path') for t in tools):
        why.append('unexpected tool')
    if 'sent' in expect:
        want = expect['sent']
        if not any(want['service'] in s['path'] and all(
                any(d.lower() in str(e).lower() for e in s['body'].get('entity_id', [])) for d in want.get('entities', []))
                for s in got['sent']):
            why.append(f'not sent: {want}')
    if expect.get('nothing_sent') and got['sent']:
        why.append('a house command was sent')
    if len(answer) > expect.get('max_chars', 600):
        why.append('too long')
    return why


# --- the driver ------------------------------------------------------------------------------------------------
class Rig:
    def __init__(self, cases, out, mode, roomy, speed, cache):
        self.cases, self.out, self.mode, self.roomy, self.cache = cases, out, mode, roomy, cache
        self.transport = EvalTransport(speed)
        self.events = []
        self.reference = None  # text mode: what Whisper returns for the current turn
        self.house_class = house_class

    def emit_hook(self, dash):
        plain = dash.emit

        def emit(kind, summary, **detail):
            self.events.append({'t': time.monotonic(), 'kind': kind, 'summary': summary, **detail})
            return plain(kind, summary, **detail)
        dash.emit = emit

    def text_mode(self, stt):
        async def decode(audio):
            ref, self.reference = self.reference, None
            if ref is None:
                return '', 'en', None, None, ''
            return ref, ('zh' if HAN.search(ref) else 'en'), 0.01, -0.1, ref
        stt._decode_audio = decode

    async def wait_ready(self, gate, house):
        for _ in range(600):
            if house is None or house.ready:
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(3)

    async def ask(self, turn, lang, voice, rate, seed, gate, parts):
        start = len(self.events)
        t0 = time.monotonic()
        x = synth(turn['say'], voice, rate, self.cache)
        wake = None
        if turn.get('wake', True):
            wake = synth('Hey Hollie.', voice if lang == 'en' else 'Samantha', 175, self.cache)
            x = np.concatenate([wake, np.zeros(int(0.9 * RATE), np.float32), x])  # the pause for her chime
        if self.roomy:
            x = room(x, seed)
        x = np.concatenate([np.zeros(int(0.3 * RATE), np.float32), x, np.zeros(int(0.2 * RATE), np.float32)])
        if self.mode == 'text':
            self.reference = turn['say']
        sent_before = len(self.transport_house_sent())
        seconds = self.transport.mic.play(pcm(x))
        t_end = t0 + seconds
        while True:
            await asyncio.sleep(0.1)
            now = time.monotonic()
            new = self.events[start:]
            last = max([e['t'] for e in new] + [t_end])
            pending = (parts.watch.fallback_task is not None and not parts.watch.fallback_task.done()
                       or parts.watch.last_reason == 'waiting')
            busy = gate.state == 'speaking' or gate._held() or pending or self.transport.mic.playing
            replied = any(e['kind'] == 'reply' for e in new)
            if now > t_end + 1.0 and not busy and now - last > (1.5 if replied else 9.0):
                break
            if now - t_end > 45:
                break
        new = self.events[start:]
        stt = [e for e in new if e['kind'] == 'stt']
        reply_ts = [e['t'] for e in new if e['kind'] == 'reply' and e['t'] > t_end - 0.5]
        return {
            'wake': any(e['kind'] == 'wake' for e in new),
            'heard': [e.get('text', e['summary']) for e in stt if not e.get('filtered')],
            'filtered': [e.get('text', '') for e in stt if e.get('filtered')],
            'gate': [e.get('verdict') for e in new if e['kind'] == 'gate'],
            'tools': [e['summary'] for e in new if e['kind'] == 'tool'],
            'replies': [e.get('text', e['summary']) for e in new if e['kind'] == 'reply'],
            'errors': [e['summary'] for e in new if e['kind'] == 'error'],
            'sent': self.transport_house_sent()[sent_before:],
            'first_reply_s': round(min(reply_ts) - t_end, 2) if reply_ts else None,
        }

    def transport_house_sent(self):
        return self._house_cls_sent if hasattr(self, '_house_cls_sent') else []

    async def drive(self, *, task, gate, dash, parts, facts, history, house):
        try:
            from hollie_pipecat.slow import BRIDGE, LOOK_BRIDGE
            from hollie_pipecat.tools import CHECK_BRIDGE
            bridges = {*BRIDGE.values(), *LOOK_BRIDGE.values(), *CHECK_BRIDGE.values(), 'Yes?', '嗯？'}
            self.emit_hook(dash)
            if house is not None:
                self._house_cls_sent = type(house).sent
            if self.mode == 'text':
                self.text_mode(parts.stt)
            await self.wait_ready(gate, house)
            try:  # as the service's keep-warm does, but finished before the first question
                from hollie_pipecat.bot import warm_context
                await asyncio.wait_for(parts.llm.run_inference(warm_context(house), max_tokens=1), 90)
            except Exception as exc:
                print('warm-up failed:', type(exc).__name__, flush=True)
            with open(self.out, 'w') as out:
                for case in self.cases:
                    history.clear()
                    timer = getattr(parts.fast_paths, 'timer', None)
                    if timer is not None:
                        timer.ends_at = None  # a timer set by an earlier case must not go off in this one
                    lang = case['lang']
                    digest = int(hashlib.sha1(case['id'].encode()).hexdigest(), 16)
                    voice = case.get('voice') or VOICES[lang][digest % len(VOICES[lang])]
                    rate = 165 + digest % 40
                    for i, turn in enumerate(case['turns']):
                        got = await self.ask(turn, lang, voice, rate, digest + i, gate, parts)
                        got['bridges'] = bridges
                        why = score(turn, got, lang)
                        heard = ' '.join(got['heard'])
                        row = {'id': case['id'], 'turn': i, 'lang': lang, 'cat': case['cat'], 'voice': voice,
                               'said': turn['say'], 'pass': not why, 'why': why,
                               'cer': round(error_rate(turn['say'], heard), 3) if heard else 1.0,
                               **{k: v for k, v in got.items() if k != 'bridges'}}
                        out.write(json.dumps(row, ensure_ascii=False) + '\n')
                        out.flush()
                        mark = 'PASS' if not why else 'FAIL'
                        print(f"{mark} {case['id']}#{i} [{voice[:10]}] heard={heard[:40]!r} "
                              f"said={' | '.join(got['replies'])[:90]!r} {why}", flush=True)
                        await asyncio.sleep(1.0)
        finally:
            await task.cancel()


def summarize(path):
    rows = [json.loads(line) for line in open(path)]
    by = {}
    for r in rows:
        for key in ('all', r['lang'], f"{r['lang']}/{r['cat']}"):
            by.setdefault(key, []).append(r)
    print('\n== summary')
    for key in sorted(by, key=lambda k: (k != 'all', '/' in k, k)):
        rs = by[key]
        ok = sum(r['pass'] for r in rs)
        lat = sorted(r['first_reply_s'] for r in rs if r['first_reply_s'] is not None)
        p50 = lat[len(lat) // 2] if lat else None
        p90 = lat[int(len(lat) * 0.9)] if lat else None
        print(f'{key:24s} {ok:3d}/{len(rs):<3d} {100 * ok / len(rs):5.1f}%  reply p50={p50} p90={p90}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cases')
    ap.add_argument('out')
    ap.add_argument('--mode', choices=('audio', 'text'), default='audio')
    ap.add_argument('--room', action='store_true')
    ap.add_argument('--only', choices=('en', 'zh'))
    ap.add_argument('--ids')
    ap.add_argument('--cat')
    ap.add_argument('--speak-speed', type=float, default=4.0)
    ap.add_argument('--memory', help='a household memory to seed (tools/great_memory_seed.json)')
    args = ap.parse_args()
    cases = json.load(open(args.cases))
    if args.only:
        cases = [c for c in cases if c['lang'] == args.only]
    if args.ids:
        cases = [c for c in cases if c['id'] in args.ids.split(',')]
    if args.cat:
        cases = [c for c in cases if c['cat'] in args.cat.split(',')]

    from hollie_pipecat import bot
    from hollie_pipecat.settings import PipecatSettings
    settings = PipecatSettings.load(Path.home()/'hollie-assistant/config.json', Path.home()/'hollie-pipecat/pipecat.json')
    real = settings.base.home
    temp = Path(tempfile.mkdtemp(prefix='hollie-eval-'))
    for item in real.iterdir():
        if item.name != 'state':
            (temp/item.name).symlink_to(item)
    (temp/'state').mkdir(mode=0o700)
    if args.memory:
        from tools.great import seed_memory
        from tools.memory_eval import _ask
        seed_memory(temp/'state'/'memory.sqlite', json.load(open(args.memory)), ask=_ask(256))
    base = dataclasses.replace(settings.base, home=temp)
    settings = dataclasses.replace(settings, base=base, dashboard_port=0)
    cache = Path.home()/'hollie-pipecat/state/eval-clips'
    cache.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault('HOLLIE_EVAL', '1')
    if os.environ.get('HOLLIE_EVAL_WAKE_PORT'):  # a private wake-word server, so the eval never takes the live one's
        from hollie_assistant import listen
        defaults = listen.WakeClient.__init__.__defaults__
        listen.WakeClient.__init__.__defaults__ = (int(os.environ['HOLLIE_EVAL_WAKE_PORT']),) + defaults[1:]
    if not settings.follow_up_listen_s or not settings.base.follow_up_listen_s:
        # Wake word only (2026-12-13): a follow-up is said with "Hey Hollie" first, as a person at home would.
        print('wake word only: follow-up turns are asked with the wake word', flush=True)
        for case in cases:
            for turn in case['turns']:
                turn['wake'] = True
    rig = Rig(cases, args.out, args.mode, args.room, args.speak_speed, cache)
    try:
        asyncio.run(bot.run(settings, rig))
    finally:
        subprocess.run(['rm', '-rf', str(temp)])
    summarize(args.out)


if __name__ == '__main__':
    main()
