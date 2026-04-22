#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python}"
BACKEND="${BACKEND:-soapy}"
CHANNEL="${1:-tower}"

case "${CHANNEL}" in
  atis)
    FREQ_HZ=127600000
    LABEL="Huanghua ATIS"
    ;;
  tower|twr)
    FREQ_HZ=118550000
    LABEL="Huanghua Tower"
    ;;
  ground|gnd)
    FREQ_HZ=121750000
    LABEL="Huanghua Ground"
    ;;
  app1|approach|app)
    FREQ_HZ=119650000
    LABEL="Huanghua Approach AP01"
    ;;
  app2)
    FREQ_HZ=125650000
    LABEL="Huanghua Approach AP02"
    ;;
  app3)
    FREQ_HZ=124600000
    LABEL="Huanghua Approach AP03"
    ;;
  *)
    echo "Unknown channel: ${CHANNEL}" >&2
    echo "Usage: $0 [atis|tower|ground|app1|app2|app3]" >&2
    exit 2
    ;;
esac

echo "Listening to ${LABEL} at ${FREQ_HZ} Hz using backend=${BACKEND}"

cd "${REPO_ROOT}"
exec "${PYTHON_BIN}" examples/record_sd/play.py \
  --backend "${BACKEND}" \
  --demod-mode am \
  --center-frequency "${FREQ_HZ}" \
  --rf-sample-rate 500000 \
  --rf-bandwidth 12000 \
  --sample-rate 24000 \
  --audio-gain 2.0 \
  --deemphasis-us 0
