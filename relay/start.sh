#!/usr/bin/env bash
# 中继服务端专用启动脚本（与桌面端完全无关）。
# 只需要 relay/ 与 core 里的事件校验模块，依赖只有 PyNaCl + websockets。
# 用法：RELAY_PORT=7700 PROTECT_PORT=7701 bash relay/start.sh
set -euo pipefail

cd "$(dirname "$0")/.."

PORT="${RELAY_PORT:-7700}"
PROTECT_PORT="${PROTECT_PORT:-7701}"

if [ ! -d .venv ]; then
  if ! python3 -m venv .venv; then
    echo "创建 venv 失败：Ubuntu 请先执行 sudo apt install -y python3-venv" >&2
    exit 1
  fi
fi

# shellcheck disable=SC1091
. .venv/bin/activate

if [ ! -f .venv/.relay-deps-ok ] || [ relay/requirements.txt -nt .venv/.relay-deps-ok ]; then
  pip install -r relay/requirements.txt
  touch .venv/.relay-deps-ok
fi

exec python -m relay --public --port "$PORT" --protect-port "$PROTECT_PORT" "$@"
