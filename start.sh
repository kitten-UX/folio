#!/usr/bin/env bash
# One-command launcher used by scripts/upload.py.
# Run as the SSH user (ubuntu). Only use sudo -i if you really need root.
set -euo pipefail

cd "$(dirname "$0")"

PORT="${PORT:-8765}"

if [ ! -d .venv ]; then
  if ! python3 -m venv .venv; then
    echo "创建 venv 失败：Ubuntu 请先执行 sudo apt install -y python3-venv" >&2
    exit 1
  fi
fi

# shellcheck disable=SC1091
. .venv/bin/activate

if [ ! -f .venv/.deps-ok ] || [ requirements.txt -nt .venv/.deps-ok ]; then
  pip install -r requirements.txt
  touch .venv/.deps-ok
fi

exec python -m cli --serve --port "$PORT"
