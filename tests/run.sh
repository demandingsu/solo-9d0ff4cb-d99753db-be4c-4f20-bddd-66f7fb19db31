#!/bin/sh
# Run the self-tests without needing the dev venv on PYTHONPATH.
set -e
cd "$(dirname "$0")/.."
PYTHONPATH=".venv${PYTHONPATH:+:$PYTHONPATH}" python3 -m unittest discover -s tests -v
