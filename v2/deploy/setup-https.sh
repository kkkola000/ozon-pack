#!/usr/bin/env bash
# Configure the public endpoint independently of installation and migrations.
set -euo pipefail
if (( $# )) && [[ $# != 2 || ( $1 != --domain && $1 != --public-ip ) ]]; then
    echo 'Использование: setup-https.sh [--domain ДОМЕН | --public-ip IPv4]' >&2
    exit 2
fi
exec bash "$(dirname -- "${BASH_SOURCE[0]}")/install.sh" --configure-access "$@"
