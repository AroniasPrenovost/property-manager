#!/bin/bash
# Double-click this to open the Property Manager dashboard.
# If the background service isn't running, it starts it first.
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
URL="http://127.0.0.1:5000"

if ! curl -s -o /dev/null --max-time 2 "$URL/health"; then
  echo "Starting Property Manager..."
  cd "$DIR"
  mkdir -p logs
  nohup ./venv/bin/python -u run_all.py >> logs/app.log 2>&1 &
  for i in $(seq 1 30); do
    sleep 0.5
    if curl -s -o /dev/null --max-time 2 "$URL/health"; then break; fi
  done
fi

open "$URL"
