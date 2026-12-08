#!/usr/bin/env bash
# run_volley_highlights.sh - process every video in the inputs folder.
#
# Usage:
#   ./run_volley_highlights.sh                 # process all new videos
#   ./run_volley_highlights.sh --top 8         # extra options go to the Python script
#   FORCE=1 ./run_volley_highlights.sh         # re-process videos already done
#   DETECT_JOBS=3 ./run_volley_highlights.sh   # videos at the same time (default 2, 1 = one by one)
#
# Output: all files go flat into outputs/inprogress/, prefixed by video name:
#   <video>_rally_XX.mp4, <video>_highlight_reel.mp4
# Logs:     outputs/logs/<video>.log
# Tracking: outputs/.processed.txt  (so moving clips to "posted" won't
#           cause a video to be processed again)

set -uo pipefail

# Paths: the folder this script is in, and ../artifacts/volleyball next to it.
#   Server: /home/samba/Documents/tools/socialnetwork -> /home/samba/Documents/tools/artifacts/volleyball
#   Mac:    /Users/samba/Documents/scripts           -> /Users/samba/Documents/artifacts/volleyball
# Override any of them with environment variables, e.g. INPUT_DIR=/data/in ./run_volley_highlights.sh
SCRIPT_DIR="${SCRIPT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
PY_SCRIPT="${PY_SCRIPT:-$SCRIPT_DIR/volley_highlights.py}"
VOLLEY_ROOT="${VOLLEY_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)/artifacts/volleyball}"
INPUT_DIR="${INPUT_DIR:-$VOLLEY_ROOT/inputs}"
OUTPUTS_ROOT="${OUTPUTS_ROOT:-$VOLLEY_ROOT/outputs}"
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
  || { echo "ffmpeg not found. Run: sudo apt install ffmpeg  (Mac: brew install ffmpeg)"; exit 1; }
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
JOBS="${DETECT_JOBS:-2}"                      # videos processed at the same time (1 = one by one)
results="$(mktemp -d "${TMPDIR:-/tmp}/volley_res.XXXXXX")"
skipped=0

process_one() {                               # one video; result word goes to $results/<name>
  local video="$1"; shift
  local name work log start rc tag
  name="$(basename "${video%.*}")"
  tag=""; [ "$JOBS" -gt 1 ] && tag="[$name] "
  echo "== ${tag}Processing $name"
  work="$(mktemp -d "${TMPDIR:-/tmp}/volley.XXXXXX")"
  log="$LOG_DIR/$name.log"
  start=$(date +%s)
  if [ "$JOBS" -gt 1 ]; then
    "$PYTHON" -B "$PY_SCRIPT" "$video" --out "$work" "$@" > "$log" 2>&1
    rc=$?
  else
    "$PYTHON" -B "$PY_SCRIPT" "$video" --out "$work" "$@" 2>&1 | tee "$log"
    rc=${PIPESTATUS[0]}
  fi
  if [ $rc -eq 0 ] && [ -f "$work/highlight_reel.mp4" ]; then
    for f in "$work"/*.mp4; do
      mv -f "$f" "$OUTPUT_DIR/${name}_$(basename "$f")"
    done
    grep -qxF "$name" "$PROCESSED" || echo "$name" >> "$PROCESSED"
    echo "   ${tag}Done in $(( $(date +%s) - start ))s -> $OUTPUT_DIR/${name}_*"
    echo ok > "$results/$name"
  elif [ $rc -eq 3 ]; then
    grep -qxF "$name" "$PROCESSED" || echo "$name" >> "$PROCESSED"
    echo "   ${tag}No rallies in $name (nothing created)"
    echo none > "$results/$name"
  else
    echo "   ${tag}FAILED: $name (see $log)"
    echo failed > "$results/$name"
  fi
  rm -rf "$work"
}

todo=()
for video in "${videos[@]}"; do
  name="$(basename "${video%.*}")"
  if grep -qxF "$name" "$PROCESSED" && [ "${FORCE:-0}" != "1" ]; then
    echo "-- Skipping $name (already processed; use FORCE=1 to redo)"
    skipped=$((skipped+1)); continue
  fi
  todo+=("$video")
done
[ ${#todo[@]} -lt "$JOBS" ] && JOBS=${#todo[@]}
[ "$JOBS" -lt 1 ] && JOBS=1
[ "$JOBS" -gt 1 ] && echo "Processing ${#todo[@]} videos, $JOBS at a time (logs in $LOG_DIR)"

for video in ${todo[@]+"${todo[@]}"}; do
  if [ "$JOBS" -gt 1 ]; then
    process_one "$video" "$@" &
    while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do sleep 2; done
  else
    process_one "$video" "$@"
  fi
done
wait

ok=0; none=0; failed=0
for r in "$results"/*; do
  case "$(cat "$r")" in ok) ok=$((ok+1));; none) none=$((none+1));; *) failed=$((failed+1));; esac
done
rm -rf "$results"

echo
echo "Summary: $ok with highlights, $none without rallies, $skipped skipped, $failed failed"
echo "Outputs: $OUTPUT_DIR"
