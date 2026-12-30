#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID -eq 0 ]] || { echo 'Run with sudo'; exit 1; }
archive="$(dirname "$0")/designer-agent-tools.tar.gz"
stage=$(mktemp -d /var/tmp/designer-agent-install-XXXXXX)
cp -- "$archive" "$stage/tools.tar.gz"
printf '%s  %s\n' '@ARCHIVE_SHA256@' "$stage/tools.tar.gz" | sha256sum -c -
tar -xzf "$stage/tools.tar.gz" -C "$stage"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y git gh nodejs ca-certificates
root=/var/lib/designer-delivery
tools=/opt/designer-delivery/tools
for location in /opt/designer-delivery "$tools" "$root"; do
  [[ ! -L "$location" ]] || { echo "Unexpected symlink: $location"; exit 1; }
  install -d -o root -g root -m 700 "$location"
done
files=(designer_delivery.py designer_source.py designer_runtime.py designer_release.py designer_gateway.cjs deploykit.py)
for file in "${files[@]}"; do
  install -o root -g root -m 600 "$stage/$file" "$tools/$file"
done
python3 -m py_compile "$tools/"*.py
chmod 711 "$root"
install -d -o kry6t0n -g kry6t0n -m 700 "$root/auth"
if [[ ! -f "$root/delivery.json" ]]; then
  printf '%s\n' '{"repository":"Lumitorus/easy_designer_easy","branch":"main","allowed_actors":["Lumitorus","kry6t0n"],"provider":"linux-source","automatic":false}' > "$root/delivery.json"
  chmod 600 "$root/delivery.json"
fi
docker inspect --format 'Current image={{.Image}} health={{.State.Health.Status}}' easy-designer-kts
echo 'Tools installed. Production container unchanged. Automatic delivery remains disabled.'
echo 'GitHub authentication directory: /var/lib/designer-delivery/auth'
