#!/bin/bash
# Prepare only a NEW root directory in a dedicated Linux builder.
set -euo pipefail
umask 077
[[ $# == 3 ]] || { echo 'usage: prepare-root.sh NEW_ROOT SNAPSHOT_URL PAYLOAD_DIRECTORY' >&2; exit 2; }
[[ "$1" = /* ]] || exit 2
root=$(realpath -m -- "$1")
snapshot=$2
payload=$3
[[ ! -e "$root" && "$root" = /* && "$root" != / && "$root" != *'/.runtime/'* ]] || exit 2
[[ "$snapshot" =~ ^https://snapshot.debian.org/archive/debian/[0-9]{8}T[0-9]{6}Z/?$ ]] || { echo 'pinned snapshot URL required' >&2; exit 2; }
[[ -d "$payload" ]] || exit 2
[[ -f "$payload/web/index.html" ]] || { echo 'payload/web production bundle required' >&2; exit 2; }
command -v mmdebstrap >/dev/null
command -v systemd-sysusers >/dev/null
repo=$(cd -- "$(dirname -- "$0")/../.." && pwd)
bootstrap_options=(--aptopt='Acquire::Retries "5"' --aptopt='Acquire::ForceIPv4 "true"' --aptopt='Acquire::https::Timeout "45"')
# Reserve the DATA contract before systemd-resolved allocates dynamic system
# IDs. This hook operates only on the new offline root, never the builder host.
bootstrap_options+=(--essential-hook='systemd-sysusers --root="$1" --inline "g dotger-control 991" "u dotger-control 991:991 Dotger /nonexistent /usr/sbin/nologin"')
# Optional builder-only cache reuse still goes through apt's signed index and
# exact package hash checks. It never selects a different repository or pin.
if [[ -n "${DOTGER_BUILDER_APT_CACHE:-}" ]]; then
  cache=$DOTGER_BUILDER_APT_CACHE
  [[ "$cache" =~ ^/[a-zA-Z0-9_./-]+$ && -d "$cache" && ! -L "$cache" && $(stat -c %u "$cache") = 0 ]] || exit 2
  bootstrap_options+=(--setup-hook="mkdir -p \"\$1/var/cache/apt/archives\"; cp -- '$cache/'*.deb \"\$1/var/cache/apt/archives/\"")
fi
mmdebstrap --variant=minbase --architectures=amd64 --skip=cleanup/apt/lists "${bootstrap_options[@]}" \
  --include=linux-image-amd64,systemd,systemd-sysv,systemd-boot,systemd-ukify,dbus,apparmor,dracut-core,cryptsetup-bin,e2fsprogs,dosfstools,util-linux,procps,python3,python3-venv,python3-gi,openssl,ca-certificates,rauc,squashfs-tools,iproute2,systemd-resolved \
  trixie "$root" "$snapshot"
# Debian 13 ships networkd in systemd itself, not a systemd-networkd package.
[[ -x "$root/usr/lib/systemd/systemd-networkd" ]] || { echo 'systemd networkd missing from root' >&2; exit 1; }
# Runtime payload is built by the repository build, never copied from a live VM.
install -d "$root/usr/local/bin" "$root/usr/local/libexec" "$root/etc/dotger" "$root/data" "$root/os-state" "$root/efi"
for binary in dotger-control dotger-worker dotger-hostd dotger-bootcheck dotger-backup dotger-fleet dotger-agent; do
  install -m 0755 "$payload/$binary" "$root/usr/local/bin/$binary"
done
install -d "$root/usr/share/dotger/web"
cp -a --no-preserve=ownership "$payload/web/." "$root/usr/share/dotger/web/"
cp -a --no-preserve=ownership "$repo/os/overlay/." "$root/"
# Source checkouts and Windows tar uploads do not define product permissions.
while IFS= read -r -d '' source; do
  relative=${source#"$repo/os/overlay/"}
  if [[ "$relative" = usr/local/libexec/* ]]; then mode=0755; else mode=0644; fi
  chmod "$mode" "$root/$relative"
done < <(find "$repo/os/overlay" -type f -print0)
[[ $(chroot "$root" id -u dotger-control) = 991 && $(chroot "$root" id -g dotger-control) = 991 ]] || { echo 'fixed runtime identity was not reserved' >&2; exit 1; }
awk -F: '$1 == "dotger-control" { found=1; if ($3 != 991 || $4 != 991 || $6 != "/nonexistent" || $7 != "/usr/sbin/nologin") exit 1 } END { if (!found) exit 1 }' "$root/etc/passwd"
awk -F: '$1 == "dotger-control" { found=1; if ($3 != 991) exit 1 } END { if (!found) exit 1 }' "$root/etc/group"
cp -a --no-preserve=ownership "$repo/os/installer/dracut/95dotger-verity" "$root/usr/lib/dracut/modules.d/"
find "$root/usr/lib/dracut/modules.d/95dotger-verity" -type f -exec chmod 0755 -- {} +
install -m 0755 "$repo/os/installer/dotger-mount-state" "$root/usr/local/libexec/dotger-mount-state"
install -m 0755 "$repo/os/installer/dotger-firstboot-identity" "$root/usr/local/libexec/"
install -m 0755 "$repo/os/installer/dotger-console" "$root/usr/local/libexec/"
install -m 0644 "$repo/os/installer/dotger_network_diagnostics.py" "$root/usr/local/libexec/"
install -m 0755 "$repo/os/installer/dotger-backup-init" "$root/usr/local/libexec/"
install -m 0755 "$repo/os/installer/dotger-fleet-init" "$root/usr/local/libexec/"
install -m 0644 "$repo/os/installer/dotger-mount-state.service" "$repo/os/installer/dotger-firstboot-identity.service" "$root/etc/systemd/system/"
install -m 0644 "$repo/os/installer/dotger-console.service" "$root/etc/systemd/system/"
install -m 0644 "$repo/os/installer/dotger-backup-init.service" "$root/etc/systemd/system/"
install -m 0644 "$repo/os/installer/dotger-fleet-init.service" "$root/etc/systemd/system/"
state_unit=$(systemd-escape --path --suffix=mount /os-state)
install -m 0644 "$repo/os/installer/os-state.mount" "$root/etc/systemd/system/$state_unit"
install -m 0644 "$repo/os/installer/data.mount" "$repo/os/installer/efi.mount" "$repo/os/installer/var.mount" "$repo/os/installer/tmp.mount" "$root/etc/systemd/system/"
install -d "$root/etc/systemd/system/local-fs.target.wants"
ln -s ../dotger-mount-state.service "$root/etc/systemd/system/local-fs.target.wants/dotger-mount-state.service"
for unit in "$state_unit" data.mount efi.mount var.mount tmp.mount; do
  ln -s ../"$unit" "$root/etc/systemd/system/local-fs.target.wants/$unit"
done
# GPT auto-discovery can generate efi.automount even with our native mount.
# Its 120-second idle stop would cancel firstboot's required ESP mount.
# Keep only the explicit initrd-bound efi.mount and its local-fs dependency.
ln -s /dev/null "$root/etc/systemd/system/efi.automount"
lib=$root/usr/local/lib/dotger
install -d "$lib/scripts/os-image" "$lib/scripts/oskit" "$lib/scripts/secureboot" "$lib/os/secureboot" "$lib/os/overlay/usr/local/libexec"
for module in dotger_image device_installer rauc_adapter configure_root workloads health firstboot maintenance network live_update update_binding update_preview update_store tuf_cache rauc_bus live_executor update_rpc update_boot_guard update_delegation; do
  install -m 0644 "$repo/scripts/os-image/$module.py" "$lib/scripts/os-image/"
done
install -m 0644 "$repo/scripts/oskit/oskit.py" "$lib/scripts/oskit/"
install -m 0644 "$repo/scripts/secureboot/secureboot.py" "$lib/scripts/secureboot/"
install -d "$lib/os/secureboot/patches"
install -m 0644 "$repo/os/secureboot/"{source.lock.json,builds.lock.json,NOTICE.md} "$lib/os/secureboot/"
install -m 0644 "$repo/os/secureboot/patches/"{development,production}.patch "$lib/os/secureboot/patches/"
install -m 0644 "$repo/os/overlay/usr/local/libexec/dotger-maintenance" "$lib/os/overlay/usr/local/libexec/"
printf '#!/bin/sh\nexec python3 /usr/local/lib/dotger/scripts/os-image/firstboot.py "$@"\n' > "$root/usr/local/libexec/dotger-firstboot"
printf '#!/bin/sh\nexec python3 /usr/local/lib/dotger/scripts/os-image/rauc_adapter.py "$@"\n' > "$root/usr/local/libexec/dotger-rauc"
install -m 0755 "$repo/os/update/dotger-rauc-backend" "$root/usr/local/libexec/"
chmod 0755 "$root/usr/local/libexec/dotger-firstboot" "$root/usr/local/libexec/dotger-rauc"
install -m 0644 "$repo/scripts/os-image/requirements-update.lock" "$lib/scripts/os-image/"
# A separate hash-locked venv leaves Debian's system Python untouched. GI is
# supplied by the signed pinned Debian snapshot, not a pip-built native binding.
chroot "$root" python3 -m venv --system-site-packages /opt/dotger-updater
install -d "$root/usr/lib/dotger" "$root/etc/systemd/system/rauc.service.d"
printf 'dotger-live-executor-v1\n' > "$root/usr/lib/dotger/update-protocol"
install -m 0644 "$repo/os/update/dotger-updater.service" "$repo/os/update/dotger-update-boot.service" \
  "$repo/os/update/dotger-update-rauc-config.service" "$root/etc/systemd/system/"
install -m 0644 "$repo/os/update/40-dotger-rauc.conf" "$root/etc/systemd/system/rauc.service.d/40-dotger.conf"
printf '#!/bin/sh\nexec /opt/dotger-updater/bin/python /usr/local/lib/dotger/scripts/os-image/update_rpc.py "$@"\n' > "$root/usr/local/bin/dotger-update"
chmod 0755 "$root/usr/local/bin/dotger-update"
install -m 0644 "$repo/os/installer/dotger-firstboot.service" "$root/etc/systemd/system/"
# No writable /etc overlay. Only this explicit installation identity is a link.
ln -s /run/dotger/install.conf "$root/etc/dotger/install.conf"
ln -s /run/dotger/control.env "$root/etc/dotger/control.env"
ln -s /run/dotger/service.env "$root/etc/dotger/service.env"
# Docker repository authentication and exact package versions are separate from
# Debian's immutable snapshot. Dependency versions come from that snapshot.
install -d "$root/etc/apt/keyrings"
curl --fail --silent --show-error --location --proto '=https' --tlsv1.2 \
  https://download.docker.com/linux/debian/gpg -o "$root/etc/apt/keyrings/docker.asc"
expected_key=$(python3 - "$repo/os/versions.lock.json" <<'PY'
import json,sys
print(json.load(open(sys.argv[1]))['docker']['keySha256'])
PY
)
printf '%s  %s\n' "$expected_key" "$root/etc/apt/keyrings/docker.asc" | sha256sum --check --status
printf '%s\n' 'deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian trixie stable' > "$root/etc/apt/sources.list.d/docker.list"
chmod 0644 "$root/etc/apt/keyrings/docker.asc" "$root/etc/apt/sources.list.d/docker.list"
printf '#!/bin/sh\nexit 101\n' > "$root/usr/sbin/policy-rc.d"
chmod 0755 "$root/usr/sbin/policy-rc.d"
# resolved's postinst may have made this an absolute runtime symlink. The
# offline chroot needs a real builder resolver only until package installation.
rm -f -- "$root/etc/resolv.conf"
cp -L -- /etc/resolv.conf "$root/etc/resolv.conf"
chmod 0644 "$root/etc/resolv.conf"
source "$repo/os/installer/offline-dev.sh"
dotger_mount_offline_dev
# Install network-fetched wheels only after replacing resolved's runtime link
# with the builder's temporary resolver and mounting the offline device view.
chroot "$root" /opt/dotger-updater/bin/python -m pip install --require-hashes --only-binary=:all: \
  -r /usr/local/lib/dotger/scripts/os-image/requirements-update.lock
mapfile -t docker_packages < <(python3 - "$repo/os/versions.lock.json" <<'PY'
import json,sys
for name,version in json.load(open(sys.argv[1]))['docker']['packages'].items():
 print(name+'='+version)
PY
)
# The Debian lists were authenticated against this exact snapshot during
# bootstrap. Refresh only Docker instead of re-resolving the same snapshot.
chroot "$root" apt-get -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/docker.list \
  -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0 -o APT::Update::Error-Mode=any update
chroot "$root" env DEBIAN_FRONTEND=noninteractive apt-get -o Dpkg::Use-Pty=false \
  -o Dpkg::Options::=--force-confold install --yes --no-install-recommends "${docker_packages[@]}"
dotger_unmount_offline_dev
rm -- "$root/usr/sbin/policy-rc.d"
rm -- "$root/etc/resolv.conf"
ln -s /run/systemd/resolve/stub-resolv.conf "$root/etc/resolv.conf"
install -d "$root/etc/systemd/resolved.conf.d"
printf '[Resolve]\nMulticastDNS=yes\nLLMNR=no\n' > "$root/etc/systemd/resolved.conf.d/10-dotger-management.conf"
printf 'dotger-unconfigured\n' > "$root/etc/hostname"
printf '127.0.0.1 localhost\n::1 localhost ip6-localhost ip6-loopback\n' > "$root/etc/hosts"
chmod 0644 "$root/etc/hostname" "$root/etc/hosts"
printf '# Dotger mounts immutable state and ephemeral tmpfs via native units.\n' > "$root/etc/fstab"
# Only the product health collector may bless an entry.
ln -s /dev/null "$root/etc/systemd/system/systemd-bless-boot.service"
ln -sfn /dev/null "$root/etc/systemd/system/getty@tty1.service"
for service in docker containerd dotger-hostd dotger-control dotger-worker dotger-fleet dotger-agent; do
  install -d "$root/etc/systemd/system/$service.service.d"
  base=$root/etc/systemd/system/$service.service
  [[ -f "$base" ]] || base=$root/usr/lib/systemd/system/$service.service
  # Reset the inherited list so the DATA gate precedes even the guard's write
  # probe. Keep vendor pre-starts (notably containerd's modprobe) afterwards.
  {
    printf '[Unit]\nRequires=dotger-mount-state.service\nAfter=dotger-mount-state.service\n\n[Service]\nEnvironment=DOTGER_BOOT_POLICY_FILE=/etc/dotger/boot-policy.json\nExecStartPre=\nExecStartPre=+/usr/bin/python3 /usr/local/lib/dotger/scripts/os-image/update_boot_guard.py\nExecStartPre=+/usr/local/bin/dotger-bootcheck --policy /etc/dotger/boot-policy.json\n'
    sed -n '/^ExecStartPre=/p' "$base"
    if [[ "$service" = docker || "$service" = containerd ]]; then
      sed -n '/^ExecStartPre=/p' "$root/etc/systemd/system/$service.service.d/10-dotger-data.conf"
    fi
  } > "$root/etc/systemd/system/$service.service.d/20-dotger-immutable.conf"
done
printf '[Service]\nRuntimeDirectoryPreserve=yes\n' \
  > "$root/etc/systemd/system/dotger-hostd.service.d/25-preserve-boot-state.conf"
{
  printf '[Service]\nExecStart=\n'
  sed -n 's/^ExecStart=\(.*\)$/ExecStart=\1 --compose/p' "$root/etc/systemd/system/dotger-hostd.service"
} > "$root/etc/systemd/system/dotger-hostd.service.d/40-product-compose.conf"
printf '[Unit]\nRequires=dotger-firstboot-identity.service\nAfter=dotger-firstboot-identity.service\n' \
  > "$root/etc/systemd/system/dotger-control.service.d/30-identity.conf"
for service in dotger-control dotger-worker; do
  printf '[Unit]\nRequires=dotger-backup-init.service\nAfter=dotger-backup-init.service\n\n[Service]\nEnvironment=DOTGER_BACKUP_CONFIG=/data/backup-keys/registry.json\nReadWritePaths=/data/backups /data/restores\n' \
    > "$root/etc/systemd/system/$service.service.d/35-backup-repository.conf"
done
install -d "$root/etc/systemd/system/dotger-fleet.service.d"
install -m 0644 "$repo/os/installer/fleet-manager/40-firstboot.conf" "$root/etc/systemd/system/dotger-fleet.service.d/40-firstboot.conf"
install -m 0644 "$repo/os/installer/fleet-manager/40-control.conf" "$root/etc/systemd/system/dotger-control.service.d/40-fleet.conf"
install -d "$root/etc/systemd/system/dotger-maintenance.service.d"
printf '[Unit]\nRequires=dotger-mount-state.service %s data.mount\nAfter=dotger-mount-state.service %s data.mount\n' "$state_unit" "$state_unit" \
  > "$root/etc/systemd/system/dotger-maintenance.service.d/20-immutable-state.conf"
install -d "$root/etc/systemd/system/multi-user.target.wants"
for service in docker containerd dotger-hostd dotger-control dotger-worker dotger-firstboot-identity dotger-firstboot dotger-console dotger-backup-init dotger-fleet-init dotger-fleet dotger-updater dotger-update-boot systemd-networkd systemd-resolved; do
  unit=/etc/systemd/system/$service.service
  [[ -f "$root$unit" ]] || unit=/usr/lib/systemd/system/$service.service
  ln -sfn "$unit" "$root/etc/systemd/system/multi-user.target.wants/$service.service"
done
install -d "$root/var/lib/dbus"
for relative in etc/machine-id var/lib/dbus/machine-id; do
  install -m 0444 /dev/null "$root/$relative"
done
# Record the final installed package state before the final transient scrub.
chroot "$root" dpkg-query -W '-f=${Package}\t${Version}\n' > "$root/usr/lib/dotger-packages.tsv"
# mmdebstrap must have unmounted its transient filesystems before this point.
for relative in proc sys dev run; do
  if mountpoint -q "$root/$relative"; then echo 'builder transient mount still active' >&2; exit 1; fi
  find "$root/$relative" -mindepth 1 -maxdepth 1 -exec rm -r -- {} +
done
! mountpoint -q "$root/tmp" || exit 1
find "$root/tmp" -mindepth 1 -maxdepth 1 -exec rm -r -- {} +
# The copied checkout must never determine ownership or write access of /.
find "$root" -xdev -type d ! -perm -1000 -exec chmod go-w -- {} +
chown 0:0 "$root"
chmod 0755 "$root"
printf 'Root and pinned Docker prepared. Configure release-specific boot policy and generate initrd before build-slot.\n'
