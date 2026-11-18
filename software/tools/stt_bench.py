"""Compare speech-to-text models on real recordings: error rate against a reference, speed and memory.

    python tools/stt_bench.py <wav-dir> --models mlx-community/whisper-small-mlx,mlx-community/whisper-large-v3-turbo-q4
        [--reference reference.jsonl] [--write-reference reference.jsonl]

The reference is {"file", "text"} per line: the owner's confirmed transcripts, or a bigger model's output
(--write-reference with a single, larger model). English is scored by word error rate, Mandarin by character error rate.
Prints one line per model; transcripts stay on this machine (written next to the clips only with --write-reference).
"""
import argparse
import json
from pathlib import Path
import re
import resource
import sys
import time
import wave

import numpy as np


def _tokens(text):
    text = re.sub(r"[^\w\s']", ' ', text.lower())
    if re.search(r'[一-鿿]', text):  # Mandarin: characters (English words inside stay whole)
        return re.findall(r'[一-鿿]|[a-z0-9\']+', text)
    return text.split()


def error_rate(reference, hypothesis):
    """Edit distance over words (or Chinese characters) divided by the reference length."""
    r, h = _tokens(reference), _tokens(hypothesis)
    if not r:
        return 0.0 if not h else 1.0
    row = list(range(len(h) + 1))
    for i, a in enumerate(r, 1):
        prev, row[0] = row[0], i
        for j, b in enumerate(h, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (a != b))
    return row[-1] / len(r)


def is_mandarin(text):
    return bool(re.search(r'[一-鿿]', text))


def load(path):
    with wave.open(str(path)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0


def main(argv=None):
    a = argparse.ArgumentParser()
    a.add_argument('wav_dir')
    a.add_argument('--models', required=True)
    a.add_argument('--reference')
    a.add_argument('--write-reference')
    args = a.parse_args(argv)
    import mlx_whisper
    clips = sorted(Path(args.wav_dir).glob('*.wav'))
    ref = {}
    if args.reference:
        ref = {j['file']: j['text'] for j in map(json.loads, open(args.reference)) if j.get('text')}
    for model in args.models.split(','):
        audio_s = took = 0.0
        scores = {'en': [], 'zh': []}
        out = []
        mlx_whisper.transcribe(np.zeros(16000, np.float32), path_or_hf_repo=model)  # load once, untimed
        for clip in clips:
            samples = load(clip)
            t0 = time.monotonic()
            text = mlx_whisper.transcribe(samples, path_or_hf_repo=model, language=None)['text'].strip()
            took += time.monotonic() - t0
            audio_s += len(samples) / 16000
            out.append({'file': clip.name, 'text': text})
            if clip.name in ref:
                scores['zh' if is_mandarin(ref[clip.name]) else 'en'].append(error_rate(ref[clip.name], text))
        rss_gb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**30  # bytes on macOS
        mean = {k: (round(sum(v) / len(v), 3) if v else None) for k, v in scores.items()}
        print(json.dumps({'model': model, 'clips': len(clips), 'en_wer': mean['en'], 'en_n': len(scores['en']),
                          'zh_cer': mean['zh'], 'zh_n': len(scores['zh']), 'rtf': round(took / max(audio_s, 1e-9), 3),
                          'peak_rss_gb': round(rss_gb, 2)}))
        if args.write_reference:
            Path(args.write_reference).write_text(''.join(json.dumps(o, ensure_ascii=False) + '\n' for o in out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
