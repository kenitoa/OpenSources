#!/bin/bash
# Generate a generic initrd containing the exact Dotger resolver from prepared root.
set -euo pipefail
[[ $# == 3 ]] || { echo 'usage: build-initrd.sh PREPARED_ROOT KERNEL_VERSION NEW_OUTPUT' >&2; exit 2; }
root=$(realpath -e -- "$1")
version=$2
output=$3
[[ "$root" != / && "$version" =~ ^[a-zA-Z0-9._+-]+$ && ! -e "$output" ]] || exit 2
[[ -d "$root/usr/lib/modules/$version" && -f "$root/boot/vmlinuz-$version" ]] || exit 2
temporary=/tmp/dotger-initrd-$(cat /proc/sys/kernel/random/uuid).img
source "$(dirname -- "$0")/offline-dev.sh"
dotger_mount_offline_dev
chroot "$root" dracut --force --no-hostonly --no-hostonly-cmdline --kver "$version" \
  --add dotger-verity --omit 'network-manager ifcfg' "$temporary"
dotger_unmount_offline_dev
install -m 0644 "$root$temporary" "$output"
rm -- "$root$temporary"
# dracut helper programs may materialize /dev/null or transient runtime files
# in this offline chroot. They must never become part of a shared root image.
for relative in dev proc sys run; do
  ! mountpoint -q "$root/$relative" || { echo 'transient mount still active' >&2; exit 1; }
  find "$root/$relative" -mindepth 1 -maxdepth 1 -exec rm -r -- {} +
done
