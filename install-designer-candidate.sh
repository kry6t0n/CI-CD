#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || exit 1
stage=$(mktemp -d /var/tmp/designer-candidate-install-XXXXXX)
cp -- "$(dirname "$0")/designer-candidate-tools.tar.gz" "$stage/tools.tar.gz"
printf '%s  %s\n' '@ARCHIVE_SHA256@' "$stage/tools.tar.gz" | sha256sum -c -
tar -xzf "$stage/tools.tar.gz" -C "$stage"
systemctl is-active --quiet designer-source-build.service && { echo 'Build is running'; exit 1; }
systemctl is-active --quiet designer-candidate.service && { echo 'Trial is running'; exit 1; }
install -o root -g root -m 600 "$stage/designer_candidate.py" /opt/designer-delivery/tools/designer_candidate.py
install -o root -g root -m 644 "$stage/designer-candidate.service" /etc/systemd/system/designer-candidate.service
install -o root -g root -m 755 "$stage/designer-candidate-status.sh" /usr/local/sbin/designer-candidate-status
printf '%s\n' 'kry6t0n ALL=(root) NOPASSWD: /usr/local/sbin/designer-candidate-status ""' > "$stage/sudoers"
visudo -cf "$stage/sudoers"
install -o root -g root -m 440 "$stage/sudoers" /etc/sudoers.d/designer-candidate-status
python3 -m py_compile /opt/designer-delivery/tools/designer_candidate.py
systemctl daemon-reload
systemctl start --no-block designer-candidate.service
echo 'Candidate checks started; production unchanged.'
