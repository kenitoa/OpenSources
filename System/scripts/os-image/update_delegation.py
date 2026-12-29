"""Command-correlated fleet delegation to the same root A/B executor.

UID991 is the trusted local agent/control policy boundary. The root independently
limits artifacts with its catalog, requires per-device/generation opt-in, and
correlates the actual agent ledger. It does not claim to re-authenticate mTLS.
"""
from dataclasses import dataclass
from contextlib import contextmanager
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import time
import uuid

import live_executor as executor
import update_store as store

# A direct worker and the executor's lazy import must share one authority type.
if __name__ == '__main__':
    sys.modules.setdefault('update_delegation', sys.modules[__name__])

require, image = store.require, store.image
CATALOG = Path('/etc/dotger/update-catalog.json')
OPT_IN = Path('/etc/dotger/fleet-os-update.json')
MANAGER_CERTIFICATE = Path('/etc/dotger/fleet-manager.crt')
AGENT_LEDGER = Path('/data/system/fleet-agent/commands.db')
TUPLE_FIELDS = {'commandId', 'generation', 'requestSha256', 'artifactSha256'}
_AUTHORITY = object()


def validate_tuple(value):
    require(type(value) is dict and set(value) == TUPLE_FIELDS, 'UPDATER_DELEGATION_TUPLE_INVALID')
    require(type(value['commandId']) is str and re.fullmatch('[a-f0-9]{32}', value['commandId'])
            and type(value['generation']) is int and 1 <= value['generation'] <= (1 << 63) - 1,
            'UPDATER_DELEGATION_COMMAND_INVALID')
    store.digest(value['requestSha256']); store.digest(value['artifactSha256'])
    return value


def path_for(command_id):
    require(type(command_id) is str and re.fullmatch('[a-f0-9]{32}', command_id), 'UPDATER_DELEGATION_COMMAND_INVALID')
    return store.ROOT / 'delegations' / ('delegate_' + command_id + '.json')


def tuple_of(record):
    return {key: record[key] for key in TUPLE_FIELDS}


def match(record, value):
    validate_tuple(value)
    require(tuple_of(record) == value and record.get('delegationId') == 'delegate_' + value['commandId'],
            'UPDATER_DELEGATION_CORRELATION_MISMATCH')


def policy(value):
    validate_tuple(value)
    opt = store.read(OPT_IN)
    require(type(opt) is dict and set(opt) == {'schemaVersion', 'enabled', 'deviceId', 'generation', 'managerCertificateSha256', 'actors'}
            and type(opt['schemaVersion']) is int and opt['schemaVersion'] == 1 and opt['enabled'] is True
            and type(opt['deviceId']) is str and re.fullmatch('[a-f0-9]{32}', opt['deviceId'])
            and type(opt['generation']) is int and opt['generation'] == value['generation'],
            'UPDATER_FLEET_LOCAL_OPT_IN_REQUIRED')
    store.digest(opt['managerCertificateSha256'])
    require(type(opt['actors']) is dict and 1 <= len(opt['actors']) <= 128 and all(
            type(actor) is str and re.fullmatch('[a-f0-9]{32}', actor) and role in ('owner', 'admin')
            for actor, role in opt['actors'].items()), 'UPDATER_FLEET_ACTOR_POLICY_INVALID')
    catalog = store.read(CATALOG)
    require(type(catalog) is dict and set(catalog) == {'schemaVersion', 'artifacts'}
            and type(catalog['schemaVersion']) is int and catalog['schemaVersion'] == 1
            and type(catalog['artifacts']) is dict and 1 <= len(catalog['artifacts']) <= 128,
            'UPDATER_CATALOG_INVALID')
    for artifact, descriptor in catalog['artifacts'].items():
        store.digest(artifact); validate_descriptor(descriptor)
        require(hashlib.sha256(store.canonical(descriptor)).hexdigest() == artifact, 'UPDATER_CATALOG_DESCRIPTOR_HASH_MISMATCH')
    descriptor = catalog['artifacts'].get(value['artifactSha256'])
    require(descriptor is not None, 'UPDATER_ARTIFACT_NOT_IN_LOCAL_CATALOG')
    return opt['deviceId'], descriptor['release']


def validate_descriptor(value):
    fields = {'release', 'targetManifestSha256', 'expectedSourceRootHash', 'expectedSourceReleaseSequence', 'expectedSourceDataEpoch'}
    require(type(value) is dict and set(value) == fields, 'UPDATER_OS_DESCRIPTOR_INVALID')
    image.name(value['release']); store.digest(value['targetManifestSha256']); store.digest(value['expectedSourceRootHash'])
    require(type(value['expectedSourceReleaseSequence']) is int and 1 <= value['expectedSourceReleaseSequence'] <= 999999999999
            and type(value['expectedSourceDataEpoch']) is int and 1 <= value['expectedSourceDataEpoch'] <= (1 << 31) - 1,
            'UPDATER_OS_DESCRIPTOR_SOURCE_INVALID')


def descriptor_for(value):
    descriptor = store.read(CATALOG)['artifacts'][value['artifactSha256']]
    validate_descriptor(descriptor)
    require(hashlib.sha256(store.canonical(descriptor)).hexdigest() == value['artifactSha256'], 'UPDATER_CATALOG_DESCRIPTOR_HASH_MISMATCH')
    return descriptor


def match_plan(record, plan):
    descriptor = record['descriptor']
    require(plan['target']['manifestSha256'] == descriptor['targetManifestSha256'] and plan['target']['release'] == descriptor['release']
            and plan['source']['rootHash'] == descriptor['expectedSourceRootHash']
            and plan['source']['releaseSequence'] == descriptor['expectedSourceReleaseSequence']
            and plan['source']['dataEpoch'] == descriptor['expectedSourceDataEpoch'], 'UPDATER_DELEGATION_EXACT_ARTIFACT_REQUIRED')


def verify_authorization(value, authorization, device_id, *, allow_expired=False):
    """Verify the existing Go fleetdeploy ECDSA claims, never a caller's role."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    fields = ('schemaVersion', 'commandId', 'deviceId', 'generation', 'operation', 'artifactSha256',
              'actorId', 'actorRole', 'requestSha256', 'issuedAt', 'expiresAt')
    require(type(authorization) is dict and set(authorization) == {'claims', 'certificateSha256', 'signature'},
            'UPDATER_MANAGER_AUTHORIZATION_REQUIRED')
    claims = authorization['claims']
    require(type(claims) is dict and set(claims) == set(fields) and type(claims['schemaVersion']) is int
            and claims['schemaVersion'] == 1 and claims['commandId'] == value['commandId']
            and type(claims['generation']) is int and claims['generation'] == value['generation']
            and claims['artifactSha256'] == value['artifactSha256'] and claims['requestSha256'] == value['requestSha256']
            and claims['deviceId'] == device_id and claims['operation'] == 'os.update', 'UPDATER_MANAGER_CLAIMS_MISMATCH')
    digest_input = {'ID': value['commandId'], 'Device': device_id, 'Operation': 'os.update',
                    'Target': value['artifactSha256'], 'Generation': value['generation']}
    require(hashlib.sha256(json.dumps(digest_input, separators=(',', ':')).encode()).hexdigest() == value['requestSha256'],
            'UPDATER_MANAGER_REQUEST_DIGEST_MISMATCH')
    opt = store.read(OPT_IN)
    require(type(claims['actorId']) is str and re.fullmatch('[a-f0-9]{32}', claims['actorId'])
            and claims['actorRole'] in ('owner', 'admin') and opt['actors'].get(claims['actorId']) == claims['actorRole'],
            'UPDATER_MANAGER_ACTOR_POLICY_DENIED')
    now = int(time.time())
    require(type(claims['issuedAt']) is int and type(claims['expiresAt']) is int and claims['issuedAt'] > 0
            and 0 < claims['expiresAt'] - claims['issuedAt'] <= 300 and claims['issuedAt'] <= now + 30
            and (allow_expired or claims['expiresAt'] > now), 'UPDATER_MANAGER_AUTHORIZATION_EXPIRED')
    raw = store.read_bytes(MANAGER_CERTIFICATE, maximum=65536)
    require(raw.count(b'-----BEGIN CERTIFICATE-----') == 1 and raw.strip().endswith(b'-----END CERTIFICATE-----'),
            'UPDATER_MANAGER_CERTIFICATE_INVALID')
    certificate = x509.load_pem_x509_certificate(raw)
    pinned = hashlib.sha256(certificate.public_bytes(serialization.Encoding.DER)).hexdigest()
    instant = datetime.now(timezone.utc)
    require(pinned == opt['managerCertificateSha256'] == authorization['certificateSha256']
            and certificate.not_valid_before_utc <= instant <= certificate.not_valid_after_utc
            and isinstance(certificate.public_key(), ec.EllipticCurvePublicKey), 'UPDATER_MANAGER_CERTIFICATE_PIN_MISMATCH')
    require(type(authorization['signature']) is str and len(authorization['signature']) <= 344,
            'UPDATER_MANAGER_SIGNATURE_INVALID')
    signature = base64.b64decode(authorization['signature'], validate=True)
    require(len(signature) <= 256, 'UPDATER_MANAGER_SIGNATURE_INVALID')
    signed = b'dotger-fleet-compose-authorization-v1\x00' + json.dumps(
        {key: claims[key] for key in fields}, separators=(',', ':')).encode()
    certificate.public_key().verify(signature, signed, ec.ECDSA(hashes.SHA256()))
    return hashlib.sha256(store.canonical(authorization)).hexdigest()


def ledger_metadata(path):
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid in (0, 991) and before.st_nlink == 1
            and before.st_mode & 0o022 == 0 and not path.is_symlink(), 'UPDATER_AGENT_LEDGER_UNTRUSTED')
    for ancestor in path.parents:
        require(not ancestor.is_symlink(), 'UPDATER_AGENT_LEDGER_LINK')
    return before


def agent_row(value, device_id):
    """Read the exact command snapshot without importing SQLite schema code."""
    # The ledger is intentionally agent-owned, unlike the root authority files.
    # Treat local agent UID991 as trusted policy, refuse links/replaced DBs and
    # never use a caller-selected path, extension, table name or SQL fragment.
    before = ledger_metadata(AGENT_LEDGER)
    connection = sqlite3.connect(AGENT_LEDGER.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        connection.execute('PRAGMA query_only=ON'); connection.execute('PRAGMA trusted_schema=OFF')
        connection.execute('BEGIN')
        row = connection.execute('SELECT device_id,generation,request_hash,state FROM agent_commands WHERE id=?',
                                 (value['commandId'],)).fetchone()
        require(row is not None and row[:3] == (device_id, value['generation'], value['requestSha256'])
                and row[3] in ('delegating', 'delegated'), 'UPDATER_AGENT_COMMAND_MISMATCH')
    finally:
        connection.close()
    after = AGENT_LEDGER.lstat()
    require((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino), 'UPDATER_AGENT_LEDGER_REPLACED')


def public(record):
    keys = TUPLE_FIELDS | {'delegationId', 'deviceId', 'transactionId', 'phase', 'errorCode', 'terminalProof', 'observationProof',
                          'createdAt', 'updatedAt', 'planId', 'planSha256'}
    return {key: value for key, value in record.items() if key in keys}


def save(record, phase, **values):
    record.update(values); record.update(phase=phase, updatedAt=int(time.time()))
    store.write(path_for(record['commandId']), record, replace=True)
    return record


def delegate(*, commandId, generation, requestSha256, artifactSha256, authorization):
    executor.initialize()
    value = validate_tuple(dict(commandId=commandId, generation=generation,
                                requestSha256=requestSha256, artifactSha256=artifactSha256))
    with store.lock():
        store.prepare_directory(store.ROOT, 'delegations')
        path = path_for(commandId)
        if path.exists():
            existing = store.read(path); match(existing, value)
            return public(existing)  # ambiguity never causes a second launch
        device_id, release = policy(value); agent_row(value, device_id)
        authorization_sha = verify_authorization(value, authorization, device_id)
        require(len(list(path.parent.glob('*.json'))) < 512, 'UPDATER_DELEGATION_JOURNAL_CAPACITY')
        record = {'schemaVersion': 1, **value, 'deviceId': device_id, 'release': release,
                  'delegationId': 'delegate_' + commandId, 'phase': 'DELEGATE_INTENT',
                  'authorization': authorization, 'authorizationSha256': authorization_sha, 'descriptor': descriptor_for(value),
                  'planId': 'plan_' + uuid.uuid4().hex, 'createdAt': int(time.time()), 'workerLaunchIntent': True}
        store.write(path, record)
        try:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'run', commandId], cwd='/',
                             env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C', 'PYTHONNOUSERSITE': '1'},
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=None,
                             start_new_session=True, close_fds=True)
        except BaseException:
            save(record, 'NEEDS_ATTENTION', errorCode='UPDATER_DELEGATION_LAUNCH_UNKNOWN')
            raise
        return public(record)


@dataclass(frozen=True)
class DelegationAuthorization:
    command_id: str
    plan_id: str
    plan_sha256: str
    _authority: object


def authorize(record):
    value = tuple_of(record)
    current = store.read(path_for(value['commandId'])); match(current, value)
    device_id, release = policy(value); agent_row(value, device_id)
    require(verify_authorization(value, current['authorization'], device_id, allow_expired=True) == current['authorizationSha256'],
            'UPDATER_DELEGATION_AUTHORIZATION_CHANGED')
    require(current['phase'] == 'PLANNED' and current['deviceId'] == device_id and current['release'] == release
            and current['descriptor'] == descriptor_for(value)
            and current['planId'] == record['planId'] and current['planSha256'] == record['planSha256'],
            'UPDATER_DELEGATION_APPROVAL_CHANGED')
    return DelegationAuthorization(value['commandId'], current['planId'], current['planSha256'], _AUTHORITY)


def bind_execution(authority, job):
    """Called under executor.lock after QUEUED fsync and before worker launch."""
    require(type(authority) is DelegationAuthorization and authority._authority is _AUTHORITY
            and job['planId'] == authority.plan_id and job['planSha256'] == authority.plan_sha256,
            'UPDATER_ACTUAL_DELEGATION_AUTHORITY_REQUIRED')
    record = store.read(path_for(authority.command_id))
    require(authorize(record) == authority and job['target']['manifestSha256'] == record['descriptor']['targetManifestSha256'],
            'UPDATER_DELEGATION_ARTIFACT_CHANGED')
    match_plan(record, job)
    save(record, 'APPLY_QUEUED', transactionId=job['transactionId'], source=job['source'], target=job['target'])
    projection = {'schemaVersion': 1, 'phase': 'APPLY_QUEUED', 'delegationId': record['delegationId'],
                  'transactionId': job['transactionId'], 'deviceId': record['deviceId'], **tuple_of(record),
                  'planId': job['planId'], 'planSha256': job['planSha256'], 'createdAt': int(time.time())}
    projection_path = store.ROOT / 'delegation-admission.json'
    store.write(projection_path, projection, replace=projection_path.exists())


def admission_for(transaction):
    """Root-only exact single-row exemption proof; JSON claims alone are insufficient."""
    store.root(); store.identifier(transaction, 'update')
    projection_path = store.ROOT / 'delegation-admission.json'
    metadata = projection_path.lstat()
    require(metadata.st_uid == 0 and metadata.st_gid == 0 and stat.S_IMODE(metadata.st_mode) == 0o600,
            'UPDATER_DELEGATION_ADMISSION_PRIVATE_ROOT_REQUIRED')
    value = store.read(projection_path)
    fields = {'schemaVersion', 'phase', 'delegationId', 'transactionId', 'deviceId', 'planId', 'planSha256', 'createdAt'} | TUPLE_FIELDS
    require(type(value) is dict and set(value) == fields and value['schemaVersion'] == 1
            and value['phase'] == 'APPLY_QUEUED' and value['transactionId'] == transaction,
            'UPDATER_DELEGATION_ADMISSION_SCHEMA')
    record = store.read(path_for(value['commandId'])); match(record, {key: value[key] for key in TUPLE_FIELDS})
    device_id, release = policy(tuple_of(record))
    require(device_id == record['deviceId'] and release == record['release'] and record['descriptor'] == descriptor_for(tuple_of(record)),
            'UPDATER_DELEGATION_POLICY_CHANGED')
    require(verify_authorization(tuple_of(record), record['authorization'], device_id, allow_expired=True) == record['authorizationSha256'],
            'UPDATER_DELEGATION_AUTHORIZATION_CHANGED')
    require(record['phase'] == 'APPLY_QUEUED' and all(record.get(key) == value[key] for key in
            ('delegationId', 'transactionId', 'deviceId', 'planId', 'planSha256')), 'UPDATER_DELEGATION_ADMISSION_CHANGED')
    job = store.read(executor.job_path())
    require(job['transactionId'] == transaction and job['planId'] == value['planId'] and job['planSha256'] == value['planSha256']
            and job['target']['manifestSha256'] == record['descriptor']['targetManifestSha256'] and job.get('delegationId') == value['delegationId']
            and job['phase'] not in executor.TERMINAL, 'UPDATER_DELEGATION_EXECUTION_CHANGED')
    agent_row(tuple_of(record), record['deviceId'])
    return value


def run(command_id):
    store.root()
    record = None
    try:
        with store.lock(wait_seconds=10):
            record = store.read(path_for(command_id))
            require(record['phase'] == 'DELEGATE_INTENT', 'UPDATER_DELEGATION_NO_RELAUNCH')
            value = tuple_of(record)
            device_id, release = policy(value); agent_row(value, device_id)
            require(verify_authorization(value, record['authorization'], device_id, allow_expired=True) == record['authorizationSha256'],
                    'UPDATER_DELEGATION_AUTHORIZATION_CHANGED')
            save(record, 'PLANNING')
            store.write(executor.plan_path(record['planId']), {'schemaVersion': 1, 'phase': 'PLAN_QUEUED',
                        'planId': record['planId'], 'release': release, 'createdAt': int(time.time()), 'executionAvailable': False})
        plan = executor.make_plan(release, record['planId'])
        match_plan(record, plan)
        with store.lock():
            current = store.read(path_for(command_id)); match(current, value)
            require(current['phase'] == 'PLANNING', 'UPDATER_DELEGATION_STATE_CHANGED')
            save(record, 'PLANNED', planSha256=plan['planSha256'])
            authorization = authorize(record)
        executor.apply(record['planId'], plan['planSha256'], _delegation=authorization)
        return public(store.read(path_for(command_id)))
    except BaseException:
        if record is not None:
            with store.lock(wait_seconds=10):
                current = store.read(path_for(command_id))
                if current['phase'] in ('DELEGATE_INTENT', 'PLANNING', 'PLANNED'):
                    save(current, 'NEEDS_ATTENTION', errorCode='UPDATER_DELEGATION_REQUIRES_REVIEW')
        raise


@contextmanager
def observation_deadline(seconds=6):
    # The root RPC loop is single-threaded. Bound the entire read-only probe,
    # including existing command/socket clients with longer individual limits.
    # Windows fixtures explicitly lack this Linux runtime primitive.
    require(hasattr(signal, 'setitimer') and hasattr(signal, 'SIGALRM'), 'UPDATER_LINUX_OBSERVATION_TIMER_REQUIRED')
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    require(previous_timer == (0.0, 0.0), 'UPDATER_OBSERVATION_TIMER_IN_USE')
    def expired(_signum, _frame):
        raise TimeoutError('UPDATER_OBSERVATION_DEADLINE')
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)


def terminal_proof(record, terminal):
    with observation_deadline():
        return _terminal_proof(record, terminal)


def _terminal_proof(record, terminal):
    transaction = record['transactionId']
    require(terminal.get('transactionId') == transaction and terminal.get('completionFinalized') is True
            and terminal.get('phase') in ('BLESSED', 'ROLLED_BACK'), 'UPDATER_DELEGATION_TERMINAL_UNPROVEN')
    plan = store.read(executor.plan_path(record['planId']))
    match_plan(record, plan)
    require(plan['planSha256'] == record['planSha256']
            and all(terminal.get(key) == plan['target'][target_key] for key, target_key in
                    (('targetSlot', 'slot'), ('release', 'release'), ('releaseSequence', 'releaseSequence'),
                     ('rootHash', 'rootHash'), ('ukiSha256', 'ukiSha256'))), 'UPDATER_DELEGATION_TERMINAL_ARTIFACT_CHANGED')
    target = plan['target'] if terminal['phase'] == 'BLESSED' else plan['source']
    observed = executor.health.probe(executor.live.POLICY)
    require(all(observed.get(key) == target[key] for key in ('slot', 'release', 'dataEpoch', 'rootHash'))
            and type(observed.get('bootId')) is str and re.fullmatch('[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', observed['bootId'])
            and observed.get('bootId') != plan['source']['bootId']
            and type(observed.get('observedAt')) is int and 0 <= int(time.time()) - observed['observedAt'] < 30,
            'UPDATER_DELEGATION_ACTUAL_BOOT_UNPROVEN')
    previous = record.get('terminalProof')
    require(previous is None or observed['bootId'] == previous['bootId'], 'UPDATER_DELEGATION_OBSERVED_BOOT_CHANGED')
    current_path = executor.STATE / 'current-release.json'
    current = store.read(current_path)
    require(current.get('accepted') is True and all(current.get(key) == target[key] for key in
            ('slot', 'release', 'releaseSequence', 'dataEpoch', 'rootHash', 'ukiSha256')),
            'UPDATER_DELEGATION_CURRENT_RELEASE_CHANGED')
    if terminal['phase'] == 'BLESSED':
        entry = executor.ESP / 'EFI/Linux' / image.entry_name(target['releaseSequence'], target['slot'], blessed=True)
        require(image.sha(entry) == target['ukiSha256'], 'UPDATER_DELEGATION_BLESSED_UKI_CHANGED')
    else:
        executor.exhausted_entry(terminal)
    proof = {**tuple_of(record), 'referenceId': record['delegationId'], 'outcome': terminal['phase'],
             'transactionId': transaction, 'bootId': observed['bootId'], 'sourceBootId': plan['source']['bootId'],
             'observedAt': observed['observedAt'], 'terminalSha256': image.sha(executor.STATE / (transaction + '.json')),
             'currentReleaseSha256': image.sha(current_path), 'rootHash': target['rootHash'], 'ukiSha256': target['ukiSha256']}
    proof['proofSha256'] = hashlib.sha256(store.canonical(proof)).hexdigest()
    return proof


def lookup(*, commandId, generation, requestSha256, artifactSha256):
    store.root()
    value = validate_tuple(dict(commandId=commandId, generation=generation,
                                requestSha256=requestSha256, artifactSha256=artifactSha256))
    path = path_for(commandId)
    require(path.exists(), 'UPDATER_DELEGATION_NOT_FOUND')
    record = store.read(path); match(record, value)
    # Even terminal lookups must re-observe the same running boot and health.
    # Historical success alone is insufficient for a rollout observation window.
    transaction = record.get('transactionId')
    if transaction:
        history = executor.STATE / (transaction + '.json')
        if history.exists():
            terminal = store.read(history)
            if terminal.get('phase') in ('BLESSED', 'ROLLED_BACK') and terminal.get('completionFinalized') is True:
                proof = terminal_proof(record, terminal)
                with store.lock():
                    current = store.read(path); match(current, value)
                    require(current.get('transactionId') == transaction, 'UPDATER_DELEGATION_TRANSACTION_CHANGED')
                    if 'terminalProof' not in current:
                        current['terminalProof'] = proof
                    save(current, terminal['phase'], observationProof=proof)
                    return public(current)
            if terminal.get('phase') in ('BLESSED', 'ROLLED_BACK'):
                return {**public(record), 'phase': 'FINALIZING'}
        job = store.read(executor.job_path())
        require(job['transactionId'] == transaction, 'UPDATER_DELEGATION_TRANSACTION_CHANGED')
        phase = 'FINALIZING' if job['phase'] in ('BLESSED', 'ROLLED_BACK') else job['phase']
        return {**public(record), 'phase': phase, **({'errorCode': job['errorCode']} if job.get('errorCode') else {})}
    if record['phase'] == 'DELEGATE_INTENT' and int(time.time()) - record['createdAt'] > 120:
        return {**public(record), 'phase': 'NEEDS_ATTENTION', 'errorCode': 'UPDATER_DELEGATION_LAUNCH_UNKNOWN'}
    return public(record)


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != 'run':
        raise SystemExit('UPDATER_DELEGATION_FIXED_COMMAND_REQUIRED')
    try:
        run(sys.argv[2])
    except Exception:
        print('{"level":"error","service":"dotger-updater","operation":"update.delegation","errorCode":"DELEGATION_REQUIRES_REVIEW"}',
              file=sys.stderr, flush=True)
        raise SystemExit(1) from None
