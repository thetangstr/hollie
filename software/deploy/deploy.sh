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
