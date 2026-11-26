#!/bin/zsh
set -euo pipefail

PROJECT_DIR="${0:A:h}"
PORT="${STREAMDOCK_PORT:-8002}"
URL="http://127.0.0.1:${PORT}"
cd "$PROJECT_DIR"

if [[ -n "${STREAMDOCK_PYTHON+x}" ]]; then
  PYTHON="$STREAMDOCK_PYTHON"
  if [[ ! -x "$PYTHON" || -d "$PYTHON" ]]; then
    echo "STREAMDOCK_PYTHON 指定的 Python 不可执行，请检查路径。" >&2
    exit 1
  fi
elif [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  PYTHON="$PROJECT_DIR/.venv/bin/python"
elif [[ -x /opt/anaconda3/envs/jj/bin/python ]]; then
  PYTHON=/opt/anaconda3/envs/jj/bin/python
elif command -v conda >/dev/null 2>&1; then
  PYTHON="$(conda run -n jj python -c 'import sys; print(sys.executable)')"
else
  echo "未找到项目 .venv 或 jj 环境，请设置 STREAMDOCK_PYTHON。" >&2
  exit 1
fi

"$PYTHON" "$PROJECT_DIR/app.py" "$@"

if [[ "${1:-start}" == start && "$(uname -s)" == Darwin ]]; then
  open "$URL" || echo "服务已启动，请在浏览器打开 ${URL}。" >&2
fi
