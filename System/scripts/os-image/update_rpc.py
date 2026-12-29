"""Fixed local updater RPC. SO_PEERCRED authenticates the control service UID.

HTTP user roles, owner approval, CSRF and audit belong to the control adapter.
The root socket accepts no host pathname, URL, block device or arbitrary command.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
import uuid

import live_executor as executor
import live_update as live
import rauc_adapter
import update_store as store

SOCKET = Path('/run/dotger-updater/control.sock')
MAX_REQUEST = 16384
PARAMETERS = {'plan': {'release'}, 'apply': {'planId', 'planSha256'}, 'status': set(),
              'reconcile': set(), 'cancel': {'planId', 'planSha256'},
              'delegate': {'commandId', 'generation', 'requestSha256', 'artifactSha256', 'authorization'},
              'delegation_status': {'commandId', 'generation', 'requestSha256', 'artifactSha256'}}


def request(value):
    store.require(type(value) is dict and set(value) == {'schemaVersion', 'requestId', 'operation', 'parameters'}
                  and type(value['schemaVersion']) is int and value['schemaVersion'] == 1
                  and type(value['requestId']) is str and re.fullmatch('[a-f0-9]{32}', value['requestId'])
                  and type(value['operation']) is str and value['operation'] in PARAMETERS
                  and type(value['parameters']) is dict and set(value['parameters']) == PARAMETERS[value['operation']],
                  'UPDATER_RPC_REQUEST_INVALID')
    parameters = value['parameters']
    if value['operation'] == 'plan':
        store.image.name(parameters['release'])
    elif value['operation'] in ('apply', 'cancel'):
        store.identifier(parameters['planId'], 'plan'); store.digest(parameters['planSha256'])
    elif value['operation'] in ('delegate', 'delegation_status'):
        import update_delegation
        update_delegation.validate_tuple({key: parameters[key] for key in update_delegation.TUPLE_FIELDS})
        if value['operation'] == 'delegate':
            store.require(type(parameters['authorization']) is dict, 'UPDATER_MANAGER_AUTHORIZATION_REQUIRED')
    return value


def dispatch(value, peer_uid):
    request_id = value.get('requestId') if type(value) is dict else None
    if type(request_id) is not str or not re.fullmatch('[a-f0-9]{32}', request_id):
        request_id = None
    try:
        store.require(type(peer_uid) is int and peer_uid in (0, 991), 'UPDATER_RPC_PEER_FORBIDDEN')
        value = request(value)
        operations = {'plan': executor.queue_plan,
                      'apply': lambda planId, planSha256: executor.apply(planId, planSha256),
                      'status': executor.status,
                      'cancel': lambda planId, planSha256: executor.cancel(planId, planSha256),
                      'reconcile': executor.queue_reconcile}
        if value['operation'] in ('delegate', 'delegation_status'):
            import update_delegation
            operations['delegate'] = update_delegation.delegate
            operations['delegation_status'] = update_delegation.lookup
        data = operations[value['operation']](**value['parameters'])
        return {'data': data, 'error': None, 'meta': {'requestId': request_id}}
    except Exception as error:
        # Only bounded symbolic codes leave this privilege boundary. RAUC,
        # openssl, URLs and filesystem exception detail are never serialized.
        message = str(error)
        code = message if isinstance(error, ValueError) and re.fullmatch('[A-Z][A-Z0-9_]{0,79}', message) else 'UPDATER_OPERATION_REJECTED'
        return {'data': None, 'error': {'code': code, 'message': '업데이트 요청을 처리할 수 없습니다. 상태와 운영 로그를 확인하세요.'},
                'meta': {'requestId': request_id}}


def handle(connection):
    connection.settimeout(5)
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
    _pid, uid, _gid = struct.unpack('3i', credentials)
    raw = bytearray()
    while b'\n' not in raw and len(raw) <= MAX_REQUEST:
        part = connection.recv(min(4096, MAX_REQUEST + 1 - len(raw)))
        if not part:
            break
        raw.extend(part)
    try:
        store.require(0 < len(raw) <= MAX_REQUEST and raw.endswith(b'\n') and raw.count(b'\n') == 1,
                      'UPDATER_RPC_FRAME_INVALID')
        value = store.image.oskit.strict_json(bytes(raw[:-1]))
    except Exception:
        value = None
    response = dispatch(value, uid)
    connection.sendall(store.canonical(response) + b'\n')


def serve():
    store.root(); executor.initialize()
    store.image.private_directory(SOCKET.parent, root_required=True)
    # Never unlink a pre-existing socket: another server or an unclean stop
    # requires systemd RuntimeDirectory cleanup, not an ownership guess.
    store.require(not SOCKET.exists() and not SOCKET.is_symlink(), 'UPDATER_RPC_SOCKET_EXISTS')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(SOCKET)); os.chown(SOCKET, 0, 991); os.chmod(SOCKET, 0o660)
        server.listen(8)
        try:
            while True:
                connection, _address = server.accept()
                with connection:
                    try:
                        handle(connection)
                    except (TimeoutError, OSError):
                        # A dropped local client cannot cancel an accepted job.
                        # No request body or credentials are logged.
                        print(json.dumps({'level': 'warning', 'operation': 'update.rpc', 'errorCode': 'CLIENT_TRANSPORT_CLOSED'}),
                              file=sys.stderr, flush=True)
        finally:
            if SOCKET.exists() and stat.S_ISSOCK(SOCKET.lstat().st_mode):
                SOCKET.unlink()


def configure_rauc():
    store.root()
    trust = store.read(live.TRUST)
    store.digest(trust['certificateSha256'])
    certificate = store.read_bytes(live.CERTIFICATE)
    result = subprocess.run(['/usr/bin/openssl', 'x509', '-outform', 'DER'], input=certificate,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, check=True)
    store.require(hashlib.sha256(result.stdout).hexdigest() == trust['certificateSha256'], 'UPDATER_RAUC_KEYRING_PIN_MISMATCH')
    directory = store.prepare_directory(Path('/run'), 'dotger-update-rauc')
    rauc_adapter.write_system_config('/os-state/installation.json', directory / 'system.conf', live.CERTIFICATE)


def rauc_service():
    store.root()
    # RAUC sees root=dotger before consulting a custom backend; that string is
    # not a bootname. Derive only A/B from the real signed-kernel cmdline and
    # pass its documented service override, never an operator-supplied value.
    slot = executor.health.commandline()['dotger.slot']
    store.require(slot in ('A', 'B'), 'UPDATER_RAUC_OS_BOOT_REQUIRED')
    os.execv('/usr/bin/rauc', ['/usr/bin/rauc', '--conf=/run/dotger-update-rauc/system.conf',
                              'service', '--override-boot-slot=' + slot])


def client(operation, parameters):
    value = request({'schemaVersion': 1, 'requestId': uuid.uuid4().hex,
                     'operation': operation, 'parameters': parameters})
    store.image.private_directory(SOCKET.parent, root_required=False)
    metadata = SOCKET.lstat()
    store.require(stat.S_ISSOCK(metadata.st_mode) and metadata.st_uid == 0 and metadata.st_gid == 991
                  and stat.S_IMODE(metadata.st_mode) == 0o660, 'UPDATER_RPC_SOCKET_UNTRUSTED')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(15); connection.connect(str(SOCKET))
        _pid, uid, _gid = struct.unpack('3i', connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        store.require(uid == 0, 'UPDATER_RPC_SERVER_ROOT_REQUIRED')
        connection.sendall(store.canonical(value) + b'\n')
        raw = bytearray()
        while b'\n' not in raw and len(raw) <= 1 << 20:
            part = connection.recv(65536)
            store.require(part, 'UPDATER_RPC_RESPONSE_TRUNCATED'); raw.extend(part)
        store.require(len(raw) <= 1 << 20 and raw.endswith(b'\n') and raw.count(b'\n') == 1, 'UPDATER_RPC_RESPONSE_INVALID')
        response = store.image.oskit.strict_json(bytes(raw[:-1]))
        store.require(type(response) is dict and response.get('meta', {}).get('requestId') == value['requestId'],
                      'UPDATER_RPC_RESPONSE_CORRELATION')
        return response


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    children = parser.add_subparsers(dest='operation', required=True)
    for operation in ('serve', 'configure-rauc', 'rauc-service', 'status', 'reconcile'):
        children.add_parser(operation)
    child = children.add_parser('plan'); child.add_argument('--release', required=True)
    for operation in ('apply', 'cancel'):
        child = children.add_parser(operation)
        child.add_argument('--plan-id', required=True); child.add_argument('--plan-sha256', required=True)
    args = parser.parse_args()
    if args.operation == 'serve':
        serve()
    elif args.operation == 'configure-rauc':
        configure_rauc()
    elif args.operation == 'rauc-service':
        rauc_service()
    else:
        parameters = {'release': args.release} if args.operation == 'plan' else (
            {'planId': args.plan_id, 'planSha256': args.plan_sha256} if args.operation in ('apply', 'cancel') else {})
        print(json.dumps(client(args.operation, parameters), ensure_ascii=False))


if __name__ == '__main__':
    main()
