#!/bin/sh
# Sourced by dracut initqueue. Never chooses root by duplicated filesystem UUID.
[ "$(getarg root=)" = dotger ] || return 0
[ ! -b /dev/mapper/dotger-root ] || return 0
dotger_fail() { warn "Dotger verity resolver: $1"; return 1; }
slot=$(getarg dotger.slot=)
hash=$(getarg dotger.roothash=)
offset=$(getarg dotger.hashoffset=)
case "$slot" in A|B) length=8589934592; expected_offset=8321499136;; R) length=4294967296; expected_offset=4026531840;; *) dotger_fail 'invalid slot'; return 1;; esac
printf '%s' "$hash" | grep -Eq '^[a-f0-9]{64}$' || { dotger_fail 'invalid root hash'; return 1; }
[ "$offset" = "$expected_offset" ] || { dotger_fail 'invalid verity geometry'; return 1; }
variable=/sys/firmware/efi/efivars/LoaderDevicePartUUID-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f
[ -r "$variable" ] || { dotger_fail 'boot ESP identity unavailable'; return 1; }
# efivarfs files reject lseek despite looking like regular files. Stream the
# value through a pipe before discarding its four-byte attributes header.
esp_uuid=$(cat "$variable" | tail -c +5 | tr -d '\000' | tr 'A-F' 'a-f')
printf '%s' "$esp_uuid" | grep -Eq '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$' || return 1
esp=$(blkid -t "PARTUUID=$esp_uuid" -o device) || return 1
[ "$(printf '%s\n' "$esp" | wc -l)" = 1 ] || return 1
[ -b "$esp" ] || return 1
parent=$(lsblk -dnro PKNAME "$esp") || return 1
printf '%s' "$parent" | grep -Eq '^[a-zA-Z0-9_-]+$' || return 1
disk=/dev/$parent
[ -b "$disk" ] || return 1
[ "$(blkid -s PTTYPE -o value "$disk")" = gpt ] || return 1
[ "$(blockdev --getsize64 "$disk")" -ge 68719476736 ] || return 1
names=$(lsblk -nr -o PARTLABEL "$disk" | sed '/^$/d' | tr '\n' ' ')
[ "$names" = 'ESP OS_A OS_B RECOVERY OS_STATE DATA ' ] || { dotger_fail 'partition schema mismatch'; return 1; }
[ "$(blkid -s PARTLABEL -o value "$esp")" = ESP ] || return 1
[ "$(blockdev --getsize64 "$esp")" = 1073741824 ] || return 1
number=0
for partlabel in ESP OS_A OS_B RECOVERY OS_STATE DATA; do
    number=$((number + 1))
    partpath=$(lsblk -nrpo PATH,PARTLABEL "$disk" | while read -r path label; do [ "$label" != "$partlabel" ] || printf '%s\n' "$path"; done)
    [ -b "$partpath" ] || return 1
    sysname=${partpath##*/}
    start=$(cat "/sys/class/block/$sysname/start")
    size=$(blockdev --getsize64 "$partpath")
    case "$partlabel" in
        ESP) expected_start=1048576; expected_size=1073741824;;
        OS_A) expected_start=1074790400; expected_size=8589934592;;
        OS_B) expected_start=9664724992; expected_size=8589934592;;
        RECOVERY) expected_start=18254659584; expected_size=4294967296;;
        OS_STATE) expected_start=22549626880; expected_size=67108864;;
        DATA) expected_start=22616735744; disk_size=$(blockdev --getsize64 "$disk"); expected_size=$(( (disk_size - 1048576) / 1048576 * 1048576 - expected_start ));;
    esac
    [ "$((start * 512))" = "$expected_start" ] && [ "$size" = "$expected_size" ] || { dotger_fail 'partition geometry mismatch'; return 1; }
    [ "$(cat "/sys/class/block/$sysname/partition")" = "$number" ] || return 1
done
label=OS_$slot
[ "$slot" != R ] || label=RECOVERY
device=$(lsblk -nrpo PATH,PARTLABEL "$disk" | while read -r path partlabel; do [ "$partlabel" != "$label" ] || printf '%s\n' "$path"; done)
[ -b "$device" ] && [ "$(blockdev --getsize64 "$device")" = "$length" ] || return 1
# An invalid hash may still allow a mapper to open; every root read is verified.
# Builder/updater performs an entire verity verify before this boot path.
veritysetup open "$device" dotger-root "$device" "$hash" --hash-offset "$offset" --data-block-size 4096 --hash-block-size 4096 --hash sha256 || return 1
mkdir -p /run/dotger
printf '%s\n' "$disk" > /run/dotger/boot-disk
printf '%s\n' "$slot" > /run/dotger/boot-slot
printf '%s\n' "$hash" > /run/dotger/root-hash
for partlabel in ESP OS_STATE DATA; do
    partpath=$(lsblk -nrpo PATH,PARTLABEL "$disk" | while read -r path label; do [ "$label" != "$partlabel" ] || printf '%s\n' "$path"; done)
    [ -b "$partpath" ] || return 1
    ln -s "$partpath" "/run/dotger/$partlabel-device"
done
return 0
