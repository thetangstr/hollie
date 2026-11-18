#!/bin/bash
# Build the M1's Pipecat venv beside the running service. Touches nothing com.hollie.voice uses.
# Run from the repo root: software/deploy/pipecat_venv.sh
set -euo pipefail
M=shisan@shisans-mac-mini.local
rsync -a --delete --exclude __pycache__ software/hollie_pipecat software/hollie_assistant "$M:hollie-pipecat/"
ssh "$M" 'set -euo pipefail
  export PATH=/opt/homebrew/bin:$PATH
  brew list portaudio >/dev/null 2>&1 || HOMEBREW_NO_AUTO_UPDATE=1 brew install -q portaudio
  cd ~/hollie-pipecat
  [ -x venv/bin/python ] || /opt/homebrew/bin/python3.14 -m venv venv
  CFLAGS=-I/opt/homebrew/include LDFLAGS=-L/opt/homebrew/lib \
    ~/.local/bin/uv pip install -q --python venv/bin/python -r hollie_pipecat/requirements.txt
  venv/bin/python -c "import pipecat, pywebrtc_audio; print(\"pipecat\", pipecat.__version__)"
  shasum -a 256 venv/lib/python3.14/site-packages/pipecat/audio/turn/smart_turn/data/smart-turn-v3.2-cpu.onnx'
