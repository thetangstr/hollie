"""Time-to-first-sound report from Hollie's test-mode turn log.

Usage (on the M1): python3 turn_report.py ~/hollie-assistant/state/heard/turns.jsonl ~/hollie-assistant/state/hollie.log [--since ISO]
First sound = the bridge line if one was spoken, otherwise reply ready + first audio of the reply.
Prints numbers only; transcripts stay on the M1.
"""
import json
import math
import re
import statistics
import sys


def first_sound_s(turn, first_audio_s):
    if turn.get('bridge_s') is not None:
        return turn['bridge_s']
    return round(turn['answer_s'] + first_audio_s, 2)


def summarize(values):
    ordered = sorted(values)
    return {'n': len(ordered), 'median': statistics.median(ordered),
            'p90': ordered[max(0, math.ceil(0.9*len(ordered))-1)], 'under_3s': sum(v <= 3 for v in ordered)}


def first_audio_per_turn(log_lines):
    """For each 'turn' log line, the first 'voice first_audio_s' that follows it (0.0 if none: nothing spoken)."""
    out, waiting = [], False
    for line in log_lines:
        if ' INFO turn route=' in line:
            if waiting:
                out.append(0.0)
            waiting = True
        elif waiting and (m := re.search(r'voice first_audio_s=([\d.]+)', line)):
            out.append(float(m.group(1)))
            waiting = False
    if waiting:
        out.append(0.0)
    return out


def main(argv):
    turns_path, log_path = argv[0], argv[1]
    since = argv[argv.index('--since')+1] if '--since' in argv else ''
    turns = [t for t in map(json.loads, open(turns_path, encoding='utf-8')) if 'brain' in t and t['at'] >= since]
    log_lines = [l for l in open(log_path, encoding='utf-8') if l[:19].replace(' ', 'T') >= since[:19].replace('+00:00', '')
                 or not since]
    audio = first_audio_per_turn(log_lines)[-len(turns):] if turns else []
    rows = []
    for i, (t, a) in enumerate(zip(turns, audio), 1):
        fs = first_sound_s(t, a)
        rows.append(fs)
        print(f'{i:2d} route={t["route"]:8s} brain={t["brain"]:5s} first_sound={fs:5.2f}s answer_s={t["answer_s"]:5.2f}'
              f' bridge_s={t.get("bridge_s")} error={t.get("error") or "-"}')
    if rows:
        print('summary', summarize(rows))


if __name__ == '__main__':
    main(sys.argv[1:])
