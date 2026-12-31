#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 0 ]] || exit 1
systemctl start --no-block designer-source-build.service
