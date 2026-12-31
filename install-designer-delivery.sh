#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || exit 1
stage=$(mktemp -d /var/tmp/designer-delivery-install-XXXXXX)
trap 'rm -rf -- "$stage"' EXIT
cp -- "$(dirname "$0")/designer-delivery-tools.tar.gz" "$stage/tools.tar.gz"
printf '%s  %s\n' '@ARCHIVE_SHA256@' "$stage/tools.tar.gz" | sha256sum -c -
tar -xzf "$stage/tools.tar.gz" -C "$stage"
for service in designer-source-build designer-candidate designer-commission designer-delivery; do
  if systemctl is-active --quiet "$service.service"; then echo "Already running: $service"; exit 1; fi
done
tools=/opt/designer-delivery/tools
for file in designer_delivery.py designer_source.py designer_release.py designer_runtime.py deploykit.py designer_gateway.cjs designer_candidate.py designer_commission.py designer_admin.py designer_update.py; do
  install -o root -g root -m 600 "$stage/$file" "$tools/$file"
done
python3 -m py_compile "$tools/"*.py
for unit in designer-commission.service designer-delivery.service designer-delivery.timer designer-rollback.service; do
  install -o root -g root -m 644 "$stage/$unit" "/etc/systemd/system/$unit"
done
install -o root -g root -m 755 "$stage/designer-delivery-control.sh" /usr/local/sbin/designer-delivery-control
printf '%s\n' 'kry6t0n ALL=(root) NOPASSWD: /usr/local/sbin/designer-delivery-control status, /usr/local/sbin/designer-delivery-control start, /usr/local/sbin/designer-delivery-control stop, /usr/local/sbin/designer-delivery-control rollback, /usr/local/sbin/designer-delivery-control recheck, /usr/local/sbin/designer-delivery-control image, /usr/local/sbin/designer-delivery-control update' > "$stage/sudoers"
visudo -cf "$stage/sudoers"
install -o root -g root -m 440 "$stage/sudoers" /etc/sudoers.d/designer-delivery-control
systemctl daemon-reload
systemctl start --no-block designer-commission.service
echo 'Verification and commissioning started. Delivery activates only after the isolated rollback rehearsal and production checks.'
