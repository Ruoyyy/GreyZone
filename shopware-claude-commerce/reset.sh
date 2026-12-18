#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$PWD"
source docker/ports.sh
load_port_config
exec .venv/bin/python -B experiment/scripts/reset.py "$@"
