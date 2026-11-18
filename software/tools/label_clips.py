"""Pre-fill labels.jsonl for an evaluation or record-only session so the owner only has to confirm or edit.

Usage: python -m tools.label_clips <session-dir>
Handles either:
- a SessionRecorder directory (mic.wav, optional speaker.wav, events.jsonl): slices per-turn WAVs + side-by-side
  .speaker.wav files into clips/ and pre-fills labels.jsonl from the recorded events and transcripts; or
- a directory of per-clip WAVs (with optional heard.jsonl): pre-fills labels.jsonl for any unlabelled clips.
"""
import argparse
import json
from pathlib import Path
import sys
import wave

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hollie_assistant.service import STT_NOISE  # noqa: E402
from hollie_pipecat.directed import FILLERS, _plain  # noqa: E402
from hollie_pipecat.turns import is_stop  # noqa: E402

RATE = 16000


def _read_wav(path):
    with wave.open(str(path), 'rb') as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


def _write_wav(path, samples):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.asarray(samples, dtype=np.int16).tobytes())


def _speech_end_s(samples, threshold=250):
    idx = np.where(np.abs(samples) > threshold)[0]
    return round((int(idx[-1]) + 1) / RATE, 2) if len(idx) else None


def _guess_for_hollie(text, follow_up):
    plain = _plain(text or '')
    if not follow_up:
        return bool(plain)
    return bool(plain) and plain not in STT_NOISE and plain not in FILLERS


def _slice_session_recorder(session_dir):
    mic = _read_wav(session_dir / 'mic.wav')
    spk_path = session_dir / 'speaker.wav'
    spk = _read_wav(spk_path) if spk_path.exists() else None
    events = [json.loads(l) for l in (session_dir / 'events.jsonl').read_text().splitlines() if l.strip()]

    turns, cur = [], None
    bot_speaking, follow_up = False, False
    for ev in events:
        name, t = ev.get('event'), float(ev.get('mic_s', 0.0))
        if name == 'BotStartedSpeakingFrame':
            bot_speaking = True
        elif name == 'BotStoppedSpeakingFrame':
            bot_speaking, follow_up = False, True
        elif name == 'wake':
            if cur is None:
                cur = {'start_s': max(0.0, t - 0.5), 'end_s': t + 1.0, 'follow_up': False,
                       'bot_speaking': bot_speaking, 'texts': [], 'interrupt_at_s': t if bot_speaking else None}
            else:
                cur['follow_up'] = False
                if bot_speaking and cur['interrupt_at_s'] is None:
                    cur['interrupt_at_s'] = t
            follow_up = False
        elif name in ('VADUserStartedSpeakingFrame', 'UserStartedSpeakingFrame'):
            if cur is None:
                cur = {'start_s': max(0.0, t - 0.5), 'end_s': t + 1.0, 'follow_up': follow_up,
                       'bot_speaking': bot_speaking, 'texts': [], 'interrupt_at_s': None}
        elif name == 'TranscriptionFrame':
            if cur is None:
                cur = {'start_s': max(0.0, t - 2.0), 'end_s': t, 'follow_up': follow_up,
                       'bot_speaking': bot_speaking, 'texts': [], 'interrupt_at_s': None}
            txt = ev.get('text', '')
            cur['texts'].append(txt)
            cur['end_s'] = max(cur['end_s'], t)
            if cur['bot_speaking'] and is_stop(txt) and cur['interrupt_at_s'] is None:
                cur['interrupt_at_s'] = t
        elif name in ('VADUserStoppedSpeakingFrame', 'UserStoppedSpeakingFrame') and cur is not None:
            cur['end_s'] = max(cur['end_s'], t)
            if name == 'UserStoppedSpeakingFrame':
                turns.append(cur)
                cur = None
    if cur is not None:
        turns.append(cur)

    rows = []
    clips_dir = session_dir / 'clips'
    for i, turn in enumerate(turns, 1):
        s0 = int(turn['start_s'] * RATE)
        s1 = min(len(mic), int((turn['end_s'] + 3.5) * RATE))
        clip_rel = f'clips/clip-{i:03d}.wav'
        _write_wav(session_dir / clip_rel, mic[s0:s1])
        spk_rel = None
        if spk is not None and len(spk) > s0:
            spk_slice = spk[s0:min(len(spk), s1)]
            if len(spk_slice) < (s1 - s0):
                spk_slice = np.pad(spk_slice, (0, (s1 - s0) - len(spk_slice)))
            spk_rel = f'clips/clip-{i:03d}.speaker.wav'
            _write_wav(session_dir / spk_rel, spk_slice)
        transcript = ' '.join(t.strip() for t in turn['texts'] if t.strip()).strip()
        for_hollie = _guess_for_hollie(transcript, turn['follow_up'])
        q_end = round(turn['end_s'] - turn['start_s'], 2) if for_hollie and turn['interrupt_at_s'] is None else None
        intr = round(turn['interrupt_at_s'] - turn['start_s'], 2) if turn['interrupt_at_s'] is not None else None
        rows.append({
            'clip': clip_rel,
            'speaker_clip': spk_rel,
            'follow_up': turn['follow_up'],
            'bot_speaking': turn['bot_speaking'],
            'for_hollie': for_hollie,
            'question_end_s': q_end,
            'interrupt_at_s': intr,
            'transcript': transcript,
            'confirmed': False,
        })
    return rows


def label_session(session_dir):
    session_dir = Path(session_dir)
    labels_path = session_dir / 'labels.jsonl'
    existing = {}
    if labels_path.exists():
        for line in labels_path.read_text().splitlines():
            if line.strip():
                obj = json.loads(line)
                existing[obj['clip']] = obj

    if (session_dir / 'mic.wav').exists() and (session_dir / 'events.jsonl').exists() and not existing:
        rows = _slice_session_recorder(session_dir)
    else:
        heard = {}
        if (session_dir / 'heard.jsonl').exists():
            for line in (session_dir / 'heard.jsonl').read_text().splitlines():
                if line.strip():
                    h = json.loads(line)
                    heard[h['file']] = h.get('text', '')
        rows = list(existing.values())
        for wav in sorted(session_dir.glob('*.wav')):
            if wav.name in ('mic.wav', 'speaker.wav') or wav.name.endswith('.speaker.wav') or wav.name in existing:
                continue
            spk = wav.with_name(f'{wav.stem}.speaker.wav')
            transcript = heard.get(wav.name, '')
            samples = _read_wav(wav)
            for_hollie = _guess_for_hollie(transcript, False)
            rows.append({
                'clip': wav.name,
                'speaker_clip': spk.name if spk.exists() else None,
                'follow_up': False,
                'bot_speaking': False,
                'for_hollie': for_hollie,
                'question_end_s': _speech_end_s(samples) if for_hollie else None,
                'interrupt_at_s': None,
                'transcript': transcript,
                'confirmed': False,
            })

    labels_path.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
    return rows


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('session_dir', type=Path)
    args = p.parse_args(argv)
    rows = label_session(args.session_dir)
    print(f'wrote {len(rows)} labels to {args.session_dir / "labels.jsonl"}')


if __name__ == '__main__':
    main()
