#!/bin/sh
# scheduler | upload | check | shell | make <target> | any command
set -e
ROOT=/app/artifacts/volleyball
OUT=$ROOT/outputs
export LOCKDIR="${LOCKDIR:-$OUT/.locks}"
mkdir -p "$ROOT/inputs" "$OUT/inprogress" "$OUT/posted" "$OUT/logs" "$LOCKDIR" 2>/dev/null || true

case "${1:-help}" in
  scheduler)
    echo "Scheduler started $(date)  TZ=$TZ  (times in docker/crontab)"
    exec supercronic -passthrough-logs /app/socialnetwork/docker/crontab ;;
  upload)
    exec python3 /app/socialnetwork/upload_server.py ;;
  shell)
    exec /bin/bash ;;
  help)
    exec make help ;;
  check)
    exec make check ;;
  *)
    exec "$@" ;;
esac
