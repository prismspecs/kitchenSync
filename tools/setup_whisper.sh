#!/usr/bin/env bash
# Create the offline Whisper venv used by src/subtitles/transcribe.py.
# Idempotent: safe to re-run. Lives outside the repo.
set -euo pipefail
VENV="${KSYNC_WHISPER_VENV:-$HOME/.local/share/ksync/whisper-venv}"
PYVER="${KSYNC_WHISPER_PYVER:-3.12}"
# Set KSYNC_WHISPER_CUDA=0 to skip the NVIDIA wheels (CPU-only machines).
CUDA="${KSYNC_WHISPER_CUDA:-auto}"

command -v uv >/dev/null || { echo "uv is required (https://docs.astral.sh/uv/)" >&2; exit 1; }
[ -x "$VENV/bin/python" ] || uv venv --python "$PYVER" "$VENV"
# PyAV >=16 dropped an option faster-whisper 1.2 passes, so keep it below 16.
uv pip install --python "$VENV/bin/python" --upgrade faster-whisper "av<16"

if [ "$CUDA" = "auto" ]; then
  command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1 && CUDA=1 || CUDA=0
fi
if [ "$CUDA" = "1" ]; then
  uv pip install --python "$VENV/bin/python" nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
fi
echo "Whisper venv ready: $VENV"
du -sh "$VENV"
