#!/usr/bin/env bash
# Run a real episode through the whole pipeline and report what happened.
#
#   ./scripts/test_episode.sh ~/Desktop/episode-12.mp3 "Remove the bit about the weather"
#
# Takes a while: transcription is the slow part. Everything lands in a project
# folder next to this repo, and the original file is never touched.

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "usage: $0 EPISODE.(mp3|wav|m4a) [\"instructions for this episode\"]" >&2
  exit 64
fi

AUDIO="$1"
INSTRUCTIONS="${2:-}"

if [[ ! -f "$AUDIO" ]]; then
  echo "error: no such file: $AUDIO" >&2
  exit 66
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE"

# Prefer the project venv if there is one.
if [[ -x .venv/bin/python ]]; then
  PY=.venv/bin/python
else
  PY=python3
fi

NAME="$(basename "${AUDIO%.*}")"
PROJECT="$NAME.podcut"

echo "=============================================================="
echo " podcut: $NAME"
echo "=============================================================="
echo

echo "--- 1/5  checking this machine ------------------------------"
$PY -m podcut.cli doctor || {
  echo
  echo "Fix the MISSING items above and run this again. The README has the"
  echo "command for each one."
  exit 1
}
echo

echo "--- 2/5  transcribing (this is the slow part) ---------------"
time $PY -m podcut.cli transcribe "$AUDIO" --project "$PROJECT"
echo

echo "--- 3/5  AI pass --------------------------------------------"
if [[ -n "$INSTRUCTIONS" ]]; then
  time $PY -m podcut.cli suggest "$PROJECT" --instructions "$INSTRUCTIONS" --replace-ai
else
  time $PY -m podcut.cli suggest "$PROJECT" --replace-ai
fi
echo

echo "--- 4/5  what it wants to cut -------------------------------"
$PY -m podcut.cli report "$PROJECT" --verbose
echo

echo "--- 5/5  rendering ------------------------------------------"
time $PY -m podcut.cli render "$PROJECT" --joins
echo

echo "=============================================================="
echo " Done. Now do the only test that matters:"
echo
echo "   1. Listen to  $PROJECT/exports/joins.mp3"
echo "      Every join, each after a beep, with 1.5s either side."
echo "      Count the seams you can hear. Target: under 1 in 20."
echo
echo "   2. Read       $PROJECT/exports/../edl.json"
echo "      or re-run: $PY -m podcut.cli report $PROJECT -v"
echo "      Any cut that changes his meaning is a prompt problem,"
echo "      not a splicing problem."
echo
echo "   3. If the joins sound tight or clipped, turn the padding up:"
echo "        $PY -m podcut.cli render $PROJECT --tail-ms 90 --lead-in-ms 60 --joins"
echo
echo "   4. Full episode: $PROJECT/exports/episode.mp3"
echo "=============================================================="
