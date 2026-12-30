#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 0 ]] || exit 1
systemctl show designer-source-build.service -p ActiveState -p SubState -p Result
root=/var/lib/designer-delivery
if [[ -f "$root/build-status.log" ]]; then tail -25 "$root/build-status.log"; fi
if [[ -d "$root/logs" ]]; then
  latest=$(find "$root/logs" -maxdepth 1 -type f -name '*.log' -printf '%T@ %p\n' | sort -nr | head -1 | cut -d' ' -f2-)
  if [[ -n "$latest" && "$latest" == "$root/logs/"* ]]; then tail -18 "$latest"; fi
fi
df -h /
docker inspect --format 'Production image={{.Image}} health={{.State.Health.Status}}' easy-designer-kts
