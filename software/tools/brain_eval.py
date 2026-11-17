"""Score the fast Studio model's decisions on real household questions.

Usage (on the Studio): python3 tools/brain_eval.py [--url http://127.0.0.1:18081] [--no-history]
Each case names what the fast model should do: answer itself, ask_big_brain (hand to Gemini), look (head camera)
or get_calendar. Answers can also require one of some words, or forbid promises Hollie can't keep.
--no-history drops earlier turns, i.e. how the model behaved before it saw the conversation. Gemini is never called.
"""
import argparse
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).parents[1]))
from hollie_assistant.fast_brain import FastBrain  # noqa: E402

CASES = Path(__file__).with_name('brain_eval_cases.jsonl')
EXPECTS = ('answer', 'ask_big_brain', 'look', 'get_calendar', 'control_home')


def load_cases(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def outcome(decision):
    if decision.kind == 'answer':
        return 'answer'
    if decision.kind == 'handoff':
        return decision.tool if decision.tool in ('look', 'get_calendar', 'control_home') else 'ask_big_brain'
    return decision.kind


def score(case, decision):
    got = outcome(decision)
    if got != case['expect']:
        return False, f'got {got}'
    if got == 'answer':
        text = decision.text.lower()
        words = case.get('contains_any', [])
        if words and not any(w.lower() in text for w in words):
            return False, f'missing {"/".join(words)}'
        for pattern in case.get('must_not', []):
            if re.search(pattern, decision.text, re.I):
                return False, f'said {pattern}'
    return True, ''


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:18081')
    parser.add_argument('--no-history', action='store_true')
    args = parser.parse_args(argv)
    fast = FastBrain(args.url, connect_s=2, total_s=30)
    passed, rows = 0, []
    for case in load_cases(CASES):
        history = [] if args.no_history else [tuple(h) for h in case.get('history', [])]
        start = time.monotonic()
        decision = fast.decide(case['question'], history=history)
        ok, why = score(case, decision)
        passed += ok
        rows.append(f"{'PASS' if ok else 'FAIL'} {time.monotonic()-start:4.1f}s [{case['expect']}] {case['question']}"
                    + (f'  -- {why}: {decision.text[:90]!r}' if not ok else ''))
    print('\n'.join(rows))
    print(f'{passed}/{len(rows)} passed')


if __name__ == '__main__':
    main()
