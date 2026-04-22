#!/usr/bin/env bash
set -euo pipefail

# 一键启动配置（按需改这里）
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PYTHON_BIN="/home/radxa/.cache/pypoetry/virtualenvs/sdrplay-recorder-0wxo1ZIT-py3.10/bin/python"
SDR_BACKEND="soapy"
SDR_HOST="127.0.0.1"
SDR_PORT="8080"
SDR_QUEUE_MAXSIZE="32"

cd "${REPO_ROOT}"

export SDR_PLAY_BACKEND="${SDR_BACKEND}"
export SDR_PLAY_HOST="${SDR_HOST}"
export SDR_PLAY_PORT="${SDR_PORT}"
export SDR_PLAY_QUEUE_MAXSIZE="${SDR_QUEUE_MAXSIZE}"

echo "start service on ${SDR_HOST}:${SDR_PORT} (backend=${SDR_BACKEND})"
exec "${PYTHON_BIN}" -m sdrplay_recorder.commands.app
