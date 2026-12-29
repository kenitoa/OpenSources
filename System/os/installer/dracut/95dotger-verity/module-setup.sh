#!/bin/bash
# Loaded into a release-specific initrd; no per-install PARTUUID is embedded.
check() { return 0; }
depends() { echo 'dm rootfs-block'; }
installkernel() { instmods dm_verity ext4 nvme ahci virtio_blk virtio_scsi sd_mod; }
install() {
    inst_multiple veritysetup blkid lsblk blockdev readlink tr tail grep sed cat mount umount mkdir wc ln
    inst_hook cmdline 30 "$moddir/parse-dotger.sh"
    inst_hook initqueue/settled 30 "$moddir/open-dotger-root.sh"
    inst_hook pre-pivot 80 "$moddir/bind-dotger-machine-id.sh"
    inst_script "$moddir/dotger-root-generator" /usr/lib/systemd/system-generators/dotger-root-generator
}
