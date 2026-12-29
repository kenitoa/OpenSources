# Sourced by the two offline root builders. Never expose the host's block disks.
dotger_mount_offline_dev() {
  ! mountpoint -q "$root/dev" || { echo 'offline root /dev already mounted' >&2; return 1; }
  mount -t tmpfs -o mode=0755,nosuid tmpfs "$root/dev"
  trap 'status=$?; umount "$root/dev" || exit 1; exit "$status"' EXIT
  mknod -m 0666 "$root/dev/null" c 1 3
  mknod -m 0666 "$root/dev/zero" c 1 5
  mknod -m 0666 "$root/dev/random" c 1 8
  mknod -m 0666 "$root/dev/urandom" c 1 9
}
dotger_unmount_offline_dev() {
  umount "$root/dev"
  trap - EXIT
}
