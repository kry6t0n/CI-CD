#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || exit 1
root=/var/lib/designer-delivery
tools=/opt/designer-delivery/tools
stage=$(mktemp -d /var/tmp/designer-build-install-XXXXXX)
cp -- "$(dirname "$0")/designer-build-tools.tar.gz" "$stage/tools.tar.gz"
printf '%s  %s\n' '@ARCHIVE_SHA256@' "$stage/tools.tar.gz" | sha256sum -c -
tar -xzf "$stage/tools.tar.gz" -C "$stage"
systemctl is-active --quiet designer-source-build.service && { echo 'Build already running'; exit 1; }
for file in designer_delivery.py designer_source.py designer_release.py designer_runtime.py deploykit.py designer_gateway.cjs; do
  install -o root -g root -m 600 "$stage/$file" "$tools/$file"
done
python3 -m py_compile "$tools/"*.py
GH_CONFIG_DIR="$root/auth" gh api repos/Lumitorus/easy_designer_easy --jq .default_branch
install -o root -g root -m 644 "$stage/designer-source-build.service" /etc/systemd/system/designer-source-build.service
install -o root -g root -m 755 "$stage/designer-build-status.sh" /usr/local/sbin/designer-build-status
install -o root -g root -m 755 "$stage/designer-build-start.sh" /usr/local/sbin/designer-build-start
install -o root -g root -m 755 "$stage/designer-build-stop.sh" /usr/local/sbin/designer-build-stop
printf '%s\n' 'kry6t0n ALL=(root) NOPASSWD: /usr/local/sbin/designer-build-status ""' > "$stage/sudoers"
printf '%s\n' 'kry6t0n ALL=(root) NOPASSWD: /usr/local/sbin/designer-build-start "", /usr/local/sbin/designer-build-stop ""' >> "$stage/sudoers"
visudo -cf "$stage/sudoers"
install -o root -g root -m 440 "$stage/sudoers" /etc/sudoers.d/designer-build-status
systemctl daemon-reload
systemctl start --no-block designer-source-build.service
echo 'Source build started. Production remains unchanged.'
