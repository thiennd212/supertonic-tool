#!/usr/bin/env bash
# Install video-dub CLI on Linux / macOS.
# Requires: Python 3.10+, uv, ffmpeg on PATH.

set -euo pipefail
cd "$(dirname "$0")"
export PYTHONIOENCODING=utf-8

echo "============================================"
echo "  video-dub CLI installer (Linux/macOS)"
echo "============================================"
echo

if ! command -v uv >/dev/null 2>&1; then
    echo "[error] uv not found. Install: curl -LsSf https://astral.sh/uv/install.sh | sh"
    exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "[warn] ffmpeg not on PATH. Pipeline will fail at mix/mux stage."
    echo "       Install: apt install ffmpeg / brew install ffmpeg"
fi

if [ ! -d .venv ]; then
    echo "[setup] Creating venv (Python 3.11)..."
    uv venv --python 3.11 .venv
fi

echo "[setup] Installing dependencies + entry point..."
uv pip install --python .venv/bin/python -e .

cat <<EOF

============================================
  Installed!
  CLI:  ./.venv/bin/video-dub --help
  Or:   source .venv/bin/activate
        video-dub --help
============================================

Quick test (needs Supertonic WS server running on ws://127.0.0.1:8765):
  ./.venv/bin/video-dub samples/sample-en.mp4 samples/sample-en.srt --src-lang en

EOF
