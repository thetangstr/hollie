#!/bin/bash
# Deploy the Hollie voice service to the cart's M1 and (re)load its LaunchAgent.
set -euo pipefail
HOST=${HOLLIE_HOST:-shisan@shisans-mac-mini.local}
HERE=$(cd "$(dirname "$0")/.." && pwd)
ssh -o BatchMode=yes "$HOST" 'mkdir -p ~/hollie-assistant/software ~/hollie-assistant/state ~/hollie-assistant/brain ~/hollie-assistant/secrets && chmod 700 ~/hollie-assistant/state ~/hollie-assistant/brain ~/hollie-assistant/secrets'
rsync -a --delete \
  --exclude '__pycache__' --exclude 'model_proxy.py' --exclude 'budget.py' --exclude 'bootstrap.py' \
  --exclude 'agent.py' --exclude 'context.py' --exclude 'foreground.py' \
  "$HERE/hollie_assistant/" "$HOST:hollie-assistant/software/hollie_assistant/"
scp -q "$HERE/requirements.txt" "$HOST:hollie-assistant/software/requirements.txt"
ssh -o BatchMode=yes "$HOST" '
  set -e
  cd ~/hollie-assistant
  test -x venv/bin/python || ~/.local/bin/uv venv -q --python /opt/homebrew/bin/python3.14 venv
  ~/.local/bin/uv pip install -q --python venv/bin/python -r software/requirements.txt
  mkdir -p models
  SHA=2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f
  if ! echo "$SHA  models/silero_vad.onnx" | shasum -a 256 -c -s 2>/dev/null; then
    curl -sSL -m 60 -o models/silero_vad.onnx.tmp https://raw.githubusercontent.com/snakers4/silero-vad/v5.1.2/src/silero_vad/data/silero_vad.onnx
    echo "$SHA  models/silero_vad.onnx.tmp" | shasum -a 256 -c -s && mv models/silero_vad.onnx.tmp models/silero_vad.onnx
  fi
  K=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
  for pair in kokoro-v1.0.int8.onnx:6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb \
              voices-v1.0.bin:bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d; do
    F=${pair%%:*}; H=${pair##*:}
    if ! echo "$H  models/$F" | shasum -a 256 -c -s 2>/dev/null; then
      curl -sSL -m 300 -o models/$F.tmp $K/$F
      echo "$H  models/$F.tmp" | shasum -a 256 -c -s && mv models/$F.tmp models/$F
    fi
  done'
# "Hey Hollie" wake model, served by the existing openWakeWord service via --custom-model-dir
scp -q "$HERE/models/hey_hollie.tflite" "$HOST:/tmp/hey_hollie.tflite"
ssh -o BatchMode=yes "$HOST" '
  set -e
  mkdir -p ~/voice-stack/wake-models
  if ! cmp -s /tmp/hey_hollie.tflite ~/voice-stack/wake-models/hey_hollie.tflite; then
    cp /tmp/hey_hollie.tflite ~/voice-stack/wake-models/hey_hollie.tflite
    P=~/Library/LaunchAgents/com.smart-home.openwakeword.plist
    cp -n $P ~/voice-stack/com.smart-home.openwakeword.plist.before-hey-hollie
    plutil -p $P | grep -q custom-model-dir || /usr/libexec/PlistBuddy -c "Add :ProgramArguments: string --custom-model-dir" -c "Add :ProgramArguments: string /Users/shisan/voice-stack/wake-models" $P
    launchctl bootout gui/$(id -u)/com.smart-home.openwakeword 2>/dev/null || true; sleep 1
    launchctl bootstrap gui/$(id -u) $P
  fi
  # 0.7: the owner real voice scored 0.69-0.89 with this model (2026-11-16); 0.37 false wakes/h on 10.7 h of
  # background audio (0.19/h at 0.9). Set or changed in place; the service restarts only when it changes.
  P=~/Library/LaunchAgents/com.smart-home.openwakeword.plist
  if /usr/bin/python3 - "$P" 0.7 <<PY
import plistlib, sys
path, t = sys.argv[1], sys.argv[2]
d = plistlib.load(open(path, "rb")); a = d["ProgramArguments"]
if "--threshold" in a:
    i = a.index("--threshold")
    if a[i+1] == t: sys.exit(1)
    a[i+1] = t
else:
    a += ["--threshold", t]
plistlib.dump(d, open(path, "wb"))
PY
  then
    launchctl bootout gui/$(id -u)/com.smart-home.openwakeword 2>/dev/null || true; sleep 1
    launchctl bootstrap gui/$(id -u) $P
  fi'
scp -q "$HERE/deploy/com.hollie.voice.plist" "$HOST:Library/LaunchAgents/com.hollie.voice.plist"
scp -q "$HERE/deploy/hollie-debug.command" "$HOST:hollie-assistant/hollie-debug.command"
ssh -o BatchMode=yes "$HOST" '
  test -f ~/hollie-assistant/config.json || echo "{}" > ~/hollie-assistant/config.json
  U=$(id -u)
  launchctl bootout gui/$U/com.hollie.voice 2>/dev/null || true
  sleep 1
  launchctl bootstrap gui/$U ~/Library/LaunchAgents/com.hollie.voice.plist
  sleep 3
  launchctl print gui/$U/com.hollie.voice | grep -E "^\s+(state|pid|last exit code) ="'
