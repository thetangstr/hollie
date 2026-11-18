#!/bin/bash
# Sync Hollie's Pipecat service to the M1 and install com.hollie.pipecat.plist unloaded by default.
# Only one of com.hollie.voice / com.hollie.pipecat may run at a time:
#   deploy_pipecat.sh             sync code + install plist unloaded (com.hollie.voice keeps running)
#   deploy_pipecat.sh --switch    sync, stop com.hollie.voice, start com.hollie.pipecat
#   deploy_pipecat.sh --rollback  stop com.hollie.pipecat, start com.hollie.voice
set -euo pipefail

MODE=stage
if [ $# -gt 1 ]; then
  echo "Usage: $0 [--switch|--rollback]" >&2
  exit 2
elif [ $# -eq 1 ]; then
  case "$1" in
    --switch) MODE=switch ;;
    --rollback) MODE=rollback ;;
    *) echo "Usage: $0 [--switch|--rollback]" >&2; exit 2 ;;
  esac
fi

HOST=${HOLLIE_HOST:-shisan@shisans-mac-mini.local}
HERE=$(cd "$(dirname "$0")/.." && pwd)

if [ "$MODE" = rollback ]; then
  ssh -o BatchMode=yes "$HOST" '
    set -e
    U=$(id -u)
    test -f ~/Library/LaunchAgents/com.hollie.voice.plist
    launchctl bootout gui/$U/com.hollie.pipecat 2>/dev/null || true
    sleep 1
    launchctl enable gui/$U/com.hollie.voice
    if launchctl bootstrap gui/$U ~/Library/LaunchAgents/com.hollie.voice.plist; then
      launchctl disable gui/$U/com.hollie.pipecat  # only one of the two may start at login
    else  # never leave the house with no Hollie: put the new one back
      echo "old service did not start; restarting com.hollie.pipecat" >&2
      launchctl bootstrap gui/$U ~/Library/LaunchAgents/com.hollie.pipecat.plist
      exit 1
    fi
    sleep 3
    launchctl print gui/$U/com.hollie.voice | grep -E "^\s+(state|pid|last exit code) ="'
  exit 0
fi

ssh -o BatchMode=yes "$HOST" 'mkdir -p ~/hollie-pipecat/state ~/Library/LaunchAgents && chmod 700 ~/hollie-pipecat/state'
rsync -a --delete --exclude '__pycache__' \
  --exclude 'model_proxy.py' --exclude 'budget.py' --exclude 'bootstrap.py' \
  --exclude 'agent.py' --exclude 'context.py' --exclude 'foreground.py' \
  "$HERE/hollie_pipecat" "$HERE/hollie_assistant" "$HOST:hollie-pipecat/"
rsync -a --delete --exclude '__pycache__' --exclude 'local' \
  "$HERE/tools" "$HOST:hollie-pipecat/"
scp -q "$HERE/deploy/com.hollie.pipecat.plist" "$HOST:Library/LaunchAgents/com.hollie.pipecat.plist"
ssh -o BatchMode=yes "$HOST" '/usr/bin/plutil -lint -s ~/Library/LaunchAgents/com.hollie.pipecat.plist
  # installed but not the running one: it must not start at the next login beside com.hollie.voice
  U=$(id -u); launchctl print gui/$U/com.hollie.pipecat >/dev/null 2>&1 || launchctl disable gui/$U/com.hollie.pipecat'

if [ "$MODE" = switch ]; then
  ssh -o BatchMode=yes "$HOST" '
    set -e
    U=$(id -u)
    test -f ~/Library/LaunchAgents/com.hollie.pipecat.plist
    launchctl bootout gui/$U/com.hollie.voice 2>/dev/null || true
    launchctl bootout gui/$U/com.hollie.pipecat 2>/dev/null || true
    sleep 1
    launchctl enable gui/$U/com.hollie.pipecat
    if launchctl bootstrap gui/$U ~/Library/LaunchAgents/com.hollie.pipecat.plist; then
      launchctl disable gui/$U/com.hollie.voice  # only one of the two may start at login
    else  # never leave the house with no Hollie: put the old one back
      echo "new service did not start; restarting com.hollie.voice" >&2
      launchctl disable gui/$U/com.hollie.pipecat
      launchctl enable gui/$U/com.hollie.voice
      launchctl bootstrap gui/$U ~/Library/LaunchAgents/com.hollie.voice.plist
      exit 1
    fi
    sleep 3
    launchctl print gui/$U/com.hollie.pipecat | grep -E "^\s+(state|pid|last exit code) ="'
fi
