"""Fixed, fresh-only tmpfs setup for the separate DEV stream profile.

Only live.prepare calls prepare_work(). Broker calls only observe_work(); no
request can select a path, quota, namespace, mount option or expected binding.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat

import dotger_image as image

RUNTIME = Path('/run/dotger-installer')
SOURCE = 'dotger-installer-stream-work'
QUOTA_BYTES = 2 * image.GIB
MEMORY_RESERVE_BYTES = image.GIB
MAX_MOUNTINFO = 8 * image.MIB


def available_memory():
    value = Path('/proc/meminfo').read_text('ascii')
    rows = re.findall(r'^MemAvailable:\s+([0-9]+) kB$', value, re.MULTILINE)
    image.require(len(rows) == 1, 'STREAM_MEMORY_OBSERVATION_REQUIRED')
    return int(rows[0]) * 1024


def parse_mounts(raw, target):
    image.require(type(raw) is bytes and len(raw) <= MAX_MOUNTINFO, 'STREAM_WORK_MOUNTINFO_INVALID')
    found = []
    for line in raw.decode('ascii', 'strict').splitlines():
        fields = line.split()
        image.require(len(fields) >= 10 and '-' in fields, 'STREAM_WORK_MOUNTINFO_INVALID')
        separator = fields.index('-')
        image.require(separator >= 6 and len(fields) == separator + 4, 'STREAM_WORK_MOUNTINFO_INVALID')
        if fields[4] != Path(target).as_posix():
            continue
        image.require(fields[0].isdigit() and int(fields[0]) > 0 and re.fullmatch(r'[0-9]+:[0-9]+', fields[2]),
                      'STREAM_WORK_MOUNTINFO_INVALID')
        found.append({'mountId': int(fields[0]), 'majorMinor': fields[2], 'root': fields[3],
                      'target': fields[4], 'options': sorted(set(fields[5].split(','))),
                      'filesystem': fields[separator + 1], 'source': fields[separator + 2],
                      'superOptions': sorted(set(fields[separator + 3].split(',')))})
    return found


def mounts():
    with Path('/proc/self/mountinfo').open('rb') as source:
        raw = source.read(MAX_MOUNTINFO + 1)
    return parse_mounts(raw, RUNTIME / 'work')


def namespace_id():
    return Path('/proc/self/ns/mnt').stat().st_ino


@contextmanager
def work_fd():
    image.ensure_linux()
    image.require(os.geteuid() == 0, 'STREAM_WORK_ROOT_REQUIRED')
    target = RUNTIME / 'work'
    for directory in [target, *target.parents]:
        info = directory.lstat()
        image.require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and info.st_gid == 0
                      and not info.st_mode & 0o022, 'STREAM_WORK_PATH_UNTRUSTED')
    descriptor = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(descriptor)
        image.require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and info.st_gid == 0
                      and stat.S_IMODE(info.st_mode) == 0o700, 'STREAM_WORK_PATH_UNTRUSTED')
        yield descriptor, info
        after = target.stat()
        image.require((after.st_dev, after.st_ino) == (info.st_dev, info.st_ino), 'STREAM_WORK_PATH_CHANGED')
    finally:
        os.close(descriptor)


def trusted_record(path):
    info = path.lstat()
    image.require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_gid == 0
                  and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600, 'STREAM_WORK_SETUP_UNTRUSTED')
    return image.json_read(path)


def fd_mount_id(descriptor):
    image.require(type(descriptor) is int and descriptor >= 0, 'STREAM_WORK_MOUNTINFO_INVALID')
    with Path('/proc/self/fdinfo/' + str(descriptor)).open('rb') as source:
        raw = source.read(4097)
    image.require(type(raw) is bytes and len(raw) <= 4096 and raw.isascii(), 'STREAM_WORK_MOUNTINFO_INVALID')
    rows = [line for line in raw.decode('ascii').splitlines() if line.startswith('mnt_id:')]
    image.require(len(rows) == 1, 'STREAM_WORK_MOUNTINFO_INVALID')
    match = re.fullmatch(r'mnt_id:[ \t]*([0-9]+)[ \t]*', rows[0])
    image.require(match is not None and int(match[1]) > 0, 'STREAM_WORK_MOUNTINFO_INVALID')
    return int(match[1])


def current_mount(descriptor, info):
    rows = mounts()
    mount_id = fd_mount_id(descriptor)
    image.require(len({row['mountId'] for row in rows}) == len(rows), 'STREAM_WORK_DEDICATED_MOUNT_REQUIRED')
    selected = [row for row in rows if row['mountId'] == mount_id]
    image.require(len(selected) == 1, 'STREAM_WORK_DEDICATED_MOUNT_REQUIRED')
    value = selected[0]
    image.require(value['source'] == SOURCE and value['filesystem'] == 'tmpfs' and value['root'] == '/'
                  and {'rw', 'nodev', 'nosuid', 'noexec'} <= set(value['options'])
                  and 'ro' not in value['options'] and 'rw' in value['superOptions']
                  and value['majorMinor'] == str(os.major(info.st_dev)) + ':' + str(os.minor(info.st_dev)),
                  'STREAM_WORK_MOUNT_SECURITY_REQUIRED')
    volume = os.fstatvfs(descriptor)
    quota = volume.f_blocks * volume.f_frsize
    image.require(quota == QUOTA_BYTES, 'STREAM_WORK_EXACT_QUOTA_REQUIRED')
    return {**value, 'device': info.st_dev, 'inode': info.st_ino, 'quotaBytes': quota,
            'mountNamespace': namespace_id()}


def observe_work(expected=None):
    """Read-only broker admission, including its own lifetime namespace pin."""
    with work_fd() as (descriptor, info):
        actual = current_mount(descriptor, info)
        record = trusted_record(RUNTIME / 'stream-work-mount.json')
        fields = {'schemaVersion', 'format', 'state', 'mount', 'minimumMemoryAccepted'}
        image.require(type(record) is dict and set(record) == fields
                      and type(record['schemaVersion']) is int and record['schemaVersion'] == 1
                      and record['format'] == 'dotger-installer-stream-work-v1' and record['state'] == 'READY'
                      and record['minimumMemoryAccepted'] is False and type(record['mount']) is dict
                      and set(record['mount']) == set(actual), 'STREAM_WORK_SETUP_UNTRUSTED')
        prepared = record['mount']
        for field in ('mountId', 'device', 'inode', 'quotaBytes', 'mountNamespace'):
            image.require(type(prepared[field]) is int and prepared[field] > 0, 'STREAM_WORK_SETUP_UNTRUSTED')
        for field in actual:
            if field not in ('mountId', 'mountNamespace'):
                image.require(prepared[field] == actual[field], 'STREAM_WORK_BINDING_CHANGED')
        if prepared['mountNamespace'] == actual['mountNamespace']:
            image.require(prepared['mountId'] == actual['mountId'], 'STREAM_WORK_BINDING_CHANGED')
        if expected is not None:
            image.require(actual == expected, 'STREAM_WORK_BINDING_CHANGED')
        # Keep the existing core observations; this adds no override or claim
        # that the unmeasured complete formatter fits a particular RAM size.
        import stream_install
        stream_install.staging_capacity(RUNTIME / 'work')
        return actual


def prepare_work():
    """One prepare-service mount; failures preserve intent and existing bytes."""
    image.require(available_memory() >= QUOTA_BYTES + MEMORY_RESERVE_BYTES,
                  'STREAM_WORK_INITIAL_MEMORY_RESERVE_REQUIRED')
    intent = RUNTIME / 'stream-work-setup.json'
    receipt = RUNTIME / 'stream-work-mount.json'
    with work_fd() as (descriptor, _):
        image.require(not os.listdir(descriptor) and not mounts(), 'STREAM_WORK_FRESH_EMPTY_DIRECTORY_REQUIRED')
        image.require(not intent.exists() and not intent.is_symlink()
                      and not receipt.exists() and not receipt.is_symlink(), 'STREAM_WORK_SETUP_ALREADY_ATTEMPTED')
        image.atomic_json(intent, {'schemaVersion': 1, 'state': 'MOUNT_INTENT', 'quotaBytes': QUOTA_BYTES,
                                  'minimumMemoryAccepted': False})
    # The existing preparer intentionally uses the shared mount namespace. No
    # corresponding mount operation or new capability is added to installerd.
    image.run(['mount', '-t', 'tmpfs', '-o',
               'size=2147483648,mode=0700,uid=0,gid=0,nosuid,nodev,noexec', SOURCE, RUNTIME / 'work'])
    with work_fd() as (descriptor, info):
        actual = current_mount(descriptor, info)
        image.atomic_json(receipt, {'schemaVersion': 1, 'format': 'dotger-installer-stream-work-v1',
                                   'state': 'READY', 'mount': actual, 'minimumMemoryAccepted': False})
    return observe_work()
