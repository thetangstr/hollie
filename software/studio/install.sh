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
# Gatekeeper: the model listens on localhost; only the token-checking proxy faces the LAN.
test -s "$P/token" || (umask 077; /opt/homebrew/bin/python3 -c "import secrets; print(secrets.token_urlsafe(32))" > "$P/token")
chmod 600 "$P/token"
cp "$HERE/fastbrain_proxy.py" "$P/fastbrain_proxy.py"
U=$(id -u)
for L in com.kailor.hollie-fastbrain com.kailor.hollie-fastbrain-proxy; do
  sed "s|__P__|$P|g" "$HERE/$L.plist" > ~/Library/LaunchAgents/$L.plist
  launchctl bootout gui/$U/$L 2>/dev/null || true
  sleep 1
  launchctl bootstrap gui/$U ~/Library/LaunchAgents/$L.plist
done
sleep 2
for L in com.kailor.hollie-fastbrain com.kailor.hollie-fastbrain-proxy; do launchctl print gui/$U/$L | grep -E "^\s+state ="; done
echo "Put the token in the M1 config as fast_brain_token: $P/token"
