#!/usr/bin/env bash
# One-time, native v2 setup; does not fetch code or touch the main panel.
set -euo pipefail
exec python3 -I "$(dirname -- "${BASH_SOURCE[0]}")/install_updater.py" "$@"
