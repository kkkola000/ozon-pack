#!/usr/bin/env bash
# Install the signed release on loopback without requesting a public endpoint.
set -euo pipefail
if [[ $# != 2 || $1 != --commit || ! $2 =~ ^[0-9a-f]{40}$ ]]; then
    echo 'Укажите полный SHA выпуска: install-panel.sh --commit SHA' >&2
    exit 2
fi
exec bash "$(dirname -- "${BASH_SOURCE[0]}")/install.sh" --panel-only "$@"
