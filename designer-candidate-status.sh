#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 0 ]] || exit 1
systemctl show designer-candidate.service -p ActiveState -p SubState -p Result
root=/var/lib/designer-delivery
if [[ -f "$root/candidate-status.log" ]]; then tail -20 "$root/candidate-status.log"; fi
if [[ -f "$root/candidate-result.json" ]]; then cat "$root/candidate-result.json"; fi
df -h /
docker inspect --format 'Production image={{.Image}} health={{.State.Health.Status}}' easy-designer-kts
