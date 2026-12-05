#!/usr/bin/env bash
# Run Jarvis in this terminal (Linux counterpart of run.bat). Logs also go to ~/.jarvis_cache/polaris.log
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo ".venv not found. Create it:  uv venv --python 3.11 .venv && uv pip install --python .venv/bin/python -r requirements.txt"
  exit 1
fi
exec .venv/bin/python -m polaris "$@"
