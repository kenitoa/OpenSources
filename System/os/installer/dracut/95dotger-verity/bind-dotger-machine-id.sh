#!/bin/sh
# Per-install public machine identity; no device keys are baked into the UKI.
[ "$(getarg root=)" = dotger ] || return 0
[ -f /run/dotger/boot-disk ] && [ -b /run/dotger/OS_STATE-device ] || return 1
mkdir -p /run/dotger/state-identity
options=rw,nodev,nosuid,noexec
# Recovery must not replay the OS_STATE journal while reading public identity.
[ "$(getarg dotger.slot=)" != R ] || options=ro,noload,nodev,nosuid,noexec
mount -t ext4 -o "$options" /run/dotger/OS_STATE-device /run/dotger/state-identity || return 1
machine=$(cat /run/dotger/state-identity/machine-id)
install=$(sed -n 's/^INSTALL_ID=\([a-f0-9-]*\)$/\1/p' /run/dotger/state-identity/install.conf | tr -d '-')
printf '%s' "$machine" | grep -Eq '^[a-f0-9]{32}$' && [ "$machine" = "$install" ] || return 1
mount --bind /run/dotger/state-identity/machine-id /sysroot/etc/machine-id || return 1
mount -o remount,bind,ro /sysroot/etc/machine-id || return 1
umount /run/dotger/state-identity || return 1
return 0
