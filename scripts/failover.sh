#!/usr/bin/env bash
# Стабильная точка входа для launchd и ручного управления.
set -euo pipefail
exec "${CVPS_PYTHON:-python3}" -I "$(dirname "$0")/failover.py" "$@"
