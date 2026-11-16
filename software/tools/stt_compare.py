"""Side-by-side speech-to-text test on recordings made through the M1's microphone.

Run on the M1 with the faster-whisper venv:
  ~/.local/pipx/venvs/wyoming-faster-whisper/bin/python stt_compare.py DIR questions.txt tiny.en base.en small.en ...
DIR holds one <voice>.wav per voice, each the questions read in order with ~3 s gaps.
Prints scores only (no transcripts) unless --show is given.
"""
import math
import re
import statistics
import sys
import time

NUMBERS = 'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen ' \
          'seventeen eighteen nineteen twenty'.split()


def normalize(text):
    text = text.lower().replace("'", '').replace('’', '')
    text = re.sub(r'\d+', lambda m: NUMBERS[int(m.group())] if int(m.group()) <= 20 else m.group(), text)
    return ' '.join(re.sub(r'[^a-z0-9 ]+', ' ', text).split())


def wer(reference, hypothesis):
    r, h = normalize(reference).split(), normalize(hypothesis).split()
    row = list(range(len(h)+1))
    for i, rw in enumerate(r, 1):
        prev, row = row, [i]+[0]*len(h)
        for j, hw in enumerate(h, 1):
            row[j] = min(prev[j]+1, row[j-1]+1, prev[j-1]+(rw != hw))
    return row[-1]/max(1, len(r))


def summarize(latencies, wers):
    ordered = sorted(latencies)
    return {'wer': round(statistics.mean(wers), 3), 'median_s': statistics.median(ordered),
            'p90_s': ordered[max(0, math.ceil(0.9*len(ordered))-1)]}


def segments(path):
    import numpy as np
    from faster_whisper.audio import decode_audio
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    audio = decode_audio(str(path), sampling_rate=16000)
    stamps = get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=1200, speech_pad_ms=300))
    return [audio[s['start']:s['end']] for s in stamps]


def main(argv):
    import pathlib, resource
    from faster_whisper import WhisperModel
    show = '--show' in argv
    argv = [a for a in argv if a != '--show']
    folder, questions, models = pathlib.Path(argv[0]), pathlib.Path(argv[1]).read_text().splitlines(), argv[2:]
    voices = {w.stem: segments(w) for w in sorted(folder.glob('*.wav'))}
    for v, segs in voices.items():
        print(f'{v}: {len(segs)} segments (expected {len(questions)})')
    for name in models:
        t0 = time.time()
        model = WhisperModel(name, device='cpu', compute_type='int8',
                             download_root=str(pathlib.Path.home()/'voice-stack/whisper-models'))
        load = time.time()-t0
        lat, wers, per_voice = [], [], {}
        for v, segs in voices.items():
            if len(segs) != len(questions):
                continue
            vw = []
            for q, seg in zip(questions, segs):
                t = time.time()
                text = ' '.join(s.text for s in model.transcribe(seg, language='en', beam_size=5)[0]).strip()
                lat.append(time.time()-t)
                vw.append(wer(q, text))
                if show:
                    print(f'  [{name}/{v}] {q!r} -> {text!r}')
            wers += vw
            per_voice[v] = round(statistics.mean(vw), 3)
        s = summarize(lat, wers)
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1e6
        print(f'{name}: WER {s["wer"]:.3f} per-voice {per_voice} latency median {s["median_s"]:.2f}s '
              f'p90 {s["p90_s"]:.2f}s load {load:.1f}s peak RSS so far {rss:.0f} MB', flush=True)
        del model


if __name__ == '__main__':
    main(sys.argv[1:])
