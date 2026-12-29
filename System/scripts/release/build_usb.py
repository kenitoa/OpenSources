"""Build a fresh DEV USB-to-SSD appliance release in the isolated COW builder.

Existing roots, images, releases and keys are read-only inputs. Source/payload
staging and all output use fresh root-private namespaces; no physical devices.
"""
import argparse
import base64
import hashlib
import io
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD_PIN = '0521da73ff8321a5a3d19379cfa6fe8e02b16817472a8044306a681fde0c588e'
BUILD_PIN = '15ffd4c1c54e7bd397b62a98edc5438dccfbefbf28b536eae3bf5c5087faf4b5'
PUBLIC_RECEIPTS = ('build-result.json', 'size-receipt.json', 'public-signer.json', 'media-inputs.json',
                   'payload-consumed.json', 'source-root-before.json', 'iso/installer.iso.json',
                   'product-source-inclusion.json', 'recovery-source-inclusion.json')
PRODUCT_SOURCE_FILES = {
    'os/installer/dotger-mount-state': ('usr/local/libexec/dotger-mount-state', 0o755),
    'os/installer/dotger-console': ('usr/local/libexec/dotger-console', 0o755),
    'os/installer/dotger_network_diagnostics.py': ('usr/local/libexec/dotger_network_diagnostics.py', 0o644),
    'os/installer/dotger-console.service': ('etc/systemd/system/dotger-console.service', 0o644),
    'scripts/os-image/network.py': ('usr/local/lib/dotger/scripts/os-image/network.py', 0o644),
}
spec = importlib.util.spec_from_file_location('usb_builder_vm', Path(__file__).with_name('usb_builder_vm.py'))
vm = importlib.util.module_from_spec(spec); spec.loader.exec_module(vm)


def verify_consumable(payload, wheels, lock, *, expected_payload_sha256=None, expected_build_sha256=None):
    expected_payload_sha256 = PAYLOAD_PIN if expected_payload_sha256 is None else expected_payload_sha256
    expected_build_sha256 = BUILD_PIN if expected_build_sha256 is None else expected_build_sha256
    if any(type(pin) is not str or not re.fullmatch('[a-f0-9]{64}', pin)
           for pin in (expected_payload_sha256, expected_build_sha256)):
        raise RuntimeError('EXPLICIT_SHA256_PINS_REQUIRED')
    raw = (payload / 'payload-manifest.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_payload_sha256: raise RuntimeError('EXACT_CLEAN_PAYLOAD_MANIFEST_REQUIRED')
    value = json.loads(raw)
    if value.get('sourceBuildManifestSha256') != expected_build_sha256 or value.get('format') != 'dotger-linux-runtime-payload-v1':
        raise RuntimeError('EXACT_RUNTIME_SOURCE_BUILD_REQUIRED')
    if value.get('architecture') != 'linux-amd64':
        raise RuntimeError('AMD64_USB_BUILDER_ARCHITECTURE_REQUIRED')
    expected = {'payload-manifest.json'}
    for item in value['files']:
        name = item['path']; path = payload / name
        if Path(name).is_absolute() or '..' in Path(name).parts or path.is_symlink() or not path.resolve().is_relative_to(payload.resolve()):
            raise RuntimeError('PAYLOAD_CLOSED_RELATIVE_PATH_REQUIRED')
        with path.open('rb') as stream:
            content = stream.read(64)
            stream.seek(0)
            if path.stat().st_size != item['bytes'] or hashlib.file_digest(stream, 'sha256').hexdigest() != item['sha256']:
                raise RuntimeError('PAYLOAD_BYTES_CHANGED')
        if not name.startswith('web/') and (len(content) < 64 or content[:7] != b'\x7fELF\x02\x01\x01'
                or struct.unpack_from('<H', content, 18)[0] != 62):
            raise RuntimeError('PAYLOAD_LINUX_AMD64_ELF_REQUIRED')
        expected.add(name)
    actual = {p.relative_to(payload).as_posix() for p in payload.rglob('*') if p.is_file()}
    if actual != expected or len(value['files']) != 10: raise RuntimeError('PAYLOAD_EXACT_CURRENT_FILES_REQUIRED')
    pins = set(re.findall(r'--hash=sha256:([a-f0-9]{64})', lock.read_text()))
    files = list(wheels.glob('*'))
    if len(files) != 6: raise RuntimeError('SIX_LOCKED_WHEELS_REQUIRED')
    for path in files:
        if not path.is_file() or path.is_symlink() or path.suffix != '.whl':
            raise RuntimeError('HASH_LOCKED_BINARY_WHEEL_REQUIRED')
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest not in pins:
            raise RuntimeError('HASH_LOCKED_BINARY_WHEEL_REQUIRED')
    return value


def verify_source_inclusion(source, tree, files):
    """Bind installed bytes to reviewed source before verity/signing is built."""
    source, tree = Path(source).resolve(strict=True), Path(tree).resolve(strict=True)
    entries = []
    for relative, (destination, mode) in files.items():
        src, installed = source / relative, tree / destination
        for path, boundary in ((src, source), (installed, tree)):
            if not path.resolve(strict=True).is_relative_to(boundary):
                raise RuntimeError('SOURCE_INCLUSION_BOUNDARY_REQUIRED')
            for component in (path, *path.parents):
                if component.is_symlink() or getattr(component.lstat(), 'st_file_attributes', 0) & 0x400:
                    raise RuntimeError('SOURCE_INCLUSION_LINK_FORBIDDEN')
                if component == boundary:
                    break
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1 << 20:
                raise RuntimeError('SOURCE_INCLUSION_REGULAR_FILE_REQUIRED')
        expected, actual = src.read_bytes(), installed.read_bytes()
        if expected != actual:
            raise RuntimeError('INSTALLED_SOURCE_BYTES_MISMATCH')
        if os.name == 'posix' and stat.S_IMODE(installed.stat().st_mode) != mode:
            raise RuntimeError('INSTALLED_SOURCE_MODE_MISMATCH')
        entries.append({'source': relative, 'installed': destination, 'bytes': len(actual),
                        'sha256': hashlib.sha256(actual).hexdigest(), 'mode': format(mode, '04o')})
    return {'schemaVersion': 1, 'scope': 'prepared-root-files-only', 'files': entries, 'posixModesVerified': os.name == 'posix',
            'bootTested': False, 'isoProduced': False, 'productionAdmission': False}


def payload_arguments(staged):
    payload_pin = staged.get('payloadManifestSha256', PAYLOAD_PIN)
    build_pin = staged.get('sourceBuildManifestSha256', BUILD_PIN)
    if any(type(pin) is not str or not re.fullmatch('[a-f0-9]{64}', pin) for pin in (payload_pin, build_pin)):
        raise RuntimeError('EXPLICIT_SHA256_PINS_REQUIRED')
    return ['--expected-payload-sha256', payload_pin, '--expected-build-sha256', build_pin]


class DigestReader:
    def __init__(self, stream):
        self.stream = stream
        self.sha = hashlib.sha256()

    def read(self, size):
        data = self.stream.read(size)
        self.sha.update(data)
        return data


def input_archive(payload, wheels, *, expected_payload_sha256=None, expected_build_sha256=None, destination=None):
    consumed = verify_consumable(payload, wheels, ROOT / 'scripts/os-image/requirements-update.lock',
        expected_payload_sha256=expected_payload_sha256, expected_build_sha256=expected_build_sha256)
    source = [p.relative_to(ROOT).as_posix() for directory in ('scripts', 'os')
              for p in sorted((ROOT / directory).rglob('*')) if p.is_file()]
    selected = []
    for relative in source:
        path = ROOT / relative
        if path.name.startswith(('test_', 'test-')) or path.name == 'VALIDATION.md':
            continue
        if '__pycache__' in path.parts or 'evidence' in path.parts or path.suffix in ('.log', '.pyc', '.key', '.pem', '.p12', '.exe', '.zip', '.gz', '.qcow2', '.iso') or path.is_symlink():
            continue
        if not path.is_file() or path.stat().st_size > 2 << 20:
            continue
        selected.append((path, 'source/' + Path(relative).as_posix()))
    required = set(PRODUCT_SOURCE_FILES) | {'os/installer/dotger-recovery', 'os/installer/tui.py',
        'scripts/installer-media/live.py', 'scripts/installer-media/console.py', 'scripts/installer-media/exitrd.py',
        'scripts/installer-media/media.py', 'scripts/os-image/prepare_recovery.py', 'scripts/release/build_usb.py'}
    if not {'source/' + p for p in required}.issubset({name for _, name in selected}):
        raise RuntimeError('CURRENT_INSTALLER_AND_CONSOLE_SOURCE_CLOSURE_REQUIRED')
    selected += [(p, 'payload/' + p.relative_to(payload).as_posix()) for p in sorted(payload.rglob('*')) if p.is_file()]
    selected += [(p, 'wheels/' + p.name) for p in sorted(wheels.glob('*.whl'))]
    manifest, buffer = {}, (io.BytesIO() if destination is None else destination)
    total = 0
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        for path, relative in selected:
            if not path.resolve(strict=True).is_relative_to(ROOT.resolve()):
                raise RuntimeError('WORKSPACE_INPUT_BOUNDARY_REQUIRED')
            for component in (path, *path.parents):
                if component.is_symlink() or getattr(component.lstat(), 'st_file_attributes', 0) & 0x400:
                    raise RuntimeError('INPUT_LINK_FORBIDDEN')
                if component == ROOT:
                    break
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or getattr(before, 'st_file_attributes', 0) & 0x400:
                raise RuntimeError('SINGLE_LINK_INPUT_FILE_REQUIRED')
            if total + before.st_size > 128 << 20:
                raise RuntimeError('REBUILD_INPUT_SIZE_LIMIT')
            info = tarfile.TarInfo(relative)
            info.size = before.st_size
            info.mode = 0o644
            with path.open('rb') as stream:
                reader = DigestReader(stream)
                archive.addfile(info, reader)
            after = path.lstat()
            if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                raise RuntimeError('INPUT_FILE_CHANGED_DURING_PACKING')
            total += info.size
            manifest[relative] = {'bytes': info.size, 'sha256': reader.sha.hexdigest()}
        raw = (json.dumps(manifest, sort_keys=True, separators=(',', ':')) + '\n').encode()
        info = tarfile.TarInfo('input-files.json'); info.size = len(raw); info.mode = 0o600
        archive.addfile(info, io.BytesIO(raw))
    # Revalidate the exact runtime and wheels after packing, before publishing.
    verify_consumable(payload, wheels, ROOT / 'scripts/os-image/requirements-update.lock',
        expected_payload_sha256=expected_payload_sha256, expected_build_sha256=expected_build_sha256)
    return (buffer.getvalue() if destination is None else None), manifest, consumed


def prepare_inputs(payload, output, *, expected_payload_sha256, expected_build_sha256):
    output = Path(output).absolute()
    if output.exists() or output.is_symlink() or not output.parent.resolve(strict=True).is_relative_to(ROOT.resolve()):
        raise RuntimeError('NEW_WORKSPACE_INPUT_OUTPUT_REQUIRED')
    with tempfile.TemporaryFile(dir=output.parent) as stream:
        _, manifest, consumed = input_archive(Path(payload).resolve(strict=True), ROOT / '.runtime/updater-linux-wheels',
            expected_payload_sha256=expected_payload_sha256, expected_build_sha256=expected_build_sha256, destination=stream)
        archive_size = stream.tell()
        stream.seek(0)
        archive_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        output.mkdir(mode=0o700)
        with (output / 'inputs.tar.gz').open('xb') as target:
            shutil.copyfileobj(stream, target, 256 << 10)
            target.flush(); os.fsync(target.fileno())
    receipt = {'schemaVersion': 1, 'state': 'REBUILD_INPUTS_PREPARED', 'archiveSha256': archive_hash,
        'archiveBytes': archive_size, 'fileCount': len(manifest), 'payloadManifestSha256': expected_payload_sha256,
        'sourceBuildManifestSha256': consumed['sourceBuildManifestSha256'], 'isoProduced': False,
        'linuxBuilderExecuted': False, 'productionAdmission': False,
        'requirements': ['Linux root builder with existing isolated recipe inputs', 'approved public EFI core and clean base root',
                         'new ISO generation and installed-SSD boot acceptance'], 'files': manifest}
    with (output / 'rebuild-inputs.json').open('x', encoding='utf8') as stream:
        json.dump(receipt, stream, sort_keys=True, indent=2); stream.write('\n')
    return receipt


def decode_public_receipts(value):
    if not isinstance(value, dict) or set(value) != set(PUBLIC_RECEIPTS): raise RuntimeError('EXACT_PUBLIC_RECEIPTS_REQUIRED')
    result = {}
    for name, item in value.items():
        if not isinstance(item, dict) or set(item) != {'base64', 'sha256'} or not isinstance(item['base64'], str) or len(item['base64']) > 1400000:
            raise RuntimeError('BOUNDED_PUBLIC_RECEIPT_REQUIRED')
        try: raw = base64.b64decode(item['base64'], validate=True)
        except ValueError: raise RuntimeError('PUBLIC_RECEIPT_ENCODING_INVALID') from None
        if len(raw) > 1 << 20 or hashlib.sha256(raw).hexdigest() != item['sha256']: raise RuntimeError('PUBLIC_RECEIPT_TRANSFER_HASH_MISMATCH')
        result[name] = raw
    return result


def prepare_output():
    state, running = vm.owned()
    if running is None or state.get('generation') != 2: raise RuntimeError('OWNED_SECOND_BUILDER_BOOT_REQUIRED')
    create = json.loads((vm.LAB / 'output-create-intent.json').read_bytes())
    vm.regular(ROOT / create['path'])
    volume_uuid = str(uuid.uuid4())
    vm.save('output-format-intent.json', {'schemaVersion': 1, 'serial': 'DOTGER_USB_BUILD_OUT', 'bytes': 128 << 30,
                                        'filesystemUuid': volume_uuid, 'newVirtualFileOnly': True, 'automaticReplay': False})
    program = r'''
import fcntl,json,os,pathlib,stat,struct,subprocess,sys
P=pathlib.Path
items=json.loads(subprocess.run(['lsblk','--json','--bytes','--output','NAME,SIZE,TYPE,SERIAL,FSTYPE,MOUNTPOINTS'],capture_output=True,text=True,check=True).stdout)['blockdevices']
matches=[x for x in items if x.get('serial')=='DOTGER_USB_BUILD_OUT']
if len(matches)!=1:raise RuntimeError('UNIQUE_NEW_VIRTUAL_OUTPUT_REQUIRED')
x=matches[0]
if x['type']!='disk' or x['size']!=137438953472 or x.get('fstype') or x.get('children') or any(x.get('mountpoints') or []):raise RuntimeError('BLANK_128_GIB_WHOLE_VIRTUAL_DISK_REQUIRED')
name=x['name']
if not name.startswith('vd') or not name[2:].isalpha():raise RuntimeError('FIXED_VIRTIO_NEW_VOLUME_REQUIRED')
dev=P('/dev')/name;sysdir=P('/sys/class/block')/name
if list((sysdir/'holders').iterdir()) or list((sysdir/'slaves').iterdir()):raise RuntimeError('OUTPUT_VOLUME_IN_USE')
if subprocess.run(['blkid','-p',str(dev)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode!=2:raise RuntimeError('EXISTING_SIGNATURE_FORBIDDEN')
fd=os.open(dev,os.O_RDWR|os.O_EXCL|os.O_NOFOLLOW)
try:
 st=os.fstat(fd)
 if not stat.S_ISBLK(st.st_mode) or fcntl.ioctl(fd,0x80081272,b'\0'*8)!=struct.pack('Q',137438953472):raise RuntimeError('OUTPUT_FD_SIZE_REQUIRED')
 seq=fcntl.ioctl(fd,0x80081280,b'\0'*8)
 if (sysdir/'serial').read_text().strip()!='DOTGER_USB_BUILD_OUT':raise RuntimeError('OUTPUT_SERIAL_CHANGED')
finally:os.close(fd)
# This VM has no monitor/hotplug endpoint and this fresh serial is tied to the
# new standalone host qcow2 in the durable launch record. No host disk exists.
subprocess.run(['mkfs.ext4','-q','-m','0','-L','DOTGER_USB_BUILD','-U',sys.argv[1],str(dev)],check=True,timeout=600)
if subprocess.run(['blkid','-s','UUID','-o','value',str(dev)],capture_output=True,text=True,check=True).stdout.strip()!=sys.argv[1]:raise RuntimeError('NEW_OUTPUT_UUID_MISMATCH')
mount=P('/data/privileged/image-build/usb-output')
if not mount.exists():mount.mkdir(mode=0o700)
if mount.is_symlink() or any(mount.iterdir()) or subprocess.run(['mountpoint','-q',str(mount)]).returncode==0:raise RuntimeError('EMPTY_NEW_OUTPUT_MOUNT_REQUIRED')
subprocess.run(['mount','-t','ext4','-o','nosuid,nodev',str(dev),str(mount)],check=True)
v=os.statvfs(mount)
print(json.dumps({'schemaVersion':1,'serial':'DOTGER_USB_BUILD_OUT','device':str(dev),'bytes':137438953472,'filesystemUuid':sys.argv[1],'mount':str(mount),'freeBytes':v.f_bavail*v.f_frsize,'physicalDeviceAccess':False}))
'''
    result = subprocess.run(vm.ssh('sudo python3 - ' + shlex.quote(volume_uuid)), input=program.encode(), capture_output=True, timeout=650)
    if result.returncode:
        vm.save('output-format-failed.json', {'exitCode': result.returncode, 'diagnostic': result.stderr.decode(errors='replace')[-2000:], 'automaticReplay': False})
        raise RuntimeError('OUTPUT_FORMAT_OUTCOME_REQUIRES_OBSERVATION_NO_REPLAY')
    value = json.loads(result.stdout); vm.save('output-formatted.json', value); print(json.dumps(value))

INVENTORY = r'''
import json,os,pathlib,shutil,subprocess
P=pathlib.Path
def run(argv):
 p=subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=30,text=True)
 return {'exitCode':p.returncode,'stdout':p.stdout[:262144]}
paths=['/data/privileged/image-build','/data/privileged/image-build/media-artifacts',
 '/data/privileged/image-build/media-artifacts/product-v11-build/full-root-tree-v11',
 '/data/privileged/image-build/full-root-tree-v8','/data/privileged/image-build/live-root-dev-v2',
 '/data/privileged/image-build/live-inputs-dev-v2','/home/dotger/phase3-secureboot/efi-development-v3']
out={'schemaVersion':1,'scope':'read-only builder input inventory; no root/release/key/device modifications',
 'uid':os.geteuid(),'bootId':P('/proc/sys/kernel/random/boot_id').read_text().strip(),
 'memory':{x.split(':',1)[0]:x.split(':',1)[1].strip() for x in P('/proc/meminfo').read_text().splitlines() if x.startswith(('MemTotal:','MemAvailable:'))},
 'blocks':run(['lsblk','--json','--bytes','--output','NAME,SIZE,TYPE,FSTYPE,UUID,SERIAL,MOUNTPOINTS,RO']),
 'mounts':run(['findmnt','--json','--output','TARGET,SOURCE,FSTYPE,OPTIONS']), 'paths':{},'tools':{}}
for value in paths:
 p=P(value);item={'exists':p.exists(),'symlink':p.is_symlink()}
 if p.exists():
  s=p.stat();v=os.statvfs(p);item.update(uid=s.st_uid,gid=s.st_gid,mode=oct(s.st_mode&0o7777),freeBytes=v.f_bavail*v.f_frsize,device=s.st_dev)
  if p.is_dir():item['children']=[x.name for x in sorted(p.iterdir())][:100]
 out['paths'][value]=item
for name in ['python3','mmdebstrap','dracut','mksquashfs','unsquashfs','grub-mkstandalone','mkfs.vfat','mmd','mcopy','xorriso','lsinitramfs','openssl','veritysetup','sbverify','ukify','rauc','prlimit','cp','debugfs']:
 out['tools'][name]=shutil.which(name)
out['packages']=run(['dpkg-query','-W','-f=${Package}\t${Version}\n','python3','python3-venv','python3-gi','rauc','squashfs-tools','apparmor','systemd','linux-image-amd64'])
cache=[]
for parent in [P('/var/cache/apt/archives'),P('/data/privileged/image-build')]:
 if parent.exists():
  for p in parent.glob('*.deb'):cache.append({'path':str(p),'bytes':p.stat().st_size})
out['topLevelDebCache']=cache
print(json.dumps(out,sort_keys=True))
'''


def inventory():
    _state, running = vm.owned()
    if running is None: raise RuntimeError('OWNED_BUILDER_MUST_BE_RUNNING')
    result = subprocess.run(vm.ssh('sudo python3 -'), input=INVENTORY.encode(), capture_output=True, timeout=90)
    if result.returncode:
        raise RuntimeError('READ_ONLY_INVENTORY_SSH_FAILED')
    value = json.loads(result.stdout)
    vm.save('inventory.json', value)
    print(json.dumps({'bootId': value['bootId'], 'inventoryReceipt': str(vm.LAB / 'inventory.json')}))


def stage(*, continuation=False, payload_directory=None, expected_payload_sha256=None, expected_build_sha256=None):
    _state, running = vm.owned()
    if running is None: raise RuntimeError('OWNED_BUILDER_MUST_BE_RUNNING')
    suffix = '-continuation' if continuation else ''
    if (vm.LAB / ('staged' + suffix + '.json')).exists(): raise RuntimeError('STAGING_ALREADY_COMMITTED_NO_REPLAY')
    payload = vm.RELEASE / 'payload' if payload_directory is None else Path(payload_directory).resolve(strict=True)
    wheels = ROOT / '.runtime/updater-linux-wheels'
    with tempfile.TemporaryFile(dir=vm.LAB) as stream:
        _, manifest, consumed = input_archive(payload, wheels, destination=stream,
            expected_payload_sha256=expected_payload_sha256, expected_build_sha256=expected_build_sha256)
        archive_bytes = stream.tell()
        stream.seek(0)
        archive_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        payload_pin = hashlib.sha256((payload / 'payload-manifest.json').read_bytes()).hexdigest()
        build_pin = consumed['sourceBuildManifestSha256']
        remote = '/opt/dotger-usb-input-' + uuid.uuid4().hex
        vm.save('stage-intent' + suffix + '.json', {'schemaVersion': 1, 'remote': remote, 'archiveSha256': archive_hash, 'files': manifest})
        extract = "import os,sys,tarfile; p=sys.argv[1];os.mkdir(p,0o700);tarfile.open(fileobj=sys.stdin.buffer,mode='r|gz').extractall(p,filter='data')"
        result = subprocess.run(vm.ssh('sudo python3 -c ' + shlex.quote(extract) + ' ' + shlex.quote(remote)), stdin=stream, capture_output=True, timeout=300)
    if result.returncode: raise RuntimeError('STAGE_OUTCOME_UNPROVEN_DO_NOT_REPLAY')
    vm.save('staged' + suffix + '.json', {'schemaVersion': 1, 'remote': remote, 'archiveSha256': archive_hash, 'fileCount': len(manifest),
                                        'payloadManifestSha256': payload_pin, 'sourceBuildManifestSha256': build_pin})
    print(json.dumps({'staged': remote, 'fileCount': len(manifest), 'archiveBytes': archive_bytes}))


def launch():
    state, running = vm.owned()
    if running is None or state.get('generation') != 2: raise RuntimeError('OWNED_SECOND_BUILDER_BOOT_REQUIRED')
    staged = json.loads((vm.LAB / 'staged.json').read_bytes())
    output = json.loads((vm.LAB / 'output-formatted.json').read_bytes())
    token = uuid.uuid4().hex; workspace = output['mount'] + '/usb-release-20261024-' + token
    unit = 'dotger-usb-build-' + token
    argv = ['sudo', 'systemd-run', '--no-block', '--unit=' + unit, '--property=Type=oneshot', '--property=RemainAfterExit=yes',
            '--property=UMask=0077', '--property=MemoryMax=1800M', '--property=TasksMax=512',
            '--property=StandardOutput=journal', '--property=StandardError=journal',
            '/usr/bin/python3', '-B', staged['remote'] + '/source/scripts/release/build_usb.py', 'guest-build', '--workspace', workspace]
    argv += payload_arguments(staged)
    vm.save('build-launch-intent.json', {'schemaVersion': 1, 'unit': unit, 'workspace': workspace,
                                        'remote': staged['remote'], 'argv': argv, 'automaticReplay': False})
    try:
        result = subprocess.run(vm.ssh(shlex.join(argv)), capture_output=True, timeout=20)
    except subprocess.TimeoutExpired:
        vm.save('build-submission-unknown.json', {'schemaVersion': 1, 'unit': unit, 'workspace': workspace, 'automaticReplay': False})
        raise RuntimeError('BUILD_SUBMISSION_UNKNOWN_QUERY_ONLY_NO_REPLAY') from None
    if result.returncode: raise RuntimeError('BUILD_SUBMISSION_UNKNOWN_QUERY_ONLY_NO_REPLAY')
    vm.save('build-submitted.json', {'schemaVersion': 1, 'unit': unit, 'workspace': workspace, 'acknowledged': True})
    print(json.dumps({'unit': unit, 'workspace': workspace, 'buildResult': workspace + '/build-result.json'}))


def status():
    vm.owned(); intent = json.loads((vm.LAB / 'build-launch-intent.json').read_bytes())
    if (vm.LAB / 'continuation-launch-intent.json').is_file(): intent = json.loads((vm.LAB / 'continuation-launch-intent.json').read_bytes())
    program = r'''
import json,pathlib,subprocess,sys,time
p=pathlib.Path(sys.argv[1]); unit=sys.argv[2]
q=subprocess.run(['systemctl','show',unit,'-p','ActiveState','-p','SubState','-p','Result','-p','ExecMainStatus','-p','MemoryCurrent','-p','MainPID'],capture_output=True,text=True,timeout=10)
out={'workspace':str(p),'service':q.stdout,'phases':[]}
out['journal']=subprocess.run(['journalctl','-u',unit,'-n','6','--no-pager','-o','cat'],capture_output=True,text=True,timeout=10).stdout[-2000:]
out['memoryAvailable']=next(x for x in pathlib.Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:'))
if p.exists():
 out['phases']=[x.name for x in sorted(p.glob('*.json'),key=lambda x:x.stat().st_mtime)[-6:]]
 logs=list((p/'logs').glob('*.log'))
 if logs:
  recent=max(logs,key=lambda x:x.stat().st_mtime)
  with recent.open('rb') as f:
   f.seek(max(0,recent.stat().st_size-1200));out['latestLog']={'name':recent.name,'tail':f.read(1200).decode(errors='replace')}
 out['artifactFiles']={}
 for name in ['release/rootfs.img','release/recovery.img','product.raw','product.raw.installation.json','iso/installer.iso']:
  f=p/name
  if f.is_file():
   st=f.stat();out['artifactFiles'][name]={'logicalBytes':st.st_size,'allocatedBytes':st.st_blocks*512}
 main=int(next((line.split('=',1)[1] for line in q.stdout.splitlines() if line.startswith('MainPID=')),'0'))
 out['rawProcessObservations']=[]
 if main:
  rows=[line.split() for line in subprocess.run(['ps','-eo','pid=,ppid='],capture_output=True,text=True,check=True,timeout=5).stdout.splitlines()]
  wanted={main}
  for _ in range(8):
   for row in rows:
    if int(row[1]) in wanted:wanted.add(int(row[0]))
  for pid in sorted(wanted):
   process=pathlib.Path('/proc')/str(pid)
   try:
    command=(process/'cmdline').read_bytes().split(b'\0')
    if b'install-image' not in command or str(p/'product.raw').encode() not in command:continue
    start=(process/'stat').read_text().split(') ',1)[1].split()[19];fds=[]
    for fd in (process/'fd').iterdir():
     try:
      if str(fd.readlink())!=str(p/'product.raw'):continue
      fields=dict(line.split(':',1) for line in (process/'fdinfo'/fd.name).read_text().splitlines())
      flags=int(fields['flags'].strip(),8);position=int(fields['pos'].strip());readonly=flags&3==0
      item={'fd':int(fd.name),'positionBytes':position,'accessMode':flags&3,'finalRawSHAReader':readonly}
      if readonly:item['shaReadPercent']=round(position/(64*1073741824)*100,2)
      fds.append(item)
     except FileNotFoundError:continue
    counts=dict(line.split(':',1) for line in (process/'io').read_text().splitlines())
    if (process/'stat').read_text().split(') ',1)[1].split()[19]!=start:continue
    out['rawProcessObservations'].append({'pid':pid,'processStartTicks':start,'observedAt':int(time.time()),'ioReadBytes':int(counts['read_bytes']),'ioRchar':int(counts['rchar']),'rawDescriptors':fds,'completionEvidence':False})
   except FileNotFoundError:continue
 result=p/'build-result.json'
 if result.exists():out['result']=json.loads(result.read_bytes())
print(json.dumps(out))
'''
    # TCG may be CPU-bound while generating initrds. A read-only observation
    # must allow time for SSH setup and all three bounded guest-side commands.
    result = subprocess.run(vm.ssh('sudo python3 - ' + shlex.quote(intent['workspace']) + ' ' + shlex.quote(intent['unit'])), input=program.encode(), capture_output=True, timeout=90)
    if result.returncode: raise RuntimeError('READ_ONLY_BUILD_STATUS_UNAVAILABLE')
    print(result.stdout.decode(), end='')


def continue_policy():
    _state, running = vm.owned()
    if running is None: raise RuntimeError('OWNED_BUILDER_MUST_BE_RUNNING')
    original = json.loads((vm.LAB / 'build-launch-intent.json').read_bytes())
    staged = json.loads((vm.LAB / 'staged-continuation.json').read_bytes())
    unit = original['unit'] + '-continue-policy'
    argv = ['sudo', 'systemd-run', '--no-block', '--unit=' + unit, '--property=Type=oneshot', '--property=RemainAfterExit=yes',
            '--property=UMask=0077', '--property=MemoryMax=1800M', '--property=TasksMax=512',
            '/usr/bin/python3', '-B', staged['remote'] + '/source/scripts/release/build_usb.py', 'guest-continue-policy', '--workspace', original['workspace']]
    argv += payload_arguments(staged)
    vm.save('continuation-launch-intent.json', {'schemaVersion': 1, 'unit': unit, 'workspace': original['workspace'],
                                               'remote': staged['remote'], 'argv': argv, 'automaticReplay': False,
                                               'reason': 'known configure-policy FileExistsError; preserve successful earlier phases'})
    result = subprocess.run(vm.ssh(shlex.join(argv)), capture_output=True, timeout=20)
    if result.returncode: raise RuntimeError('CONTINUATION_SUBMISSION_UNKNOWN_QUERY_ONLY_NO_REPLAY')
    vm.save('continuation-submitted.json', {'unit': unit, 'workspace': original['workspace'], 'acknowledged': True})
    print(json.dumps({'unit': unit, 'workspace': original['workspace']}))


def collect():
    """Copy only the ISO and named public receipts; never signing key material."""
    _state, running = vm.owned()
    if running is None: raise RuntimeError('OWNED_BUILDER_MUST_BE_RUNNING')
    intent = json.loads((vm.LAB / 'build-launch-intent.json').read_bytes())
    workspace = intent['workspace']
    if not re.fullmatch(r'/data/privileged/image-build/usb-output/usb-release-20261024-[a-f0-9]{32}', workspace):
        raise RuntimeError('RECORDED_FIXED_BUILD_WORKSPACE_REQUIRED')
    receipts = PUBLIC_RECEIPTS
    program = r'''
import base64,hashlib,json,pathlib,stat,sys
p=pathlib.Path(sys.argv[1]);out={}
for name in ['build-result.json','size-receipt.json','public-signer.json','media-inputs.json','payload-consumed.json','source-root-before.json','iso/installer.iso.json','product-source-inclusion.json','recovery-source-inclusion.json']:
 f=p/name;s=f.lstat()
 if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_nlink!=1 or s.st_size>1048576:raise RuntimeError('BOUNDED_PUBLIC_RECEIPT_REQUIRED')
 raw=f.read_bytes();out[name]={'base64':base64.b64encode(raw).decode('ascii'),'sha256':hashlib.sha256(raw).hexdigest()}
print(json.dumps(out))
'''
    result = subprocess.run(vm.ssh('sudo python3 - ' + shlex.quote(workspace)), input=program.encode(), capture_output=True, timeout=90)
    if result.returncode: raise RuntimeError('COMPLETED_BUILD_RECEIPTS_NOT_AVAILABLE')
    values = decode_public_receipts(json.loads(result.stdout)); built = json.loads(values['build-result.json'])
    if built.get('result') != 'FRESH_DEV_USB_INSTALLER_BUILT' or built.get('iso') != workspace + '/iso/installer.iso' or not 0 < built.get('isoBytes', 0) <= 2 << 30 or not re.fullmatch('[a-f0-9]{64}', built.get('isoSha256', '')):
        raise RuntimeError('COMPLETED_BOUNDED_ISO_REQUIRED')
    destination = vm.RELEASE / 'fresh-build'
    if destination.exists(): raise RuntimeError('NEW_PUBLIC_COLLECTION_NAMESPACE_REQUIRED')
    if destination.parent.resolve() != destination.parent: raise RuntimeError('UNLINKED_COLLECTION_ROOT_REQUIRED')
    destination.mkdir(mode=0o700, parents=True)
    vm.save('collection-intent.json', {'schemaVersion': 1, 'source': built['iso'], 'destination': str(destination.relative_to(ROOT)),
                                      'expectedBytes': built['isoBytes'], 'expectedSha256': built['isoSha256'], 'privateSigningMaterialIncluded': False})
    for name in receipts:
        target = destination / ('installer.iso.json' if name.startswith('iso/') else name)
        with target.open('xb') as stream:
            stream.write(values[name]); stream.flush(); os.fsync(stream.fileno())
    reader = r'''
import os,pathlib,stat,sys
p=pathlib.Path(sys.argv[1])/'iso/installer.iso';fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)
with os.fdopen(fd,'rb') as f:
 before=os.fstat(f.fileno())
 if not stat.S_ISREG(before.st_mode) or before.st_uid!=0 or before.st_nlink!=1 or before.st_size!=int(sys.argv[2]):raise RuntimeError('EXACT_COMPLETED_ISO_REQUIRED')
 while chunk:=f.read(1048576):sys.stdout.buffer.write(chunk)
 after=os.fstat(f.fileno())
 if (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns):raise RuntimeError('ISO_CHANGED_DURING_TRANSFER')
'''
    target = destination / 'installer.iso'
    with target.open('xb') as stream:
        transfer = subprocess.run(vm.ssh('sudo python3 - ' + shlex.quote(workspace) + ' ' + str(built['isoBytes'])),
                                  input=reader.encode(), stdout=stream, stderr=subprocess.PIPE, timeout=1200)
        stream.flush(); os.fsync(stream.fileno())
    if transfer.returncode or target.stat().st_size != built['isoBytes'] or vm.sha(target) != built['isoSha256']:
        raise RuntimeError('PUBLIC_ISO_TRANSFER_INCOMPLETE_PRESERVE_PARTIAL_NO_REPLAY')
    vm.save('collection-completed.json', {'schemaVersion': 1, 'iso': str(target.relative_to(ROOT)), 'bytes': built['isoBytes'],
                                         'sha256': built['isoSha256'], 'privateSigningMaterialIncluded': False})
    print(json.dumps({'iso': str(target), 'bytes': built['isoBytes'], 'sha256': built['isoSha256']}))


class Recipe:
    def __init__(self, workspace, *, continuation=False, expected_payload_sha256=None, expected_build_sha256=None):
        pins = payload_arguments({'payloadManifestSha256': PAYLOAD_PIN if expected_payload_sha256 is None else expected_payload_sha256,
                                  'sourceBuildManifestSha256': BUILD_PIN if expected_build_sha256 is None else expected_build_sha256})
        self.payload_pin, self.build_pin = pins[1], pins[3]
        self.source = ROOT
        self.input = ROOT.parent
        self.workspace = Path(workspace)
        if os.geteuid() != 0 or not re.fullmatch(r'/data/privileged/image-build(?:/media-artifacts|/usb-output)?/usb-release-20261024-[a-f0-9]{32}', str(self.workspace)):
            raise RuntimeError('ROOT_FIXED_NEW_RELEASE_WORKSPACE_REQUIRED')
        if continuation:
            if not self.workspace.is_dir() or self.workspace.is_symlink() or self.workspace.stat().st_uid != 0: raise RuntimeError('EXACT_EXISTING_BUILD_WORKSPACE_REQUIRED')
        else:
            if self.workspace.exists(): raise RuntimeError('NEW_WORKSPACE_REQUIRED_NO_REPLAY')
            self.workspace.mkdir(mode=0o700)
        self.logs = self.workspace / 'logs'
        self.release = self.workspace / 'release'
        if not continuation:
            self.logs.mkdir(mode=0o700); self.release.mkdir(mode=0o700)
        self.root = self.workspace / 'product-root'
        self.release_id = 'dotger-usb-preview-20261229-r3'
        self.sequence = 202612290003
        self.phase_prefix = 'continuation-' if continuation else ''

    def save(self, name, value):
        with (self.workspace / name).open('x', encoding='utf8') as stream:
            json.dump(value, stream, sort_keys=True, indent=2); stream.write('\n'); stream.flush(); os.fsync(stream.fileno())

    def command(self, label, arguments, *, timeout=7200):
        label = self.phase_prefix + label
        self.save(label + '.intent.json', {'phase': label, 'argv': list(map(str, arguments)), 'startedAt': int(time.time())})
        print(json.dumps({'phase': label, 'state': 'started'}), flush=True)
        with (self.logs / (label + '.log')).open('xb') as log:
            result = subprocess.run(list(map(str, arguments)), cwd=self.source, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    timeout=timeout, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C', 'PYTHONDONTWRITEBYTECODE': '1', 'HOME': '/nonexistent'})
        self.save(label + '.completed.json', {'phase': label, 'exitCode': result.returncode, 'completedAt': int(time.time())})
        if result.returncode: raise RuntimeError('RELEASE_PHASE_FAILED_' + label)
        print(json.dumps({'phase': label, 'state': 'complete'}), flush=True)

    def copy(self, source, relative, mode=0o644):
        destination = self.root / relative; destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink(): destination.unlink()
        shutil.copyfile(source, destination); os.chown(destination, 0, 0); destination.chmod(mode)

    def text(self, relative, value, mode=0o644):
        destination = self.root / relative; destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink(): destination.unlink()
        destination.write_text(value, encoding='utf8'); os.chown(destination, 0, 0); destination.chmod(mode)

    def link(self, relative, target):
        path = self.root / relative; path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() or path.is_symlink():
            if path.is_dir() and not path.is_symlink(): raise RuntimeError('MANAGED_LINK_IS_DIRECTORY')
            path.unlink()
        path.symlink_to(target)

    def refresh_runtime(self):
        payload = self.input / 'payload'
        manifest = verify_consumable(payload, self.input / 'wheels', self.source / 'scripts/os-image/requirements-update.lock',
            expected_payload_sha256=self.payload_pin, expected_build_sha256=self.build_pin)
        if manifest['format'] != 'dotger-linux-runtime-payload-v1': raise RuntimeError('CLEAN_PAYLOAD_FORMAT_REQUIRED')
        for item in manifest['files']:
            path = payload / item['path']
            with path.open('rb') as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
            if path.stat().st_size != item['bytes'] or actual != item['sha256']:
                raise RuntimeError('CLEAN_PAYLOAD_CONTENT_CHANGED')
            target = 'usr/share/dotger/' + item['path'] if item['path'].startswith('web/') else 'usr/local/bin/' + item['path']
            self.copy(path, target, int(item['mode'], 8))
        # Remove stale web assets only inside this newly cloned root.
        allowed_web = {item['path'][4:] for item in manifest['files'] if item['path'].startswith('web/')}
        for path in (self.root / 'usr/share/dotger/web').rglob('*'):
            if path.is_file() and path.relative_to(self.root / 'usr/share/dotger/web').as_posix() not in allowed_web: path.unlink()
        overlay = self.source / 'os/overlay'
        for path in overlay.rglob('*'):
            if path.is_file():
                relative = path.relative_to(overlay).as_posix()
                self.copy(path, relative, 0o755 if relative.startswith('usr/local/libexec/') else 0o644)
        for helper in ('dotger-mount-state', 'dotger-firstboot-identity', 'dotger-console', 'dotger-backup-init', 'dotger-fleet-init'):
            self.copy(self.source / 'os/installer' / helper, 'usr/local/libexec/' + helper, 0o755)
        self.copy(self.source / 'os/installer/dotger_network_diagnostics.py',
                  'usr/local/libexec/dotger_network_diagnostics.py', 0o644)
        for name in ('dotger-mount-state', 'dotger-firstboot-identity', 'dotger-console', 'dotger-backup-init', 'dotger-fleet-init', 'dotger-firstboot'):
            self.copy(self.source / 'os/installer' / (name + '.service'), 'etc/systemd/system/' + name + '.service')
        for name in ('data.mount', 'efi.mount', 'var.mount', 'tmp.mount'):
            self.copy(self.source / 'os/installer' / name, 'etc/systemd/system/' + name)
        self.copy(self.source / 'os/installer/os-state.mount', r'etc/systemd/system/os\x2dstate.mount')
        for path in (self.source / 'os/installer/dracut/95dotger-verity').rglob('*'):
            if path.is_file(): self.copy(path, 'usr/lib/dracut/modules.d/95dotger-verity/' + path.relative_to(self.source / 'os/installer/dracut/95dotger-verity').as_posix(), 0o755)
        modules = ('dotger_image device_installer rauc_adapter configure_root workloads health firstboot maintenance network live_update update_binding update_preview update_store tuf_cache rauc_bus live_executor update_rpc update_boot_guard update_delegation').split()
        for name in modules: self.copy(self.source / ('scripts/os-image/' + name + '.py'), 'usr/local/lib/dotger/scripts/os-image/' + name + '.py')
        for directory, file in (('oskit', 'oskit.py'), ('secureboot', 'secureboot.py')):
            self.copy(self.source / 'scripts' / directory / file, 'usr/local/lib/dotger/scripts/' + directory + '/' + file)
        for path in (self.source / 'os/secureboot').rglob('*'):
            if path.is_file(): self.copy(path, 'usr/local/lib/dotger/os/secureboot/' + path.relative_to(self.source / 'os/secureboot').as_posix())
        self.copy(self.source / 'os/overlay/usr/local/libexec/dotger-maintenance', 'usr/local/lib/dotger/os/overlay/usr/local/libexec/dotger-maintenance')
        self.copy(self.source / 'scripts/os-image/requirements-update.lock', 'usr/local/lib/dotger/scripts/os-image/requirements-update.lock')
        for name in ('dotger-updater', 'dotger-update-boot', 'dotger-update-rauc-config'):
            self.copy(self.source / 'os/update' / (name + '.service'), 'etc/systemd/system/' + name + '.service')
        self.copy(self.source / 'os/update/40-dotger-rauc.conf', 'etc/systemd/system/rauc.service.d/40-dotger.conf')
        self.copy(self.source / 'os/update/dotger-rauc-backend', 'usr/local/libexec/dotger-rauc-backend', 0o755)
        self.text('etc/systemd/system/dotger-control.service.d/30-identity.conf', '[Unit]\nRequires=dotger-firstboot-identity.service\nAfter=dotger-firstboot-identity.service\n')
        for service in ('dotger-control', 'dotger-worker'):
            self.text('etc/systemd/system/' + service + '.service.d/35-backup-repository.conf', '[Unit]\nRequires=dotger-backup-init.service\nAfter=dotger-backup-init.service\n\n[Service]\nEnvironment=DOTGER_BACKUP_CONFIG=/data/backup-keys/registry.json\nReadWritePaths=/data/backups /data/restores\n')
        self.text('etc/systemd/system/dotger-maintenance.service.d/20-immutable-state.conf', '[Unit]\nRequires=dotger-mount-state.service os\\x2dstate.mount data.mount\nAfter=dotger-mount-state.service os\\x2dstate.mount data.mount\n')
        self.text('usr/lib/dotger/update-protocol', 'dotger-live-executor-v1\n')
        self.text('usr/local/bin/dotger-update', '#!/bin/sh\nexec /opt/dotger-updater/bin/python /usr/local/lib/dotger/scripts/os-image/update_rpc.py "$@"\n', 0o755)
        for name, module in (('dotger-firstboot', 'firstboot'), ('dotger-rauc', 'rauc_adapter')):
            self.text('usr/local/libexec/' + name, '#!/bin/sh\nexec python3 /usr/local/lib/dotger/scripts/os-image/' + module + '.py "$@"\n', 0o755)
        for service in ('docker', 'containerd', 'dotger-hostd', 'dotger-control', 'dotger-worker', 'dotger-fleet', 'dotger-agent'):
            base = self.root / ('etc/systemd/system/' + service + '.service')
            if not base.is_file(): base = self.root / ('usr/lib/systemd/system/' + service + '.service')
            before = '[Unit]\nRequires=dotger-mount-state.service\nAfter=dotger-mount-state.service\n\n[Service]\nEnvironment=DOTGER_BOOT_POLICY_FILE=/etc/dotger/boot-policy.json\nExecStartPre=\nExecStartPre=+/usr/bin/python3 /usr/local/lib/dotger/scripts/os-image/update_boot_guard.py\nExecStartPre=+/usr/local/bin/dotger-bootcheck --policy /etc/dotger/boot-policy.json\n'
            before += ''.join(line + '\n' for line in base.read_text().splitlines() if line.startswith('ExecStartPre='))
            if service in ('docker', 'containerd'):
                before += ''.join(line + '\n' for line in (self.root / ('etc/systemd/system/' + service + '.service.d/10-dotger-data.conf')).read_text().splitlines() if line.startswith('ExecStartPre='))
            self.text('etc/systemd/system/' + service + '.service.d/20-dotger-immutable.conf', before)
        self.text('etc/systemd/system/dotger-hostd.service.d/25-preserve-boot-state.conf', '[Service]\nRuntimeDirectoryPreserve=yes\n')
        hostd = (self.root / 'etc/systemd/system/dotger-hostd.service').read_text()
        self.text('etc/systemd/system/dotger-hostd.service.d/40-product-compose.conf', '[Service]\nExecStart=\n' + next(x for x in hostd.splitlines() if x.startswith('ExecStart=')) + ' --compose\n')
        self.copy(self.source / 'os/installer/fleet-manager/40-firstboot.conf', 'etc/systemd/system/dotger-fleet.service.d/40-firstboot.conf')
        self.copy(self.source / 'os/installer/fleet-manager/40-control.conf', 'etc/systemd/system/dotger-control.service.d/40-fleet.conf')
        for name in ('docker', 'containerd', 'dotger-hostd', 'dotger-control', 'dotger-worker', 'dotger-firstboot-identity', 'dotger-firstboot', 'dotger-console', 'dotger-backup-init', 'dotger-fleet-init', 'dotger-fleet', 'dotger-updater', 'dotger-update-boot', 'systemd-networkd', 'systemd-resolved'):
            target = '/etc/systemd/system/' + name + '.service'
            if not (self.root / target[1:]).is_file(): target = '/usr/lib/systemd/system/' + name + '.service'
            self.link('etc/systemd/system/multi-user.target.wants/' + name + '.service', target)
        for path in (self.root / 'etc/systemd/system').glob('*.service.d/90-lab*.conf'): path.unlink()
        for relative, target in (('etc/systemd/system/efi.automount', '/dev/null'), ('etc/systemd/system/systemd-bless-boot.service', '/dev/null'), ('etc/systemd/system/getty@tty1.service', '/dev/null')): self.link(relative, target)
        self.save('payload-consumed.json', {'payloadManifestSha256': hashlib.sha256((payload / 'payload-manifest.json').read_bytes()).hexdigest(), 'files': manifest['files']})

    def dependencies(self):
        self.text('etc/resolv.conf', Path('/etc/resolv.conf').read_text())
        dev = self.root / 'dev'
        self.command('mount-offline-dev', ['mount', '-t', 'tmpfs', '-o', 'mode=0755,nosuid', 'tmpfs', dev])
        try:
            import stat
            for name, minor in (('null', 3), ('zero', 5), ('random', 8), ('urandom', 9)):
                os.mknod(dev / name, stat.S_IFCHR | 0o666, os.makedev(1, minor)); (dev / name).chmod(0o666)
            self.text('usr/sbin/policy-rc.d', '#!/bin/sh\nexit 101\n', 0o755)
            self.text('etc/apt/sources.list.d/usb-builder-snapshot.list', 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://snapshot.debian.org/archive/debian/20261018T000000Z/ trixie main\n')
            apt = ['-o', 'Dir::Etc::sourcelist=/etc/apt/sources.list.d/usb-builder-snapshot.list', '-o', 'Dir::Etc::sourceparts=-']
            self.command('debian-index', ['chroot', self.root, 'apt-get', *apt, '-o', 'Acquire::Retries=3', '-o', 'APT::Update::Error-Mode=any', 'update'], timeout=1800)
            self.command('runtime-packages', ['chroot', self.root, 'env', 'DEBIAN_FRONTEND=noninteractive', 'apt-get', *apt, '-o', 'Dpkg::Use-Pty=false', 'install', '--yes', '--no-install-recommends', 'python3-venv', 'python3-gi', 'squashfs-tools', 'rauc'], timeout=2400)
            self.command('updater-venv', ['chroot', self.root, 'python3', '-m', 'venv', '--system-site-packages', '/opt/dotger-updater'])
            wheel_target = self.root / 'tmp/dotger-updater-wheels'; shutil.copytree(self.input / 'wheels', wheel_target)
            self.command('locked-wheels', ['chroot', self.root, '/opt/dotger-updater/bin/python', '-m', 'pip', 'install', '--no-index', '--find-links=/tmp/dotger-updater-wheels', '--require-hashes', '--only-binary=:all:', '-r', '/usr/local/lib/dotger/scripts/os-image/requirements-update.lock'])
            shutil.rmtree(wheel_target) # Only this fresh staged cache inside the new clone.
            self.command('verify-python-runtime', ['chroot', self.root, '/opt/dotger-updater/bin/python', '-c', 'import gi,tuf,cryptography,securesystemslib; from gi.repository import Gio; print("UPDATER_IMPORTS_OK")'])
            self.command('package-inventory', ['chroot', self.root, 'dpkg-query', '-W', '-f=${Package}\t${Version}\n'])
            self.copy(self.logs / 'package-inventory.log', 'usr/lib/dotger-packages.tsv')
        finally:
            self.command('unmount-offline-dev', ['umount', dev])
            policy = self.root / 'usr/sbin/policy-rc.d'
            if policy.exists(): policy.unlink()
            self.link('etc/resolv.conf', '/run/systemd/resolve/stub-resolv.conf')
        for relative in ('etc/machine-id', 'var/lib/dbus/machine-id'):
            self.text(relative, '', 0o444)
        for relative in ('proc', 'sys', 'dev', 'run', 'tmp'):
            directory = self.root / relative
            if os.path.ismount(directory): raise RuntimeError('NEW_ROOT_TRANSIENT_MOUNT_REMAINS')
            for item in directory.iterdir():
                if item.is_dir() and not item.is_symlink(): shutil.rmtree(item)
                else: item.unlink()

    def build(self):
        sys.path.insert(0, str(self.source / 'scripts/os-image')); sys.path.insert(0, str(self.source / 'scripts/installer-media'))
        import dotger_image as image
        import media
        old = Path('/data/privileged/image-build/media-artifacts/product-v11-build/full-root-tree-v11')
        before = media.tree_digest(old); image.audit_root(old)
        self.save('source-root-before.json', {'path': str(old), 'treeSha256': before})
        if shutil.disk_usage(self.workspace).free < 30 << 30: raise RuntimeError('NEW_RELEASE_MINIMUM_30_GIB_FREE_REQUIRED')
        expected = json.loads((self.input / 'input-files.json').read_bytes())
        for relative, entry in expected.items():
            path = self.input / relative
            if Path(relative).is_absolute() or '..' in Path(relative).parts or path.is_symlink() or not path.resolve().is_relative_to(self.input.resolve()): raise RuntimeError('STAGED_CLOSED_RELATIVE_PATH_REQUIRED')
            if path.stat().st_size != entry['bytes'] or image.sha(path) != entry['sha256']: raise RuntimeError('STAGED_INPUT_CHANGED')
        self.command('clone-product-root', ['cp', '-a', '--reflink=auto', '--no-preserve=ownership', '--', old, self.root])
        self.refresh_runtime(); self.dependencies()
        self.finish(old, before)

    def continue_after_policy(self):
        sys.path.insert(0, str(self.source / 'scripts/os-image')); sys.path.insert(0, str(self.source / 'scripts/installer-media'))
        import dotger_image as image
        import media
        old = Path('/data/privileged/image-build/media-artifacts/product-v11-build/full-root-tree-v11')
        source = json.loads((self.workspace / 'source-root-before.json').read_bytes())
        if source.get('path') != str(old) or not re.fullmatch('[a-f0-9]{64}', source.get('treeSha256', '')): raise RuntimeError('FIXED_ORIGINAL_ROOT_PROVENANCE_REQUIRED')
        for label in ('clone-product-root', 'mount-offline-dev', 'debian-index', 'runtime-packages', 'updater-venv', 'locked-wheels', 'verify-python-runtime', 'package-inventory', 'unmount-offline-dev'):
            if json.loads((self.workspace / (label + '.completed.json')).read_bytes()).get('exitCode') != 0: raise RuntimeError('SUCCESSFUL_PRIOR_PHASE_REQUIRED')
        failed = json.loads((self.workspace / 'configure-policy.completed.json').read_bytes())
        diagnostic = (self.logs / 'configure-policy.log').read_text()
        if failed.get('exitCode') != 1 or 'FileExistsError: [Errno 17]' not in diagnostic or str(self.root / 'etc/dotger/boot-policy.json') not in diagnostic:
            raise RuntimeError('EXACT_KNOWN_POLICY_EXISTENCE_FAILURE_REQUIRED')
        if any(self.release.iterdir()) or (self.workspace / 'private-signing').exists(): raise RuntimeError('NO_RELEASE_SIDE_EFFECT_BEFORE_CONTINUATION_REQUIRED')
        if media.tree_digest(old) != source['treeSha256']: raise RuntimeError('ORIGINAL_SOURCE_ROOT_CHANGED_BEFORE_CONTINUATION')
        image.audit_root(self.root)
        expected = json.loads((self.input / 'input-files.json').read_bytes())
        for relative, entry in expected.items():
            path = self.input / relative
            if Path(relative).is_absolute() or '..' in Path(relative).parts or path.is_symlink() or not path.resolve().is_relative_to(self.input.resolve()) or hashlib.sha256(path.read_bytes()).hexdigest() != entry['sha256']:
                raise RuntimeError('CONTINUATION_STAGED_INPUT_CHANGED')
        payload = verify_consumable(self.input / 'payload', self.input / 'wheels', self.source / 'scripts/os-image/requirements-update.lock',
            expected_payload_sha256=self.payload_pin, expected_build_sha256=self.build_pin)
        for item in payload['files']:
            path = self.root / ('usr/share/dotger/' + item['path'] if item['path'].startswith('web/') else 'usr/local/bin/' + item['path'])
            if path.is_symlink() or image.sha(path) != item['sha256']: raise RuntimeError('PREPARED_ROOT_PAYLOAD_CHANGED')
        self.save('continuation-intent.json', {'schemaVersion': 1, 'reason': 'known inherited boot-policy existence conflict',
                                              'priorSuccessfulPhasesPreserved': True, 'automaticReplay': False,
                                              'sourceRootSha256': source['treeSha256'], 'inputFilesSha256': image.sha(self.input / 'input-files.json')})
        self.finish(old, source['treeSha256'])

    def finish(self, old, before):
        import dotger_image as image
        import media
        # Preserve only the inherited policy from this new clone. The original
        # clean root and its policy are never renamed or changed.
        policy = self.root / 'etc/dotger/boot-policy.json'
        original = old / 'etc/dotger/boot-policy.json'
        if policy.is_symlink() or original.is_symlink() or image.sha(policy) != image.sha(original): raise RuntimeError('EXACT_INHERITED_PUBLIC_POLICY_REQUIRED')
        saved = self.workspace / 'inherited-boot-policy.json'
        if saved.exists(): raise RuntimeError('POLICY_CONTINUATION_ALREADY_ATTEMPTED_NO_REPLAY')
        self.save('inherited-policy-preserve-intent.json', {'original': str(original), 'originalPolicySha256': image.sha(original),
                                                          'clone': str(policy), 'preservedAs': str(saved), 'sourceRootSha256': before})
        policy.rename(saved)
        self.command('configure-policy', [sys.executable, self.source / 'scripts/os-image/configure_root.py', 'policy', '--root', self.root, '--release', self.release_id, '--epoch', '1', '--development-sb-off'])
        # Normalize only the new copied root, preserving private and sticky modes.
        self.command('normalize-new-root', ['find', self.root, '-xdev', '-type', 'd', '!', '-perm', '-1000', '-exec', 'chmod', 'go-w', '--', '{}', '+'])
        self.save('product-source-inclusion.json', verify_source_inclusion(self.source, self.root, PRODUCT_SOURCE_FILES))
        media.prepare_public_copy(self.root, self.workspace)
        media.check_public_copy(self.root)
        recovery = self.workspace / 'recovery-root'
        self.command('prepare-recovery', [sys.executable, self.source / 'scripts/os-image/prepare_recovery.py', '--root-tree', self.root, '--output', recovery, '--workspace', self.workspace])
        self.save('recovery-source-inclusion.json', verify_source_inclusion(self.source, recovery, {
            'os/installer/dotger-recovery': ('usr/local/libexec/dotger-recovery', 0o755)}))
        kernels = sorted((self.root / 'boot').glob('vmlinuz-*'))
        if len(kernels) != 1: raise RuntimeError('ONE_PRODUCT_KERNEL_REQUIRED')
        kernel = kernels[0]; version = kernel.name.removeprefix('vmlinuz-')
        for name, tree in (('os', self.root), ('recovery', recovery)):
            self.command('initrd-' + name, ['bash', self.source / 'os/installer/build-initrd.sh', tree, version, self.workspace / (name + '-initrd.img')])
            media.check_public_copy(tree)
            self.command('slot-' + name, [sys.executable, self.source / 'scripts/os-image/dotger_image.py', 'build-slot', '--root-tree', tree, '--output', self.release / ('rootfs.img' if name == 'os' else 'recovery.img'), '--workspace', self.workspace, '--kind', name])
        private = self.workspace / 'private-signing'; private.mkdir(mode=0o700)
        key, cert = private / 'release.key', self.release / 'release.crt'
        self.command('new-development-signing-key', ['openssl', 'req', '-new', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes', '-keyout', key, '-out', cert, '-days', '365', '-subj', '/CN=Dotger USB Preview 20261229 DEVELOPMENT ONLY'])
        key.chmod(0o600)
        der = subprocess.run(['openssl', 'x509', '-in', str(cert), '-outform', 'DER'], capture_output=True, check=True).stdout
        pin = hashlib.sha256(der).hexdigest(); self.save('public-signer.json', {'certificateSha256': pin, 'developmentOnly': True, 'productionAdmission': False})
        print(json.dumps({'developmentCertificateSha256': pin}), flush=True)
        old_core = Path('/home/dotger/phase3-secureboot/efi-development-v3')
        core = self.workspace / 'approved-efi-core'; core.mkdir(mode=0o700)
        for name in ('dotger-stub.efi', 'dotger-manager.efi', 'build-report.json'):
            raw = (old_core / name).read_bytes()
            if not 0 < len(raw) <= 2 << 20: raise RuntimeError('BOUNDED_PUBLIC_EFI_CORE_REQUIRED')
            (core / name).write_bytes(raw); (core / name).chmod(0o644)
        spec = importlib.util.spec_from_file_location('usb_efi_trust', self.source / 'scripts/secureboot/secureboot.py')
        efi_policy = importlib.util.module_from_spec(spec); spec.loader.exec_module(efi_policy)
        approved = efi_policy.trusted_build(core / 'build-report.json', 'development')
        if any(hashlib.sha256((core / ('dotger-' + role + '.efi')).read_bytes()).hexdigest() != approved[role + 'Sha256'] for role in ('manager', 'stub')):
            raise RuntimeError('APPROVED_EFI_CORE_BYTES_REQUIRED')
        secure = self.source / 'scripts/secureboot/secureboot.py'
        for slot in ('A', 'B', 'R'):
            metadata = self.workspace / (slot + '.json')
            self.command('metadata-' + slot, [sys.executable, self.source / 'scripts/os-image/configure_root.py', 'uki-metadata', '--root-metadata', self.release / ('recovery.img.json' if slot == 'R' else 'rootfs.img.json'), '--release', self.release_id, '--sequence', str(self.sequence), '--slot', slot, '--output', metadata])
            unsigned = self.workspace / (slot + '.unsigned.efi')
            self.command('uki-' + slot, [sys.executable, secure, 'build-uki', '--stub', core / 'dotger-stub.efi', '--build-report', core / 'build-report.json', '--kernel', kernel, '--initrd', self.workspace / ('recovery-initrd.img' if slot == 'R' else 'os-initrd.img'), '--cmdline-file', metadata.with_suffix('.cmdline'), '--os-release-file', metadata.with_suffix('.osrel'), '--metadata', metadata, '--uname', version, '--ukify', '/usr/lib/systemd/ukify', '--output', unsigned])
            self.command('sign-' + slot, [sys.executable, secure, 'sign-dev', '--input', unsigned, '--key', key, '--certificate', cert, '--output', self.release / (slot + '.efi'), '--profile', 'development'])
        self.command('sign-manager', [sys.executable, secure, 'sign-dev', '--input', core / 'dotger-manager.efi', '--key', key, '--certificate', cert, '--output', self.release / 'bootx64.efi', '--profile', 'development'])
        self.command('release-manifest', [sys.executable, self.source / 'scripts/os-image/dotger_image.py', 'manifest', '--directory', self.release, '--release', self.release_id, '--sequence', str(self.sequence), '--epoch', '1', '--development-sb-off', '--live-updater-v1'])
        self.command('sign-manifest', [sys.executable, secure, 'sign-manifest-dev', '--manifest', self.release / 'release-manifest.json', '--signature', self.release / 'release-manifest.p7s', '--certificate', cert, '--key', key])
        raw = self.workspace / 'product.raw'
        self.command('complete-raw', [sys.executable, self.source / 'scripts/os-image/dotger_image.py', 'install-image', '--directory', self.release, '--certificate', cert, '--certificate-sha256', pin, '--workspace', self.workspace, '--output', raw, '--size-gib', '64'])
        live_root = Path('/data/privileged/image-build/live-root-dev-v2'); live = Path('/data/privileged/image-build/live-inputs-dev-v2')
        inspection = {'liveRootSha256': media.tree_digest(live_root), 'implementationSha256': media.implementation_digest(),
                      'kernelSha256': image.sha(live / 'vmlinuz'), 'initrdSha256': image.sha(live / 'live-initrd.img'), 'tools': media.tool_inputs()}
        lock = {'schemaVersion': 1, 'profile': 'development-physical-ssd-stream-v1', 'sourceDateEpoch': 1792800000,
                'kernelVersion': inspection['kernelVersion'] if 'kernelVersion' in inspection else '6.12.107+deb13-amd64',
                'liveRoot': str(live_root), 'liveRootSha256': inspection['liveRootSha256'], 'implementationSha256': inspection['implementationSha256'],
                'kernel': {'path': str(live / 'vmlinuz'), 'sha256': inspection['kernelSha256']},
                'initrd': {'path': str(live / 'live-initrd.img'), 'sha256': inspection['initrdSha256']},
                'completeImage': str(raw), 'receipt': str(raw.with_suffix('.raw.installation.json')), 'tools': inspection['tools']}
        self.save('media-inputs.json', lock)
        iso = self.workspace / 'iso/installer.iso'
        self.command('build-usb-iso', [sys.executable, self.source / 'scripts/installer-media/media.py', 'build', '--lock', self.workspace / 'media-inputs.json', '--workspace', self.workspace / 'iso', '--output', iso])
        after = media.tree_digest(old)
        if before != after: raise RuntimeError('ORIGINAL_PRODUCT_ROOT_CHANGED')
        sizes = {}
        for name, tree in (('productRoot', self.root), ('recoveryRoot', recovery)):
            amount = subprocess.run(['du', '--apparent-size', '--bytes', '--summarize', str(tree)], capture_output=True, text=True, check=True).stdout.split()[0]
            sizes[name] = {'apparentBytes': int(amount)}
        for name in ('rootfs', 'recovery'):
            report = subprocess.run(['dumpe2fs', '-h', str(self.release / (name + '.img'))], capture_output=True, text=True, check=True).stdout
            fields = {key: int(re.search(r'^' + re.escape(key) + r':\s*(\d+)$', report, re.M).group(1)) for key in ('Block count', 'Free blocks', 'Block size')}
            sizes[name] = {'filesystemBytes': fields['Block count'] * fields['Block size'], 'allocatedBytes': (fields['Block count'] - fields['Free blocks']) * fields['Block size'], 'slotReservedBytes': (self.release / (name + '.img')).stat().st_size}
        sizes['payload'] = {'runtimeFilesBytes': sum(item['bytes'] for item in json.loads((self.input / 'payload/payload-manifest.json').read_bytes())['files']),
                            'squashfsBytes': (self.workspace / 'iso/iso-tree/dotger/installer-payload.squashfs').stat().st_size,
                            'liveSquashfsBytes': (self.workspace / 'iso/iso-tree/live/filesystem.squashfs').stat().st_size,
                            'kernelBytes': (self.workspace / 'iso/iso-tree/live/vmlinuz').stat().st_size,
                            'initrdBytes': (self.workspace / 'iso/iso-tree/live/initrd.img').stat().st_size,
                            'releaseFiles': {p.name: p.stat().st_size for p in sorted(self.release.iterdir()) if p.is_file()}}
        self.save('size-receipt.json', {'schemaVersion': 1, 'sizes': sizes, 'minimumSSDBytes': 64 << 30})
        if iso.stat().st_size > 2 << 30: raise RuntimeError('USB_ISO_DOWNLOAD_EXCEEDS_2_GIB_BUDGET')
        self.save('build-result.json', {'schemaVersion': 1, 'result': 'FRESH_DEV_USB_INSTALLER_BUILT', 'iso': str(iso), 'isoBytes': iso.stat().st_size,
                                      'isoSha256': image.sha(iso), 'certificateSha256': pin, 'sourceRootUnchanged': True,
                                      'physicalHardwareAccepted': False, 'productionAdmission': False, 'sizes': sizes,
                                      'profile': 'development-physical-ssd-stream-v1', 'payloadManifestSha256': self.payload_pin,
                                      'sourceBuildManifestSha256': self.build_pin})
        print(json.dumps({'result': 'FRESH_DEV_USB_INSTALLER_BUILT', 'iso': str(iso)}), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('prepare-inputs', 'inventory', 'prepare-output', 'stage', 'stage-continuation', 'launch', 'continue-policy', 'status', 'collect', 'guest-build', 'guest-continue-policy'))
    parser.add_argument('--workspace')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--payload-directory', type=Path)
    parser.add_argument('--expected-payload-sha256')
    parser.add_argument('--expected-build-sha256')
    args = parser.parse_args()
    pins = {'expected_payload_sha256': args.expected_payload_sha256, 'expected_build_sha256': args.expected_build_sha256}
    if (args.expected_payload_sha256 is None) != (args.expected_build_sha256 is None):
        parser.error('both expected SHA256 pins are required together')
    if args.operation == 'prepare-inputs':
        if args.payload_directory is None or args.output is None or args.expected_payload_sha256 is None:
            parser.error('prepare-inputs requires payload-directory, output and both expected pins')
        value = prepare_inputs(args.payload_directory, args.output, **pins)
        print(json.dumps({key: item for key, item in value.items() if key != 'files'}, sort_keys=True))
    elif args.operation == 'inventory': inventory()
    elif args.operation == 'prepare-output': prepare_output()
    elif args.operation == 'stage': stage(payload_directory=args.payload_directory, **pins)
    elif args.operation == 'stage-continuation': stage(continuation=True, payload_directory=args.payload_directory, **pins)
    elif args.operation == 'launch': launch()
    elif args.operation == 'continue-policy': continue_policy()
    elif args.operation == 'status': status()
    elif args.operation == 'collect': collect()
    elif args.operation == 'guest-continue-policy': Recipe(args.workspace, continuation=True, **pins).continue_after_policy()
    else: Recipe(args.workspace, **pins).build()
