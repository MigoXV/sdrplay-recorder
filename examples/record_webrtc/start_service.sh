#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
POETRY_BIN="${POETRY_BIN:-poetry}"
SDR_BACKEND="soapy"
SDR_HOST="127.0.0.1"
SDR_PORT="8080"
SDR_QUEUE_MAXSIZE="32"

cd "${REPO_ROOT}"

if ! command -v "${POETRY_BIN}" >/dev/null 2>&1; then
    echo "poetry not found: ${POETRY_BIN}" >&2
    exit 127
fi

export SDR_PLAY_BACKEND="${SDR_BACKEND}"
export SDR_PLAY_HOST="${SDR_HOST}"
export SDR_PLAY_PORT="${SDR_PORT}"
export SDR_PLAY_QUEUE_MAXSIZE="${SDR_QUEUE_MAXSIZE}"

echo "start service on ${SDR_HOST}:${SDR_PORT} (backend=${SDR_BACKEND})"
exec "${POETRY_BIN}" run python -m sdrplay_recorder.commands.app
