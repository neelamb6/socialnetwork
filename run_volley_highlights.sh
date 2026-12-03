#!/usr/bin/env bash
# run_volley_highlights.sh - process every video in the inputs folder.
#
# Usage:
#   ./run_volley_highlights.sh                 # process all new videos
#   ./run_volley_highlights.sh --top 8         # extra options go to the Python script
#   FORCE=1 ./run_volley_highlights.sh         # re-process videos already done
#
# Output: all files go flat into outputs/inprogress/, prefixed by video name:
#   <video>_rally_XX.mp4, <video>_highlight_reel.mp4
# Logs:     outputs/logs/<video>.log
# Tracking: outputs/.processed.txt  (so moving clips to "posted" won't
#           cause a video to be processed again)

set -uo pipefail

SCRIPT_DIR="/Users/samba/Documents/scripts"
PY_SCRIPT="$SCRIPT_DIR/volley_highlights.py"
INPUT_DIR="/Users/samba/Documents/artifacts/volleyball/inputs"
OUTPUTS_ROOT="/Users/samba/Documents/artifacts/volleyball/outputs"
OUTPUT_DIR="$OUTPUTS_ROOT/inprogress"
LOG_DIR="$OUTPUTS_ROOT/logs"
PROCESSED="$OUTPUTS_ROOT/.processed.txt"

# Make Homebrew tools (ffmpeg) visible even from a non-login shell
[ -x /opt/homebrew/bin/brew ] && eval "$(/opt/homebrew/bin/brew shellenv)"

PYTHON="${PYTHON:-python3}"

# ---- checks ----
[ -f "$PY_SCRIPT" ] || { echo "Missing $PY_SCRIPT"; exit 1; }
[ -d "$INPUT_DIR" ] || { echo "Missing input folder $INPUT_DIR"; exit 1; }
command -v ffmpeg >/dev/null || "$PYTHON" -c "import imageio_ffmpeg" 2>/dev/null \
  || { echo "ffmpeg not found. Run: brew install ffmpeg"; exit 1; }
"$PYTHON" -c "import numpy" 2>/dev/null \
  || { echo "numpy not found. Run: $PYTHON -m pip install --user numpy"; exit 1; }
mkdir -p "$OUTPUT_DIR" "$LOG_DIR"
touch "$PROCESSED"

# ---- process ----
shopt -s nullglob nocaseglob
videos=("$INPUT_DIR"/*.{mov,mp4,m4v,avi,mkv})
shopt -u nocaseglob

if [ ${#videos[@]} -eq 0 ]; then
  echo "No videos found in $INPUT_DIR"
  exit 0
fi

echo "Found ${#videos[@]} video(s) in $INPUT_DIR"
ok=0; skipped=0; failed=0; none=0

for video in "${videos[@]}"; do
  name="$(basename "${video%.*}")"

  if grep -qxF "$name" "$PROCESSED" && [ "${FORCE:-0}" != "1" ]; then
    echo "-- Skipping $name (already processed; use FORCE=1 to redo)"
    skipped=$((skipped+1)); continue
  fi

  echo "== Processing $name"
  work="$(mktemp -d "${TMPDIR:-/tmp}/volley.XXXXXX")"
  log="$LOG_DIR/$name.log"
  start=$(date +%s)
  "$PYTHON" -B "$PY_SCRIPT" "$video" --out "$work" "$@" 2>&1 | tee "$log"
  rc=${PIPESTATUS[0]}
  if [ $rc -eq 0 ] && [ -f "$work/highlight_reel.mp4" ]; then
    for f in "$work"/*.mp4; do
      mv -f "$f" "$OUTPUT_DIR/${name}_$(basename "$f")"
    done
    grep -qxF "$name" "$PROCESSED" || echo "$name" >> "$PROCESSED"
    echo "   Done in $(( $(date +%s) - start ))s -> $OUTPUT_DIR/${name}_*"
    ok=$((ok+1))
  elif [ $rc -eq 3 ]; then
    grep -qxF "$name" "$PROCESSED" || echo "$name" >> "$PROCESSED"
    echo "   No rallies in $name (nothing created)"
    none=$((none+1))
  else
    echo "   FAILED: $name (see $log)"
    failed=$((failed+1))
  fi
  rm -rf "$work"
done

echo
echo "Summary: $ok with highlights, $none without rallies, $skipped skipped, $failed failed"
echo "Outputs: $OUTPUT_DIR"
