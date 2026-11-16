#!/bin/bash
# Install Hollie's fast-brain model server (Qwen3.5-9B via mlx_lm.server, port 18080) on the Mac Studio.
# Lives on the internal disk: launchd agents are not allowed (TCC) to read the external SSD.
# Expects the model already copied to "$P/models/Qwen3.5-9B-4bit" (cp -RL of the Hugging Face snapshot).
set -euo pipefail
P=${HOLLIE_FASTBRAIN_HOME:-"/Users/Kailor/Library/Application Support/hollie-fastbrain"}
HERE=$(cd "$(dirname "$0")" && pwd)
test -f "$P/models/Qwen3.5-9B-4bit/config.json" || { echo "model missing in $P/models/Qwen3.5-9B-4bit" >&2; exit 1; }
test -x "$P/venv/bin/python" || uv venv -q --python /opt/homebrew/bin/python3 "$P/venv"
uv pip install -q --python "$P/venv/bin/python" "mlx-lm==0.32.2"
sed "s|__P__|$P|g" "$HERE/com.kailor.hollie-fastbrain.plist" > ~/Library/LaunchAgents/com.kailor.hollie-fastbrain.plist
U=$(id -u)
launchctl bootout gui/$U/com.kailor.hollie-fastbrain 2>/dev/null || true
sleep 1
launchctl bootstrap gui/$U ~/Library/LaunchAgents/com.kailor.hollie-fastbrain.plist
sleep 2
launchctl print gui/$U/com.kailor.hollie-fastbrain | grep -E "^\s+(state|pid) ="
