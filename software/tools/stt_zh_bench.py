"""Mandarin STT bench on the eval's spoken Mandarin: the current single pass vs a second, Mandarin-only pass with a
household-vocabulary prompt. Character error rate after Simplified conversion, and decode time.
Run on the Mini: python -m tools.stt_zh_bench tools/eval_cases.json"""
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
from zhconv import convert

from tools.eval_assistant import RATE, VOICES, room, synth

EN_PROMPT = 'Hollie, Deebot, Ecovacs, Home Assistant.'
ZH_PROMPTS = {}  # 'shipped': hollie_pipecat.stt.ZH_PROMPT, set in main()


def cer(ref, hyp):
    ref, hyp = (re.sub(r'[^\w]', '', convert(x, 'zh-cn')) for x in (ref, hyp))
    d = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        prev, d[0] = d[0], i
        for j, h in enumerate(hyp, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (r != h))
    return d[-1] / max(1, len(ref))


def main():
    import mlx_whisper
    from hollie_pipecat.stt import ZH_PROMPT, confidence as conf
    ZH_PROMPTS['shipped'] = ZH_PROMPT
    model = 'mlx-community/whisper-small-mlx'
    cfg = Path.home() / 'hollie-pipecat/pipecat.json'
    model = json.loads(cfg.read_text()).get('stt_model', model) if cfg.exists() else model
    cases = json.load(open(sys.argv[1]))
    cache = Path.home() / 'hollie-pipecat/state/eval-clips'
    says = [t['say'] for c in cases if c['lang'] == 'zh' for t in c['turns']]
    rows, totals = [], {}
    run = lambda x, **kw: mlx_whisper.transcribe(x, path_or_hf_repo=model, temperature=0.0, **kw)
    run(np.zeros(RATE, np.float32), language=None)
    for i, text in enumerate(says):
        voice = VOICES['zh'][i % len(VOICES['zh'])]
        clean = synth(text, voice, 175, cache) / 32768.0
        for cond, x in (('clean', clean), ('room', room(clean, i))):
            x = x.astype(np.float32)
            t0 = time.monotonic()
            base = run(x, language=None, initial_prompt=EN_PROMPT)
            t_base = time.monotonic() - t0
            out = {'base': (base['text'], t_base, base.get('language'))}
            results = {}
            for name, prompt in ZH_PROMPTS.items():
                t0 = time.monotonic()
                r = results[name] = run(x, language='zh', initial_prompt=prompt)
                out[name] = (r['text'], t_base + time.monotonic() - t0, 'zh')
            for name in ZH_PROMPTS:
                best = results[name] if conf(results[name]) > conf(base) else base
                out['best_' + name] = (best['text'], out[name][1], 'zh')
            for name, (hyp, secs, lang) in out.items():
                e = cer(text, hyp)
                tot = totals.setdefault((cond, name), [0, 0, 0, 0])
                tot[0] += e; tot[1] += secs; tot[2] += 1; tot[3] += e == 0
            rows.append((cond, text, {k: (v[0], round(cer(text, v[0]), 2)) for k, v in out.items()}, base.get('language')))
    for cond, text, out, lang in rows:
        if any(v[1] > 0 for v in out.values()):
            print(cond, lang, text, ' | '.join(f'{k}:{v[0].strip()}({v[1]})' for k, v in out.items()))
    for (cond, name), (e, secs, n, exact) in sorted(totals.items()):
        print(f'{cond:6} {name:5} CER={e / n:.3f} exact={exact}/{n} time/clip={secs / n:.2f}s')


if __name__ == '__main__':
    main()
