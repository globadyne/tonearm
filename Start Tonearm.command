#!/bin/bash
# Tonearm for macOS (also works on Linux). Double-click in Finder;
# Tonearm opens in your browser. Music folders are chosen in the app.
cd "$(dirname "$0")"
PY=$(command -v python3 || true)
if [ -z "$PY" ]; then
  echo "Python 3.11 or newer is needed: https://www.python.org/downloads/"; open https://www.python.org/downloads/ 2>/dev/null; read -n1; exit 1
fi
if [ ! -x venv/bin/python ]; then
  echo "Setting up Tonearm for the first time. This takes a minute or two..."
  "$PY" -m venv venv && venv/bin/python -m pip install --upgrade pip >/dev/null && venv/bin/python -m pip install -r requirements.txt || { read -n1; exit 1; }
fi
echo "Tonearm is running and opens in your browser. Close this window to stop it."
TONEARM_OPEN_BROWSER=1 exec venv/bin/python -m server.main
