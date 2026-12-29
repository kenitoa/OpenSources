"""Isolated USB release builder: new COW disks, independent VARS, no host disks.

All six powered-off builder disks are read-only qcow2 backing inputs. Only the
new overlay namespace is writable. No original VM is started and no kill or
automatic restart/replay is provided.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / '.runtime/phase3-a'


def lab_directory(run_id):
    if not re.fullmatch(r'[0-9]{8}(?:-[a-z0-9]{1,16})?', run_id):
        raise ValueError('USB builder run must be YYYYMMDD with an optional short suffix')
    lab = ROOT / '.runtime' / ('usb-build-' + run_id)
    if lab.resolve() != lab or lab.is_symlink():
        raise ValueError('USB builder requires a local directory without links')
    return lab


LAB = lab_directory(os.environ.get('DOTGER_USB_RUN', '20261024'))
RELEASE = LAB.with_name(LAB.name.replace('usb-build-', 'usb-release-', 1))
QEMU = ROOT / '.tools/qemu'
PORT, HTTPS_PORT = 32265, 32266
DISKS = (('os.qcow2', 'os', 'DOTGER_PHASE3_OS'), ('data.qcow2', 'data', 'DOTGER_PHASE3_DATA'),
         ('install-target.qcow2', 'install', 'DOTGER_INSTALL_TARGET'),
         ('media-build.qcow2', 'media', 'DOTGER_MEDIA_BUILD'),
         ('media-build-r5.qcow2', 'media_r5', 'DOTGER_MEDIA_BUILD_R5'),
         ('media-build-r8.qcow2', 'media_r8', 'DOTGER_BUILD_R8'))


def emit(value): print(json.dumps(value, sort_keys=True), flush=True)


def save(name, value):
    path = LAB / name
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, sort_keys=True, indent=2); stream.write('\n'); stream.flush(); os.fsync(stream.fileno())


def identity(path):
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def regular(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT.resolve()) or path.stat().st_nlink != 1:
        raise RuntimeError('WORKSPACE_SINGLE_LINK_INPUT_REQUIRED')
    return path.resolve()


def sha(path):
    path = regular(path); before = identity(path); h = hashlib.sha256(); consumed = 0; last = time.monotonic()
    with path.open('rb') as stream:
        while block := stream.read(8 << 20):
            h.update(block); consumed += len(block)
            if time.monotonic() - last >= 15:
                emit({'phase': 'hash-read-only-input', 'file': path.name, 'bytesRead': consumed, 'totalBytes': before[2]}); last = time.monotonic()
    if identity(path) != before: raise RuntimeError('BACKING_INPUT_CHANGED_DURING_READ')
    return h.hexdigest()


def windows_query(script):
    # CIM returns the full workspace path. The Windows locale and console
    # code page may differ when the launcher runs under a UTF-8 terminal.
    result = subprocess.run(['powershell', '-NoProfile', '-Command',
                             '[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new();' + script],
                            capture_output=True, text=True, encoding='utf8', check=True, timeout=15)
    return json.loads(result.stdout)


def process(pid):
    if type(pid) is not int or pid <= 0: raise RuntimeError('PID_REQUIRED')
    return windows_query("$p=Get-CimInstance Win32_Process -Filter 'ProcessId=" + str(pid) + "'; if ($null -eq $p) {'null'} else { [pscustomobject]@{pid=$p.ProcessId; creation=$p.CreationDate.ToUniversalTime().ToString('o'); executable=$p.ExecutablePath; commandLine=$p.CommandLine} | ConvertTo-Json -Compress }")


def ssh(command):
    return ['ssh', '-i', str(ROOT / '.runtime/vm/id_ed25519'), '-p', str(PORT), '-o', 'BatchMode=yes',
            '-o', 'IdentitiesOnly=yes', '-o', 'ConnectTimeout=5', '-o', 'StrictHostKeyChecking=accept-new',
            '-o', 'UserKnownHostsFile=' + str(LAB / 'known_hosts'), 'dotger@127.0.0.1', command]


def owned():
    name = 'state-boot2.json' if (LAB / 'state-boot2.json').is_file() else 'state.json'
    state = json.loads((LAB / name).read_bytes()); observed = process(state['process']['pid'])
    if observed is None: return state, None
    if observed != state['process']: raise RuntimeError('OWNED_EXACT_PROCESS_IDENTITY_REQUIRED')
    return state, observed


def attach_output():
    """One explicit second boot, preserving all first-boot overlays as backing."""
    first, running = owned()
    if running is not None or (LAB / 'state-boot2.json').exists() or not (LAB / 'powered-off.json').is_file():
        raise RuntimeError('FIRST_NORMAL_SHUTDOWN_REQUIRED_NO_REPLAY')
    if windows_query("[int]@(Get-CimInstance Win32_Process -Filter \"Name='qemu-system-x86_64.exe'\").Count | ConvertTo-Json -Compress") != 0:
        raise RuntimeError('ALL_PRIOR_QEMU_MUST_BE_OFF')
    for port in (PORT, HTTPS_PORT):
        with socket.socket() as probe: probe.bind(('127.0.0.1', port))
    second = LAB / 'boot2'
    if second.exists(): raise RuntimeError('NEW_SECOND_BOOT_NAMESPACE_REQUIRED_PRESERVE_EXISTING')
    second.mkdir(mode=0o700)
    frozen = {}
    for filename, _ident, _serial in DISKS:
        source = regular(LAB / filename)
        frozen[filename] = {'identity': identity(source), 'sha256': sha(source)}
        subprocess.run([str(QEMU / 'qemu-img.exe'), 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', '../' + filename, filename],
                       cwd=second, check=True, capture_output=True)
    frozen['uefi-vars.fd'] = {'identity': identity(LAB / 'uefi-vars.fd'), 'sha256': sha(LAB / 'uefi-vars.fd')}
    shutil.copyfile(LAB / 'uefi-vars.fd', second / 'uefi-vars.fd')
    save('boot1-freeze.json', {'schemaVersion': 1, 'files': frozen})
    output = LAB / 'output-128g.qcow2'
    if output.exists(): raise RuntimeError('NEW_OUTPUT_FILE_REQUIRED')
    save('output-create-intent.json', {'path': str(output.relative_to(ROOT)), 'virtualBytes': 128 << 30, 'serial': 'DOTGER_USB_BUILD_OUT',
                                     'newRegularFileOnly': True, 'physicalDeviceAccess': False})
    subprocess.run([str(QEMU / 'qemu-img.exe'), 'create', '-f', 'qcow2', output.name, '128G'], cwd=LAB, capture_output=True, check=True)
    info = json.loads(subprocess.run([str(QEMU / 'qemu-img.exe'), 'info', '--output=json', output.name], cwd=LAB,
                                    capture_output=True, text=True, encoding='utf8', check=True).stdout)
    if info.get('format') != 'qcow2' or info.get('virtual-size') != 128 << 30 or info.get('backing-filename') or not regular(output):
        raise RuntimeError('NEW_STANDALONE_128_GIB_OUTPUT_REQUIRED')
    relative = lambda path: path.relative_to(ROOT).as_posix()
    original = json.loads((LAB / 'launch-intent.json').read_bytes())['argv']
    args = list(original)
    for index, value in enumerate(args):
        if value == '-uuid': args[index + 1] = str(uuid.uuid4())
        elif value == '-name': args[index + 1] = 'dotger-usb-builder-output'
        for filename in [item[0] for item in DISKS] + ['uefi-vars.fd', 'serial-private.log']:
            args[index] = args[index].replace(relative(LAB / filename), relative(second / filename))
    args += ['-drive', 'if=none,id=usb_output,format=qcow2,file=' + relative(output),
             '-device', 'virtio-blk-pci,drive=usb_output,serial=DOTGER_USB_BUILD_OUT']
    save('launch-intent-boot2.json', {'schemaVersion': 1, 'argv': args, 'automaticReplay': False, 'newOutput': info,
                                     'priorProcess': first['process'], 'boot1FreezeSha256': sha(LAB / 'boot1-freeze.json')})
    with (second / 'qemu.stdout.log').open('xb') as out, (second / 'qemu.stderr.log').open('xb') as err:
        child = subprocess.Popen(args, cwd=ROOT, stdout=out, stderr=err, creationflags=subprocess.CREATE_NO_WINDOW)
    time.sleep(1)
    if child.poll() is not None: raise RuntimeError('SECOND_BOOT_EXITED_PRESERVE_LOGS')
    observed = process(child.pid)
    if observed is None or observed['commandLine'] != subprocess.list2cmdline(args): raise RuntimeError('SECOND_PROCESS_IDENTITY_UNPROVEN_NO_RETRY')
    save('state-boot2.json', {'schemaVersion': 1, 'process': observed, 'generation': 2, 'sshPort': PORT, 'httpsPort': HTTPS_PORT,
                             'memoryMiB': 3072, 'automaticReplay': False, 'originalVMStarted': False, 'outputSerial': 'DOTGER_USB_BUILD_OUT'})
    emit({'phase': 'builder-output-started', 'pid': child.pid, 'sshPort': PORT, 'newOutputVirtualBytes': 128 << 30})


def start():
    if os.name != 'nt': raise RuntimeError('WINDOWS_QEMU_TOOLCHAIN_REQUIRED')
    count = windows_query("[int]@(Get-CimInstance Win32_Process -Filter \"Name='qemu-system-x86_64.exe'\").Count | ConvertTo-Json -Compress")
    if count != 0: raise RuntimeError('ALL_PRIOR_QEMU_MUST_BE_OFF')
    for port in (PORT, HTTPS_PORT):
        with socket.socket() as probe: probe.bind(('127.0.0.1', port))
    if LAB.exists(): raise RuntimeError('NEW_BUILDER_NAMESPACE_REQUIRED_PRESERVE_EXISTING')
    LAB.mkdir(mode=0o700)
    sources = {}
    for filename, _ident, _serial in DISKS:
        path = regular(BASE / filename)
        # Windows QEMU corrupts non-ASCII absolute filenames in its JSON output.
        # Keep image arguments ASCII and workspace-relative, as the existing lab.
        chain = json.loads(subprocess.run([str(QEMU / 'qemu-img.exe'), 'info', '--output=json', '--backing-chain', path.relative_to(ROOT).as_posix()], cwd=ROOT, capture_output=True, text=True, encoding='utf8', check=True).stdout)
        for node in chain:
            if node.get('data-file') or node.get('encrypted'): raise RuntimeError('EXTERNAL_OR_ENCRYPTED_BACKING_FORBIDDEN')
            source = regular(Path(node['filename']))
            key = str(source.relative_to(ROOT))
            if key not in sources:
                sources[key] = {'identity': identity(source), 'sha256': sha(source)}
                emit({'phase': 'input-hashed', 'path': key, 'sha256': sources[key]['sha256']})
        if chain[0]['format'] != 'qcow2': raise RuntimeError('QCOW2_BUILDER_INPUT_REQUIRED')
        backing = Path(os.path.relpath(path, LAB)).as_posix()
        subprocess.run([str(QEMU / 'qemu-img.exe'), 'create', '-f', 'qcow2', '-F', 'qcow2', '-b', backing, filename], cwd=LAB, check=True, capture_output=True)
    regular(BASE / 'uefi-vars.fd'); shutil.copyfile(BASE / 'uefi-vars.fd', LAB / 'uefi-vars.fd')
    sources[str((BASE / 'uefi-vars.fd').relative_to(ROOT))] = {'identity': identity(BASE / 'uefi-vars.fd'), 'sha256': sha(BASE / 'uefi-vars.fd')}
    save('input-freeze.json', {'schemaVersion': 1, 'sources': sources, 'originalVMStarted': False, 'hostDiskAccess': False})
    relative = lambda path: path.relative_to(ROOT).as_posix()
    args = [str(QEMU / 'qemu-system-x86_64.exe'), '-name', 'dotger-usb-builder', '-uuid', str(uuid.uuid4()),
            '-machine', 'q35', '-accel', 'tcg,thread=multi,tb-size=128', '-cpu', 'max', '-smp', '4', '-m', '3072',
            '-L', relative(QEMU / 'share'), '-drive', 'if=pflash,format=raw,readonly=on,file=' + relative(QEMU / 'share/edk2-x86_64-code.fd'),
            '-drive', 'if=pflash,format=raw,file=' + relative(LAB / 'uefi-vars.fd')]
    # Preserve the six original device order/serials and the NIC PCI position.
    for filename, ident, serial in DISKS[:3]:
        args += ['-drive', 'if=none,id=' + ident + ',format=qcow2,file=' + relative(LAB / filename), '-device', 'virtio-blk-pci,drive=' + ident + ',serial=' + serial]
    args += ['-drive', 'if=virtio,format=raw,readonly=on,file=' + relative(ROOT / '.runtime/vm/seed.iso'),
             '-netdev', f'user,id=net0,hostfwd=tcp:127.0.0.1:{PORT}-:22,hostfwd=tcp:127.0.0.1:{HTTPS_PORT}-:8443',
             '-device', 'virtio-net-pci,netdev=net0', '-device', 'virtio-rng-pci', '-display', 'none',
             '-serial', 'file:' + relative(LAB / 'serial-private.log'), '-monitor', 'none']
    for filename, ident, serial in DISKS[3:]:
        args += ['-drive', 'if=none,id=' + ident + ',format=qcow2,file=' + relative(LAB / filename), '-device', 'virtio-blk-pci,drive=' + ident + ',serial=' + serial]
    save('launch-intent.json', {'schemaVersion': 1, 'argv': args, 'sourceFreezeSha256': sha(LAB / 'input-freeze.json'), 'automaticReplay': False})
    with (LAB / 'qemu.stdout.log').open('xb') as output, (LAB / 'qemu.stderr.log').open('xb') as error:
        child = subprocess.Popen(args, cwd=ROOT, stdout=output, stderr=error, creationflags=subprocess.CREATE_NO_WINDOW)
    time.sleep(1)
    if child.poll() is not None: raise RuntimeError('NEW_BUILDER_EXITED_PRESERVE_LOGS')
    observed = process(child.pid)
    if observed is None or observed['commandLine'] != subprocess.list2cmdline(args): raise RuntimeError('NEW_PROCESS_IDENTITY_UNPROVEN_NO_RETRY')
    save('state.json', {'schemaVersion': 1, 'process': observed, 'sshPort': PORT, 'httpsPort': HTTPS_PORT,
                        'memoryMiB': 3072, 'automaticReplay': False, 'originalVMStarted': False})
    emit({'phase': 'builder-started', 'pid': child.pid, 'sshPort': PORT, 'memoryMiB': 3072})


def verify():
    _state, running = owned()
    if running is not None: raise RuntimeError('POWER_OFF_OWNED_BUILDER_BEFORE_FINAL_BACKING_VERIFICATION')
    frozen = json.loads((LAB / 'input-freeze.json').read_bytes()); results = {}
    for relative, expected in frozen['sources'].items():
        path = ROOT / relative
        results[relative] = identity(path) == expected['identity'] and sha(path) == expected['sha256']
    if (LAB / 'boot1-freeze.json').is_file():
        for relative, expected in json.loads((LAB / 'boot1-freeze.json').read_bytes())['files'].items():
            path = LAB / relative
            results['boot1/' + relative] = identity(path) == expected['identity'] and sha(path) == expected['sha256']
    save('backing-verification.json', {'schemaVersion': 1, 'originalInputsUnchanged': all(results.values()), 'files': results})
    emit({'originalInputsUnchanged': all(results.values())})
    if not all(results.values()): raise RuntimeError('ORIGINAL_BACKING_CHANGED')


def stop():
    state, running = owned()
    if running is None: raise RuntimeError('ALREADY_OFF_REQUIRES_OBSERVATION_NO_REPLAY')
    suffix = '-boot2' if state.get('generation') == 2 else ''
    save('stop-intent' + suffix + '.json', {'schemaVersion': 1, 'process': running, 'forcedKill': False})
    result = subprocess.run(ssh('sudo shutdown -h now'), capture_output=True, timeout=15)
    for _ in range(55):
        observed = process(state['process']['pid'])
        if observed is None:
            save('powered-off' + suffix + '.json', {'schemaVersion': 1, 'process': running, 'shutdownConfirmed': True, 'forcedKill': False,
                                      'sshExitCode': result.returncode}); emit({'shutdownConfirmed': True}); return
        if observed != running: raise RuntimeError('PROCESS_IDENTITY_CHANGED_PRESERVE')
        time.sleep(1)
    raise RuntimeError('NORMAL_SHUTDOWN_PENDING_PRESERVE_NO_FORCE_KILL')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('operation', choices=('start', 'attach-output', 'probe', 'stop', 'verify-base'))
    args = parser.parse_args()
    if args.operation == 'start': start()
    elif args.operation == 'attach-output': attach_output()
    elif args.operation == 'stop': stop()
    elif args.operation == 'verify-base': verify()
    else:
        owned(); result = subprocess.run(ssh('uname -s; python3 --version; findmnt -n -o TARGET,SOURCE,FSTYPE /data'), capture_output=True, text=True, timeout=15)
        print(result.stdout, end=''); raise SystemExit(result.returncode)
