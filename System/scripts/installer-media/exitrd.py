"""Prepare a RAM-only second pass of Debian's shutdown binary for live-boot."""
import os
from pathlib import Path, PurePosixPath
import shutil
import stat

import dotger_image as image


ROOT = Path("/run/initramfs")
LOADER = "/lib64/ld-linux-x86-64.so.2"
SHUTDOWN = "/usr/lib/systemd/systemd-shutdown"
LIMIT_MIB = 32


def dependencies(listing):
    """Keep the loader's names, including SONAME links, inside the new root."""
    files = {LOADER, SHUTDOWN}
    for line in listing.splitlines():
        fields = line.split()
        if not fields or fields[0] == "linux-vdso.so.1":
            continue
        if len(fields) == 4 and fields[1] == "=>":
            name = fields[2]
        elif len(fields) == 2:
            name = fields[0]
        else:
            raise image.Rejected("EXITRD_DEPENDENCY_UNRESOLVED")
        path = PurePosixPath(name)
        image.require(name.startswith(("/lib/", "/lib64/", "/usr/lib/"))
                      and ".." not in path.parts and str(path) == name, "EXITRD_LIBRARY_PATH_INVALID")
        files.add(name)
    image.require(2 < len(files) <= 64, "EXITRD_LIBRARY_COUNT_INVALID")
    return sorted(files)


def populate(root):
    for directory in ("dev", "proc", "sys", "run", "oldroot", "etc"):
        (root / directory).mkdir()
    (root / "etc/initrd-release").write_text("ID=dotger-live-exitrd\n", encoding="ascii")
    total = 0
    for name in dependencies(image.run([LOADER, "--list", SHUTDOWN], timeout=10)):
        source = Path(name).resolve(strict=True)
        st = source.stat()
        total += st.st_size
        image.require(source.is_relative_to("/usr/lib") and stat.S_ISREG(st.st_mode)
                      and st.st_uid == 0 and not st.st_mode & 0o022 and total <= LIMIT_MIB << 20,
                      "EXITRD_UNTRUSTED_OR_OVERSIZED_INPUT")
        target = root / name[1:]
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as reader, target.open("xb") as writer:
            shutil.copyfileobj(reader, writer, length=256 << 10)
        target.chmod(0o500 if name in (LOADER, SHUTDOWN) else 0o400)

    # PID 1 must never discover a partly built exitrd. Test library resolution
    # without the live root or its ld.so.cache before publishing the entrypoint.
    image.run(["chroot", root, LOADER, "--list", SHUTDOWN], timeout=10)
    image.require(os.access(root / SHUTDOWN[1:], os.X_OK), "EXITRD_NOT_EXECUTABLE")
    (root / "shutdown").symlink_to(SHUTDOWN[1:])
    return total


def prepare():
    st = ROOT.lstat()
    image.require(ROOT.resolve(strict=True) == ROOT and stat.S_ISDIR(st.st_mode)
                  and st.st_uid == st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o700
                  and not ROOT.is_mount() and not any(ROOT.iterdir()), "EXITRD_PRIVATE_EMPTY_ROOT_REQUIRED")
    # Debian initramfs-tools may mount /run noexec. Never relax it globally.
    image.run(["mount", "-t", "tmpfs", "-o", f"mode=0700,nodev,nosuid,exec,size={LIMIT_MIB}M",
               "tmpfs", ROOT], timeout=10)
    try:
        return populate(ROOT)
    except BaseException:
        image.run(["umount", "--internal-only", "--no-canonicalize", "--", ROOT], timeout=10)
        raise
