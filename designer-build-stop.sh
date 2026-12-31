#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 0 ]] || exit 1
systemctl stop designer-source-build.service
