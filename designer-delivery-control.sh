#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 1 ]] || exit 1
case "$1" in
  status)
    systemctl show designer-commission.service designer-delivery.service designer-delivery.timer designer-gateway.service -p Id -p ActiveState -p SubState -p Result
    python3 /opt/designer-delivery/tools/designer_admin.py status
    for file in commission-status.log delivery-status.log; do
      if [[ -f "/var/lib/designer-delivery/$file" ]]; then tail -35 "/var/lib/designer-delivery/$file"; fi
    done
    ;;
  start) systemctl start --no-block designer-delivery.service ;;
  stop) systemctl disable --now designer-delivery.timer ;;
  rollback)
    systemctl disable --now designer-delivery.timer
    systemctl start --no-block designer-rollback.service
    ;;
  recheck) systemctl start --no-block designer-commission.service ;;
  update) python3 /opt/designer-delivery/tools/designer_update.py ;;
  image) cat /var/lib/designer-delivery/candidate-front.png ;;
  *) exit 1 ;;
esac
