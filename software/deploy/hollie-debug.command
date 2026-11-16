#!/bin/zsh
# Live Hollie debug window for the M1 desktop: state, last route/error, allowance, last heard text, log tail.
S=~/hollie-assistant/state
printf "\e]0;Hollie debug\a"
while true; do
  clear
  echo "HOLLIE  $(date +%T)"
  /usr/bin/python3 - "$S" <<'PY'
import json, sys, pathlib
s = pathlib.Path(sys.argv[1])
try:
    d = json.loads((s/'status.json').read_text())
    print(f"state: {d['state'].upper()} | last route: {d['last_route'] or '-'} | last error: {d['last_error'] or '-'} | allowance left: {d['usage_min_percent']}%")
except Exception as e:
    print('status unavailable:', type(e).__name__)
h = s/'heard'/'heard.jsonl'
if h.exists():
    lines = h.read_text().splitlines()[-3:]
    print('\nlast heard (test mode):')
    for l in lines:
        j = json.loads(l)
        print(f"  {j['at'][11:19]}  [{j['route']}] {j['seconds']}s peak {j['peak_rms']}: {j['text']}")
PY
  echo; echo "recent log:"; tail -n 15 $S/hollie.log | grep -v 'peak_rms' ; tail -n 200 $S/hollie.log | grep peak_rms | tail -1
  sleep 0.5
done
