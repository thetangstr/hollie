"""Follow-up gate eval: speech heard without the wake word right after Hollie answered. Is it for her?

    cd ~/hollie-pipecat && venv/bin/python -m tools.eval_followup tools/eval_followup_cases.json [--prompt NAME]

Runs the live classifier (hollie_pipecat.directed.studio_classifier, the Studio model) on labelled cases: written
follow-ups and chatter in English and Mandarin. Real speech overheard in the room is household data: it stays on the
Mini in ~/hollie-assistant/state/evals/followup_room_cases.json, and tools.great adds it to the run.
Prints false barge-ins (answered chatter) and misses (ignored follow-ups) per prompt.
"""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hollie_pipecat import directed  # noqa: E402

PROMPTS = {'live': directed.CLASSIFY}
PROMPTS['strict'] = (
    "You decide whether the last utterance heard by Hollie, a home robot, was said to her as a follow-up to her last "
    "reply. People at home also talk to each other, on the phone, to computers and in meetings, and TVs play, so most "
    "speech near her is not for her. "
    "Say yes only if it clearly continues the exchange with her: a follow-up question about what she just said or did "
    "(such as 'and tomorrow?', '那后天呢？'), a request to her about the same thing ('now turn it off', '再把它关掉'), "
    "a correction of her ('no, I meant the kitchen'), an answer to a question she just asked ('yes please'), or asking "
    "her to repeat or explain ('why?', '再说一遍'). "
    "Say no for anything that does not connect to her last reply: other topics, unfinished fragments, talk or "
    "instructions to someone else, dictation, phone calls, meetings, TV, thanks and goodbyes. "
    "Reply with one word, yes or no.")

PROMPTS['strict2'] = PROMPTS['strict'].replace(
    "a follow-up question about what she just said or did (such as 'and tomorrow?', '那后天呢？')",
    "a follow-up question about what she just said or did, or about the same subject (such as 'and tomorrow?', "
    "'should I bring an umbrella?', '那后天呢？')")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cases')
    ap.add_argument('--prompt', action='append')
    args = ap.parse_args()
    from hollie_pipecat.settings import PipecatSettings
    b = PipecatSettings.load(Path.home()/'hollie-assistant/config.json', Path.home()/'hollie-pipecat/pipecat.json').base
    cases = json.load(open(args.cases))
    for name in args.prompt or list(PROMPTS):
        directed.CLASSIFY = PROMPTS[name]
        classify = directed.studio_classifier(b.fast_brain_url, b.fast_brain_token, timeout_s=5.0)
        wrong, secs = [], []
        for c in cases:
            t = time.monotonic()
            said = classify(c['text'], tuple(c['previous']) if c['previous'] else None)
            secs.append(time.monotonic() - t)
            if said != c['directed']:
                wrong.append(c)
        pos = [c for c in cases if c['directed']]
        neg = [c for c in cases if not c['directed']]
        missed = [c for c in wrong if c['directed']]
        barged = [c for c in wrong if not c['directed']]
        secs.sort()
        print(f"== {name}: {len(cases) - len(wrong)}/{len(cases)} right; follow-ups answered "
              f"{len(pos) - len(missed)}/{len(pos)}; chatter left alone {len(neg) - len(barged)}/{len(neg)}; "
              f"p50 {secs[len(secs) // 2]:.2f}s p90 {secs[int(len(secs) * .9)]:.2f}s")
        for c in missed:
            print(f"   missed   {c['text']}")
        for c in barged:
            print(f"   barged   {c['text']}")


if __name__ == '__main__':
    main()
