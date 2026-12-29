#!/usr/bin/env python3
"""Derive a new offline Recovery root with all DATA writers disabled."""
import argparse
import os
from pathlib import Path

import dotger_image as image


DISABLED = ('docker.service', 'docker.socket', 'containerd.service', 'dotger-hostd.service',
            'dotger-control.service', 'dotger-worker.service', 'dotger-fleet.service', 'dotger-agent.service',
            'dotger-console.service', 'dotger-backup-init.service', 'dotger-fleet-init.service', 'dotger-firstboot.service', 'dotger-firstboot-identity.service',
            'dotger-updater.service', 'dotger-update-boot.service', 'dotger-update-rauc-config.service',
            'rauc.service', 'dotger-application-recovery.service',
            'dotger-mount-state.service', 'dotger-maintenance.service', 'systemd-networkd.service',
            'systemd-networkd.socket', 'systemd-resolved.service', r'os\x2dstate.mount', 'data.mount', 'efi.mount')


def configure(tree, source):
    system = tree / 'etc/systemd/system'
    for unit in DISABLED:
        for directory in ('multi-user.target.wants', 'local-fs.target.wants', 'sockets.target.wants'):
            link = system / directory / unit
            image.require(not link.exists() or link.is_symlink(), 'UNEXPECTED_RECOVERY_WANT_FILE')
            if link.is_symlink():
                link.unlink()
        path = system / unit
        if path.exists() or path.is_symlink():
            image.require(path.is_file() or path.is_symlink(), 'UNEXPECTED_RECOVERY_UNIT')
            path.unlink()
        path.symlink_to('/dev/null')
    image.run(['install', '-m', '0755', source / 'os/installer/dotger-recovery', tree / 'usr/local/libexec/dotger-recovery'])
    image.run(['install', '-m', '0644', source / 'os/installer/dotger-recovery.service', system / 'dotger-recovery.service'])
    (system / 'multi-user.target.wants/dotger-recovery.service').symlink_to('../dotger-recovery.service')
    image.atomic_json(tree / 'etc/dotger/recovery-policy.json', {
        'schemaVersion': 1, 'profile': 'local-read-only-diagnostics', 'dataAutoMount': False,
        'offlineDataCheck': 'manual-read-only-ext4', 'journalReplayEnabled': False,
        'dataWriteAuthorized': False,
        'dockerEnabled': False, 'repairEnabled': False, 'reinstallPreservingDataEnabled': False}, mode=0o644)


def prepare(root_tree, output, workspace):
    image.ensure_linux()
    image.require(os.geteuid() == 0, 'ROOT_RECOVERY_BUILDER_REQUIRED')
    root_tree = image.audit_root(root_tree)
    output = image.output_path(output, workspace)
    image.require(not output.exists() and not output.is_symlink(), 'NEW_RECOVERY_ROOT_REQUIRED')
    image.run(['cp', '-a', '--no-preserve=ownership', root_tree, output])
    image.run(['find', output, '-xdev', '-type', 'd', '!', '-perm', '-1000', '-exec', 'chmod', 'go-w', '--', '{}', '+'])
    os.chown(output, 0, 0)
    output.chmod(0o755)
    configure(output, Path(__file__).resolve().parents[2])
    image.audit_root(output)
    return {'state': 'RECOVERY_DIAGNOSTICS_ROOT_PREPARED', 'repairEnabled': False, 'bootTested': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('root-tree', 'output', 'workspace'):
        parser.add_argument('--' + key, type=Path, required=True)
    args = parser.parse_args()
    print(__import__('json').dumps(prepare(args.root_tree, args.output, args.workspace)))
