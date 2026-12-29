"""RAUC 1.13 system D-Bus transport, pinned to one root-owned unique owner.

GIO is provided by Debian python3-gi. No caller-selected bus, options or URL.
"""
import re
import subprocess
import tempfile
import time

import update_store as store

require = store.require
NAME = 'de.pengutronix.rauc'
INTERFACE = NAME + '.Installer'


def _hook_output(bundle, mode):
    """Read one literal SquashFS member; no extraction, shell, mount or hook execution."""
    store.root()
    require(mode in ('-lln', '-cat'), 'RAUC_HOOK_READER_MODE')
    # prlimit avoids preexec_fn in a process whose GIO connection may own a
    # native background thread. Every argument is fixed and no shell is used.
    argv = ['/usr/bin/prlimit', '--fsize=8192:8192', '--cpu=30:30', '--as=268435456:268435456', '--',
            '/usr/bin/unsquashfs', mode, '-no-progress', '-no-wildcards', '-processors', '1',
            '-data-queue', '4', '-frag-queue', '4']
    if mode == '-lln':
        argv += ['-d', '/dotger-validated-bundle']
    argv += [str(bundle), 'slot-hook']
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as diagnostic:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=output, stderr=diagnostic,
                                timeout=45, check=False, close_fds=True,
                                env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C', 'TZ': 'UTC'})
        output.seek(0); raw = output.read(8193)
        require(result.returncode == 0 and len(raw) <= 8192, 'RAUC_BUNDLE_HOOK_READ_FAILED')
        return raw


def validate_hook_bytes(listing, content):
    import rauc_adapter
    try:
        rows = listing.decode('ascii').splitlines()
    except (UnicodeError, AttributeError):
        raise store.image.Rejected('RAUC_BUNDLE_HOOK_METADATA_INVALID') from None
    # -lln with a fixed display prefix gives numeric ids and an exact member.
    # A symlink, directory, setuid bit, unexpected size or duplicate is rejected
    # before the content reader runs and before RAUC executes any bundle hook.
    selected = [row for row in rows if row.endswith(' /dotger-validated-bundle/slot-hook') or '/dotger-validated-bundle/slot-hook ' in row]
    pattern = r'-rwxr-xr-x\s+[0-9]+/[0-9]+\s+' + str(len(rauc_adapter.LAUNCHER)) + r'\s+[0-9]{4}-[0-9]{2}-[0-9]{2}\s+[0-9]{2}:[0-9]{2}\s+/dotger-validated-bundle/slot-hook'
    require(len(selected) == 1 and re.fullmatch(pattern, selected[0]), 'RAUC_BUNDLE_HOOK_METADATA_INVALID')
    if content is not None:
        require(type(content) is bytes and content == rauc_adapter.LAUNCHER, 'RAUC_BUNDLE_HOOK_BYTES_INVALID')
    return True


def inspect_hook_bytes(bundle):
    listing = _hook_output(bundle, '-lln')
    validate_hook_bytes(listing, None)
    validate_hook_bytes(listing, _hook_output(bundle, '-cat'))


def validate_bundle(value, metadata):
    require(type(value) is dict and value.get('update', {}).get('compatible') == store.image.PROFILE
            and value.get('bundle', {}).get('format') == 'verity' and not value.get('handler')
            and value.get('hooks', {}).get('filename') == 'slot-hook'
            and not value.get('hooks', {}).get('hooks'), 'RAUC_UNAPPROVED_BUNDLE_POLICY')
    images = value.get('images')
    require(type(images) is list and len(images) == 1, 'RAUC_EXACT_ROOT_IMAGE_REQUIRED')
    row = images[0]
    require(row.get('slot-class') == 'rootfs' and row.get('filename') == 'rootfs.img'
            and row.get('hooks') == ['install'] and not row.get('adaptive') and not row.get('variant')
            and row.get('checksum') == metadata['sha256'] and row.get('size') == metadata['slotBytes'],
            'RAUC_ROOT_IMAGE_POLICY_MISMATCH')
    return value


def validate_installation(rows, slot, operation, root_sha256, root_bytes):
    require(type(rows) is list and len(rows) == 2, 'RAUC_EXACT_AB_SLOTS_REQUIRED')
    selected = [row for name, row in rows if row.get('bootname') == slot]
    require(len(selected) == 1, 'RAUC_TARGET_STATUS_UNAVAILABLE')
    value = selected[0]
    require(value.get('installed.transaction') == operation and value.get('status') == 'ok'
            and value.get('sha256') == root_sha256 and value.get('size') == root_bytes,
            'RAUC_INSTALLATION_PROVENANCE_MISMATCH')
    return {'operationId': operation, 'slot': slot, 'rootSha256': root_sha256, 'rootBytes': root_bytes}


class RaucBus:
    def __init__(self):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        # Activate only the fixed RAUC service, then resolve its unique owner.
        self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                           'StartServiceByName', GLib.Variant('(su)', (NAME, 0)), None,
                           Gio.DBusCallFlags.NONE, 30000, None)
        self.owner = self.owner_now()
        uid = self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                                 'GetConnectionUnixUser', GLib.Variant('(s)', (self.owner,)), None,
                                 Gio.DBusCallFlags.NONE, 10000, None).unpack()[0]
        require(uid == 0 and self.owner.startswith(':'), 'RAUC_ROOT_UNIQUE_OWNER_REQUIRED')

    def owner_now(self):
        return self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                                  'GetNameOwner', self.GLib.Variant('(s)', (NAME,)), None,
                                  self.Gio.DBusCallFlags.NONE, 10000, None).unpack()[0]

    def call(self, method, signature=None, arguments=()):
        require(self.owner_now() == self.owner, 'RAUC_OWNER_CHANGED')
        params = None if signature is None else self.GLib.Variant(signature, arguments)
        result = self.bus.call_sync(self.owner, '/', INTERFACE, method, params, None,
                                    self.Gio.DBusCallFlags.NO_AUTO_START, 30000, None)
        require(self.owner_now() == self.owner, 'RAUC_OWNER_CHANGED')
        return result.unpack()

    def property(self, name):
        require(name in ('Operation', 'LastError', 'BootSlot'), 'RAUC_PROPERTY_FORBIDDEN')
        value = self.bus.call_sync(self.owner, '/', 'org.freedesktop.DBus.Properties', 'Get',
                                  self.GLib.Variant('(ss)', (INTERFACE, name)), None,
                                  self.Gio.DBusCallFlags.NO_AUTO_START, 10000, None).unpack()[0]
        require(self.owner_now() == self.owner, 'RAUC_OWNER_CHANGED')
        return value

    def inspect(self, bundle, metadata):
        value = validate_bundle(self.call('InspectBundle', '(sa{sv})', (str(bundle), {}))[0], metadata)
        inspect_hook_bytes(bundle)
        return value

    def install(self, bundle, operation, before_submit, acknowledged, *, timeout=7200):
        require(self.property('Operation') == 'idle', 'RAUC_ALREADY_BUSY')
        results = []
        def completed(_bus, sender, path, interface, member, parameters, _data):
            if (sender, path, interface, member) == (self.owner, '/', INTERFACE, 'Completed'):
                results.append(parameters.unpack()[0])
        signal = self.bus.signal_subscribe(self.owner, INTERFACE, 'Completed', '/', None,
                                          self.Gio.DBusSignalFlags.NONE, completed, None)
        context = self.GLib.MainContext.default()
        try:
            # Drain pre-existing signals before authorizing the one operation.
            while context.pending():
                context.iteration(False)
            require(not results and self.property('Operation') == 'idle', 'RAUC_STALE_COMPLETION_OR_BUSY')
            before_submit(self.owner)  # fsync SUBMIT_INTENT before method side effect
            self.call('InstallBundle', '(sa{sv})', (str(bundle), {'transaction-id': self.GLib.Variant('s', operation)}))
            acknowledged(self.owner)
            deadline, next_check = time.monotonic() + timeout, 0
            while not results:
                require(time.monotonic() < deadline and self.bus.is_closed() is False, 'RAUC_COMPLETION_UNKNOWN')
                while context.pending():
                    context.iteration(False)
                if time.monotonic() >= next_check:
                    require(self.owner_now() == self.owner, 'RAUC_OWNER_CHANGED')
                    next_check = time.monotonic() + 1
                time.sleep(0.05)
            require(len(results) == 1 and results[0] == 0 and self.property('Operation') == 'idle'
                    and self.property('LastError') == '', 'RAUC_INSTALL_FAILED_OR_UNCORRELATED')
            return {'owner': self.owner, 'operationId': operation, 'completedResult': 0,
                    'slots': self.call('GetSlotStatus')[0]}
        finally:
            self.bus.signal_unsubscribe(signal)
