"""Small root-private updater store. Import does not inspect or mutate the host."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

import dotger_image as image

require = image.require
ROOT = Path('/os-state/update')
CONFIG = Path('/etc/dotger/updater.json')
MAX_JSON = 256 * 1024


def root():
    image.ensure_linux()
    require(os.geteuid() == 0, 'UPDATER_ROOT_REQUIRED')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value):
    require(type(value) is str and re.fullmatch('[a-f0-9]{64}', value), 'UPDATER_DIGEST_REQUIRED')
    return value


def identifier(value, prefix):
    require(type(value) is str and re.fullmatch(prefix + '_[a-f0-9]{32}', value), 'UPDATER_ID_REQUIRED')
    return value


def regular_metadata(info, *, private=False):
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
            and info.st_mode & (0o077 if private else 0o022) == 0, 'UPDATER_UNTRUSTED_FILE')


def read_bytes(path, maximum=MAX_JSON):
    path = Path(path)
    image.private_directory(path.parent, root_required=True)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        before = os.fstat(fd)
        regular_metadata(before)
        require(0 < before.st_size <= maximum, 'UPDATER_METADATA_LIMIT')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            raw = stream.read(maximum + 1)
        after, published = os.fstat(fd), path.lstat()
        require(len(raw) <= maximum and all(getattr(before, k) == getattr(after, k) == getattr(published, k)
                for k in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns', 'st_nlink')),
                'UPDATER_INPUT_CHANGED')
        return raw
    finally:
        os.close(fd)


def read(path):
    return image.oskit.strict_json(read_bytes(path))


def write(path, value, *, replace=False):
    image.private_directory(Path(path).parent, root_required=True)
    image.atomic_json(path, value, replace=replace)


def prepare_directory(parent, name):
    parent = image.private_directory(parent, root_required=True)
    require(re.fullmatch('[a-zA-Z0-9_.-]+', name) and name not in ('.', '..'), 'UPDATER_DIRECTORY_NAME')
    path = parent / name
    try:
        path.mkdir(mode=0o700)
        image.sync_dir(parent)
    except FileExistsError:
        pass
    return image.private_directory(path, root_required=True)


@contextmanager
def lock(name='executor.lock', *, wait_seconds=0):
    root()
    import fcntl
    directory = image.private_directory(ROOT, root_required=True)
    require(re.fullmatch('[a-z.-]+', name), 'UPDATER_LOCK_NAME')
    fd = os.open(directory / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600, 'UPDATER_LOCK_UNTRUSTED')
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def config():
    root()
    value = read(CONFIG)
    require(type(value) is dict and set(value) == {'schemaVersion', 'channel', 'metadataUrl', 'targetsUrl',
            'bootstrapSha256', 'maximumReleaseBytes', 'reserveBytes'} and type(value['schemaVersion']) is int
            and value['schemaVersion'] == 1, 'UPDATER_CONFIG_SCHEMA')
    image.name(value['channel']); digest(value['bootstrapSha256'])
    require(type(value['maximumReleaseBytes']) is int and 1 <= value['maximumReleaseBytes'] <= 64 * image.GIB
            and type(value['reserveBytes']) is int and image.GIB <= value['reserveBytes'] <= 64 * image.GIB,
            'UPDATER_CAPACITY_POLICY')
    return value
