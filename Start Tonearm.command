#!/bin/bash
# Tonearm Core for macOS (also works on Linux as ./"Start Tonearm.command").
# Double-click in Finder. First run sets everything up.
cd "$(dirname "$0")"
PY=$(command -v python3 || true)
if [ -z "$PY" ]; then
  echo "Python 3.11 or newer is needed: https://www.python.org/downloads/"; read -n1; exit 1
fi
if [ ! -x venv/bin/python ]; then
  echo "Setting up Tonearm for the first time. This takes a minute..."
  "$PY" -m venv venv && venv/bin/python -m pip install --upgrade pip >/dev/null && venv/bin/python -m pip install -r requirements.txt || { read -n1; exit 1; }
fi
if [ ! -f tonearm.conf ]; then
  cp tonearm.conf.example tonearm.conf
  echo "Created tonearm.conf. Set TONEARM_MUSIC to your music folders, then run this again."
  open -e tonearm.conf 2>/dev/null || ${EDITOR:-nano} tonearm.conf
  exit 0
fi
exec venv/bin/python -m server.main
