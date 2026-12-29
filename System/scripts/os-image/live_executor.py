"""Root live updater: TUF -> approval CAS -> RAUC -> readback -> arm -> boot recovery.

Legacy live_update remains a read-only API. This separate executor accepts only
release IDs and previously observed plan hashes; no device/path/URL/provider JSON.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid

# The boot/worker CLI and workloads must share the same authority class/token.
# Running this file as __main__ must not create a second live_executor module.
if __name__ == '__main__':
    sys.modules.setdefault('live_executor', sys.modules[__name__])

import health
import live_update as live
import maintenance
import rauc_adapter
import rauc_bus
import tuf_cache
import update_binding as binding
import update_preview
import update_store as store
import workloads

image, require = store.image, store.require
STATE, ESP, DATA = Path('/os-state'), Path('/efi'), Path('/data')
GATE = Path('/run/dotger-maintenance')
PROTOCOL = Path('/usr/lib/dotger/update-protocol')
PROTOCOL_BYTES = b'dotger-live-executor-v1\n'
TERMINAL = frozenset(('BLESSED', 'ROLLED_BACK', 'CANCELLED'))
_ROLLBACK_AUTHORITY = object()


def job_path():
    return store.ROOT / 'execution.json'


def initialize():
    store.root()
    store.prepare_directory(STATE, 'update')
    store.prepare_directory(store.ROOT, 'plans')
    store.prepare_directory(DATA / 'privileged', 'update')


def save(job, phase, **values):
    job.update(values)
    job.update(phase=phase, updatedAt=int(time.time()), revision=job.get('revision', 0) + 1)
    store.write(job_path(), job, replace=job_path().exists())
    return job


def plan_path(plan_id):
    store.identifier(plan_id, 'plan')
    return store.ROOT / 'plans' / (plan_id + '.json')


def require_protocol(manifest):
    require(store.read_bytes(PROTOCOL, 128) == PROTOCOL_BYTES
            and manifest.get('updateProtocol') == PROTOCOL_BYTES.decode().strip(), 'UPDATER_ROUNDTRIP_PROTOCOL_REQUIRED')


def make_plan(release, plan_id):
    initialize()
    with store.lock(wait_seconds=10):
        if job_path().exists():
            require(store.read(job_path())['phase'] in TERMINAL, 'UPDATER_TRANSACTION_PENDING')
        directory, receipt = tuf_cache.acquire(release)
        with update_preview.preview(release) as observed:
            snapshot = observed.revalidate()
            manifest = store.read(directory / 'release-manifest.json')
            require_protocol(manifest)
            value = snapshot['plan']
            record = {'schemaVersion': 1, 'phase': 'PLANNED', 'planId': value['planId'],
                      'expiresAt': value['expiresAt'], 'source': value['source'], 'target': value['target'],
                      'bindingSha256': hashlib.sha256(store.canonical(snapshot['binding'])).hexdigest(),
                      'tufDescriptorSha256': receipt['descriptorSha256'], 'bundleSha256': receipt['bundleSha256'],
                      'executionAvailable': True}
            record['planId'] = plan_id
            record['planSha256'] = hashlib.sha256(store.canonical(record)).hexdigest()
            store.write(plan_path(record['planId']), record, replace=True)
            return record


def queue_plan(release):
    initialize(); image.name(release)
    with store.lock():
        require(len(list((store.ROOT / 'plans').glob('*.json'))) < 128, 'UPDATER_REVIEW_JOURNAL_CAPACITY')
        record = {'schemaVersion': 1, 'planId': 'plan_' + uuid.uuid4().hex, 'release': release,
                  'phase': 'PLAN_QUEUED', 'createdAt': int(time.time()), 'executionAvailable': False}
        store.write(plan_path(record['planId']), record)
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'plan', record['planId']], cwd='/',
                         env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C', 'PYTHONNOUSERSITE': '1'},
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=None,
                         start_new_session=True, close_fds=True)
        return record


def run_plan(plan_id):
    record = store.read(plan_path(plan_id))
    require(record['phase'] == 'PLAN_QUEUED', 'UPDATER_PLAN_NOT_QUEUED')
    try:
        return make_plan(record['release'], plan_id)
    except BaseException:
        record.update(phase='PLAN_FAILED', errorCode='UPDATER_PLAN_FAILED')
        store.write(plan_path(plan_id), record, replace=True)
        raise


def approved(plan_id, plan_sha):
    store.digest(plan_sha)
    value = store.read(plan_path(plan_id))
    require(value.get('planId') == plan_id and value.get('phase') == 'PLANNED'
            and value.get('executionAvailable') is True
            and value.get('planSha256') == plan_sha
            and hashlib.sha256(store.canonical({k: v for k, v in value.items() if k != 'planSha256'})).hexdigest() == plan_sha,
            'UPDATER_APPROVAL_CAS_MISMATCH')
    require(type(value.get('expiresAt')) is int and int(time.time()) < value['expiresAt'], 'UPDATER_APPROVAL_EXPIRED')
    return value


def spawn_worker(transaction, mode='run'):
    store.identifier(transaction, 'update')
    require(mode in ('run', 'recover'), 'UPDATER_WORKER_MODE')
    # The launched child is root-owned packaged source with a fixed operation;
    # no shell, inherited credentials, user cwd or operator path is consumed.
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), mode, transaction], cwd='/',
                     env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C', 'PYTHONNOUSERSITE': '1'},
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=None,
                     start_new_session=True, close_fds=True)


def apply(plan_id, plan_sha, *, _delegation=None):
    initialize()
    with store.lock():
        if job_path().exists():
            previous = store.read(job_path())
            if previous.get('planId') == plan_id and previous.get('planSha256') == plan_sha:
                return previous  # same idempotent job, including failed/unknown
            require(previous['phase'] in TERMINAL, 'UPDATER_TRANSACTION_PENDING')
        value = approved(plan_id, plan_sha)
        job = {'schemaVersion': 1, 'transactionId': 'update_' + uuid.uuid4().hex, 'planId': plan_id,
               'planSha256': plan_sha, 'source': value['source'], 'target': value['target'],
               'createdAt': int(time.time()), 'productionAdmission': False}
        if _delegation is not None:
            import update_delegation
            require(type(_delegation) is update_delegation.DelegationAuthorization
                    and _delegation._authority is update_delegation._AUTHORITY, 'UPDATER_ACTUAL_DELEGATION_AUTHORITY_REQUIRED')
            job['delegationId'] = 'delegate_' + _delegation.command_id
        save(job, 'QUEUED', workerLaunchIntent=True)
        try:
            if _delegation is not None:
                update_delegation.bind_execution(_delegation, job)
            spawn_worker(job['transactionId'])
        except BaseException:
            save(job, 'NEEDS_ATTENTION', errorCode='UPDATER_WORKER_START_UNKNOWN')
            raise
        return job


def cancel(plan_id, plan_sha):
    initialize()
    with store.lock():
        value = approved(plan_id, plan_sha)
        require(not job_path().exists() or store.read(job_path()).get('planId') != plan_id, 'UPDATER_EXECUTING_PLAN_CANNOT_CANCEL')
        value['phase'] = 'CANCELLED'
        store.write(plan_path(plan_id), value, replace=True)
        return {'planId': plan_id, 'phase': 'CANCELLED'}


def status():
    initialize()
    configured = store.CONFIG.is_file() and tuf_cache.BOOTSTRAP.is_file() and live.TRUST.is_file() and live.CERTIFICATE.is_file()
    plans = []
    for path in sorted((store.ROOT / 'plans').glob('plan_*.json'), key=lambda p: p.stat().st_mtime_ns, reverse=True)[:20]:
        plans.append(store.read(path))
    return {'configured': configured, 'pending': store.read(job_path()) if job_path().exists() else None,
            'plans': plans, 'productionAdmission': False}


@contextmanager
def held_asset(path, expected):
    image.private_directory(path.parent, root_required=True)
    with image.oskit.regular_fd(path) as stream:
        original = os.fstat(stream.fileno())
        require(original.st_uid == 0 and original.st_mode & 0o022 == 0 and image.sha(path) == expected,
                'UPDATER_ASSET_UNTRUSTED')
        class PayloadLease:
            def revalidate(self):
                current, published = os.fstat(stream.fileno()), path.lstat()
                require(all(getattr(original, key) == getattr(current, key) == getattr(published, key)
                            for key in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')),
                        'UPDATER_HELD_ASSET_CHANGED')
                stream.seek(0)
                result = hashlib.sha256()
                while True:
                    block = stream.read(1 << 20)
                    if not block: break
                    result.update(block)
                require(result.hexdigest() == expected and os.fstat(stream.fileno()) == current,
                        'UPDATER_HELD_ASSET_CHANGED')
        lease = PayloadLease()
        yield lease
        lease.revalidate()


def context_from_observation(observed, plan, manifest, directory, transaction, operation):
    require(type(observed) is update_preview.HeldPreview, 'UPDATER_LIVE_PREVIEW_REQUIRED')
    snapshot = observed.revalidate()
    require(int(time.time()) < plan['expiresAt'], 'UPDATER_APPROVAL_EXPIRED')
    require(snapshot['plan']['source'] == plan['source'] and snapshot['plan']['target'] == plan['target']
            and hashlib.sha256(store.canonical(snapshot['binding'])).hexdigest() == plan['bindingSha256'],
            'UPDATER_APPROVED_BINDING_CHANGED')
    facts = snapshot['binding']
    node, source = facts['target'], facts['source']
    geometry = {p['name']: p for p in facts['geometry']['partitions']}
    return {'schemaVersion': 1, 'state': 'WRITE_INTENT', 'transactionId': transaction, 'operationId': operation,
            'createdAt': int(time.time()), 'executeBefore': int(time.time()) + 7200,
            'activeSlot': source['slot'], 'targetSlot': plan['target']['slot'],
            'targetDevice': '/dev/' + node['kname'], 'major': node['major'], 'minor': node['minor'],
            'parentKname': node['parentKname'], 'startBytes': node['startBytes'],
            'partuuid': geometry['OS_' + plan['target']['slot']]['partuuid'], 'diskseq': facts['parentDiskseq'],
            'logicalSectorBytes': facts['geometry']['logicalSectorBytes'],
            'certificate': str(live.CERTIFICATE), 'certificateSha256': plan['target']['certificateSha256'],
            'manifestSha256': plan['target']['manifestSha256'],
            'launcherSha256': hashlib.sha256(rauc_adapter.LAUNCHER).hexdigest(),
            'bundleSha256': plan['bundleSha256'], 'sourceRootHash': source['rootHash'],
            'sourceBootId': source['bootId'],
            'targetRootSha256': manifest['roots']['os']['sha256']}


def verify_target(context, metadata):
    target = Path(context['targetDevice'])
    descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        opened = os.fstat(descriptor)
        require(stat.S_ISBLK(opened.st_mode) and (os.major(opened.st_rdev), os.minor(opened.st_rdev)) ==
                (context['major'], context['minor']), 'UPDATER_READBACK_DEVICE_CHANGED')
        rauc_adapter.validate_writer_geometry(rauc_adapter.writer_geometry(descriptor), context)
        sysfs = Path('/sys/class/block') / context['parentKname'] / 'diskseq'
        require(int(sysfs.read_text('ascii')) == context['diskseq'], 'UPDATER_READBACK_PARENT_CHANGED')
        with os.fdopen(descriptor, 'rb', closefd=False) as stream:
            result, remaining = hashlib.sha256(), image.OS_BYTES
            while remaining:
                block = stream.read(min(1 << 20, remaining))
                require(block, 'UPDATER_READBACK_TRUNCATED')
                result.update(block); remaining -= len(block)
        require(result.hexdigest() == metadata['sha256'], 'UPDATER_READBACK_HASH_MISMATCH')
        image.run(['veritysetup', 'verify', *image.verity_args(metadata), '/proc/self/fd/' + str(descriptor),
                   '/proc/self/fd/' + str(descriptor), metadata['rootHash']], pass_fds=(descriptor,), timeout=600)
        rauc_adapter.validate_writer_geometry(rauc_adapter.writer_geometry(descriptor), context)
    finally:
        os.close(descriptor)


def request_reboot():
    image.run(['systemctl', '--no-block', 'reboot'], timeout=15)


def run(transaction):
    store.root(); store.identifier(transaction, 'update')
    with store.lock(wait_seconds=10):
        job = store.read(job_path())
        require(job['transactionId'] == transaction and job['phase'] == 'QUEUED', 'UPDATER_JOB_NOT_QUEUED_NO_REPLAY')
        try:
            # Check the existing shared OS_STATE history budget before draining
            # applications or writing an inactive slot, then arm rechecks it.
            with image.transaction_lock(STATE):
                pass
            plan = approved(job['planId'], job['planSha256'])
            directory, receipt = tuf_cache.acquire(plan['target']['release'])
            require((receipt['descriptorSha256'], receipt['bundleSha256']) ==
                    (plan['tufDescriptorSha256'], plan['bundleSha256']), 'UPDATER_TUF_APPROVAL_CHANGED')
            manifest = image.verify_release(directory, live.CERTIFICATE, plan['target']['certificateSha256'])
            require_protocol(manifest)
            with held_asset(directory / 'update.raucb', plan['bundleSha256']) as payload, update_preview.preview(plan['target']['release']) as observed:
                observed.revalidate()
                require(observed.as_dict()['plan']['source'] == plan['source'] and observed.as_dict()['plan']['target'] == plan['target'],
                        'UPDATER_APPROVED_RELEASE_CHANGED')
                operation = str(uuid.uuid4())
                context = context_from_observation(observed, plan, manifest, directory, transaction, operation)
                pending = {'schemaVersion': 1, 'transactionId': transaction, 'phase': 'DRAINING',
                               'sourceSlot': plan['source']['slot'], 'sourceRelease': plan['source']['release'],
                               'source': plan['source'], 'targetSlot': plan['target']['slot'],
                               'release': manifest['release'], 'releaseSequence': manifest['releaseSequence'],
                               'dataEpoch': manifest['dataEpoch'], 'rootSha256': manifest['roots']['os']['sha256'],
                               'rootHash': manifest['roots']['os']['rootHash'], 'ukiSha256': plan['target']['ukiSha256'],
                               'entry': image.entry_name(manifest['releaseSequence'], plan['target']['slot']),
                               'quarantinedEntries': [], 'dockerSocket': '/run/docker.sock', 'createdAt': int(time.time())}
                # Persist the reboot barrier BEFORE entering maintenance or
                # changing a restart policy. A crash cannot reopen admission.
                store.write(STATE / 'pending-update.json', pending)
                save(job, 'DRAINING')
                maintenance.enter(GATE, transaction[7:], 240)
                with image.maintenance_lease(transaction):
                    receipt = workloads._stop_workloads(STATE, transaction, DATA / 'system/db/control.db',
                                                        DATA / 'privileged/hostd/operations.json')
                    pending['phase'] = 'WRITE_INTENT'
                    store.write(STATE / 'pending-update.json', pending, replace=True)
                    store.write(rauc_adapter.CONTEXT, context)
                    save(job, 'READY_TO_SUBMIT', operationId=operation)
                    bus = rauc_bus.RaucBus()
                    require(bus.property('BootSlot') == plan['source']['slot'], 'RAUC_BOOT_SLOT_MISMATCH')
                    bus.inspect(directory / 'update.raucb', manifest['roots']['os'])
                    def before_submit(owner):
                        payload.revalidate()
                        approved(job['planId'], job['planSha256'])
                        save(job, 'RAUC_SUBMIT_INTENT', raucOwner=owner)
                    result = bus.install(directory / 'update.raucb', operation,
                        before_submit,
                        lambda owner: save(job, 'SUBMITTED', raucOwner=owner))
                    context_after = store.read(rauc_adapter.CONTEXT)
                    require(context_after == {**context, 'state': 'ROOT_VERIFIED'}, 'RAUC_HOOK_COMPLETION_CONTEXT_MISMATCH')
                    proof = rauc_bus.validate_installation(result['slots'], plan['target']['slot'], operation,
                                                          manifest['roots']['os']['sha256'], image.OS_BYTES)
                    verify_target(context, manifest['roots']['os'])
                    save(job, 'ROOT_VERIFIED', completion={**proof, 'owner': result['owner'], 'completedResult': 0})
                    payload.revalidate()
                    staged = image.stage_uki(ESP, directory, manifest, plan['target']['slot'], transaction)
                    pending.update(phase='PREPARED', stagedUki=str(staged), bootArmed=False)
                    store.write(STATE / 'pending-update.json', pending, replace=True)
                    save(job, 'PREPARED')
                    workloads.verify_stopped(STATE, transaction, receipt)
                    fresh_receipt = {**receipt, 'createdAt': int(time.time()),
                                     'previousReceiptSha256': image.sha(STATE / (transaction + '.maintenance.json'))}
                    arm_receipt = STATE / (transaction + '.arm-maintenance.json')
                    store.write(arm_receipt, fresh_receipt)
                    rauc_adapter.CONTEXT.unlink(); image.sync_dir(store.ROOT)
                # arm_update obtains and holds its own EX lease and rechecks
                # exact STOPPED policies and live ledger state before publish.
                image.arm_update(ESP, STATE, DATA, transaction, arm_receipt)
                save(job, 'ARMED', rebootIntent=True)
            request_reboot()
            return job
        except BaseException:
            unknown = job['phase'] in ('RAUC_SUBMIT_INTENT', 'SUBMITTED')
            failed_phase = job['phase']
            if job['phase'] == 'ARMED':
                save(job, 'ARMED', errorCode='UPDATER_REBOOT_OUTCOME_UNKNOWN')
            else:
                save(job, 'SUBMIT_UNKNOWN' if unknown else 'NEEDS_ATTENTION',
                     failedPhase=failed_phase,
                     errorCode='UPDATER_SUBMIT_OUTCOME_UNKNOWN' if unknown else 'UPDATER_EXECUTION_REQUIRES_REVIEW')
            raise


def exhausted_entry(pending):
    matches = list((ESP / 'EFI/Linux').glob('dotger-os-%012d-%s*.efi' % (pending['releaseSequence'], pending['targetSlot'].lower())))
    require(len(matches) == 1 and matches[0].name == 'dotger-os-%012d-%s+0-3.efi' %
            (pending['releaseSequence'], pending['targetSlot'].lower()) and image.sha(matches[0]) == pending['ukiSha256'],
            'UPDATER_EXHAUSTED_CANDIDATE_REQUIRED')
    return matches[0]


@dataclass(frozen=True)
class RollbackObservation:
    transaction: str
    terminal_sha256: str
    boot_id: str
    _authority: object


def rollback_observation(transaction):
    """Mint authority only after an actual same-boot health and exhausted EFI read."""
    store.root(); store.identifier(transaction, 'update')
    terminal_path = STATE / (transaction + '.json')
    terminal = store.read(terminal_path)
    require(terminal['phase'] == 'ROLLED_BACK' and terminal['transactionId'] == transaction, 'UPDATER_ROLLBACK_TERMINAL_REQUIRED')
    source = terminal['source']
    observed = health.probe(live.POLICY)
    require(all(observed.get(k) == source[k] for k in ('slot', 'release', 'dataEpoch', 'rootHash'))
            and observed['bootId'] == terminal['rollbackBootId'] and observed['bootId'] != source['bootId'],
            'UPDATER_ROLLBACK_ACTUAL_SOURCE_MISMATCH')
    exhausted_entry(terminal)
    current = store.read(STATE / 'current-release.json')
    require(current['accepted'] is True and all(current[k] == source[k] for k in
            ('slot', 'release', 'releaseSequence', 'dataEpoch', 'rootHash', 'ukiSha256')), 'UPDATER_ROLLBACK_CURRENT_CHANGED')
    require(image.gate_result(store.read(STATE / 'migration.json'), store.read(DATA / '.dotger-gate/migration.json'),
                              source['release'], source['dataEpoch']) == 'NORMAL_RUNTIME', 'UPDATER_ROLLBACK_GATE_BLOCKED')
    return RollbackObservation(transaction, image.sha(terminal_path), observed['bootId'], _ROLLBACK_AUTHORITY)


def finish_rollback(pending):
    transaction, source = pending['transactionId'], pending['source']
    fresh = STATE / (transaction + '.rollback-health-' + uuid.uuid4().hex + '.json')
    receipt = health.collect(live.POLICY, transaction, fresh)
    require(all(receipt[k] == source[k] for k in ('slot', 'release', 'dataEpoch', 'rootHash'))
            and receipt['bootId'] != source['bootId'], 'UPDATER_FALLBACK_SOURCE_HEALTH_MISMATCH')
    exhausted_entry(pending)
    with image.transaction_lock(STATE), image.maintenance_lease(transaction) as admission:
        current_pending = store.read(STATE / 'pending-update.json')
        require(current_pending == pending and pending['phase'] in ('ARMED', 'ARM_INTENT', 'ROLLED_BACK'), 'UPDATER_FALLBACK_PENDING_CHANGED')
        pair = store.read(STATE / 'migration.json')
        require(image.gate_result(pair, store.read(DATA / '.dotger-gate/migration.json'), source['release'], source['dataEpoch'])
                == 'NORMAL_RUNTIME', 'UPDATER_FALLBACK_EXACT_ROUNDTRIP_REQUIRED')
        terminal = {**pending, 'phase': 'ROLLED_BACK', 'rollbackBootId': receipt['bootId'],
                    'rollbackHealthSha256': image.sha(fresh), 'rolledBackAt': int(time.time())}
        history = STATE / (transaction + '.json')
        if history.exists():
            previous = store.read(history)
            require(previous['phase'] == 'ROLLED_BACK' and previous['source'] == source
                    and previous['rollbackBootId'] == receipt['bootId'], 'UPDATER_CONFLICTING_ROLLBACK_HISTORY')
            terminal = previous
        else:
            store.write(history, terminal)
        store.write(STATE / 'pending-update.json', terminal, replace=True)
        # Keep the authenticated exact R0/R1 gate pair through rollback. Both
        # versions stay compatible; no partial epoch rewrite is introduced.
        proof = rollback_observation(transaction)
        workloads.restore_after_rollback(STATE, transaction, proof, admission=admission)
        (STATE / 'pending-update.json').unlink(); image.sync_dir(STATE)
        admission.resume()
        terminal['completionFinalized'] = True
        store.write(history, terminal, replace=True)
        return terminal


def recover(transaction=None):
    initialize()
    with store.lock():
        if not job_path().exists():
            return {'phase': 'IDLE'}
        job = store.read(job_path())
        if transaction is not None:
            require(job['transactionId'] == transaction, 'UPDATER_TRANSACTION_CHANGED')
        transaction = job['transactionId']
        if job['phase'] in TERMINAL:
            return job
        if job['phase'] in ('RAUC_SUBMIT_INTENT', 'SUBMITTED', 'SUBMIT_UNKNOWN'):
            return save(job, 'SUBMIT_UNKNOWN', resubmitAllowed=False, errorCode='UPDATER_SUBMIT_OUTCOME_UNKNOWN')
        pending_path = STATE / 'pending-update.json'
        if not pending_path.exists():
            history = STATE / (transaction + '.json')
            if history.exists():
                terminal = store.read(history)
                require(terminal.get('completionFinalized') is True and terminal['phase'] in TERMINAL, 'UPDATER_TERMINAL_INCOMPLETE')
                return save(job, terminal['phase'])
            return save(job, 'NEEDS_ATTENTION', errorCode='UPDATER_NO_REPLAY_AFTER_INTERRUPTION')
        pending = store.read(pending_path)
        require(pending['transactionId'] == transaction, 'UPDATER_PENDING_TRANSACTION_MISMATCH')
        boot = health.commandline()
        if pending['phase'] in ('ARMED', 'ARM_INTENT', 'BLESSED') and boot['dotger.slot'] == pending['targetSlot']:
            require(boot['dotger.roothash'] == pending['rootHash'], 'UPDATER_CANDIDATE_ROOT_MISMATCH')
            try:
                receipt_path = STATE / (transaction + '.candidate-health-' + uuid.uuid4().hex + '.json')
                health.collect(live.POLICY, transaction, receipt_path)
            except BaseException:
                # Only a still-counted trial can be rebooted automatically.
                # A partial blessing may already have removed the counter and
                # must not become an unlimited reboot loop.
                entries = list((ESP / 'EFI/Linux').glob('dotger-os-%012d-%s*.efi' %
                               (pending['releaseSequence'], pending['targetSlot'].lower())))
                counted = len(entries) == 1 and re.fullmatch(r'dotger-os-\d{12}-[ab]\+(?:2-1|1-2|0-3)\.efi', entries[0].name)
                if pending['phase'] == 'BLESSED' or not counted or image.sha(entries[0]) != pending['ukiSha256']:
                    save(job, 'NEEDS_ATTENTION', errorCode='UPDATER_UNCOUNTED_CANDIDATE_HEALTH_FAILED')
                    raise
                save(job, 'ARMED', errorCode='UPDATER_CANDIDATE_HEALTH_FAILED')
                request_reboot()
                raise
            try:
                terminal = image.bless_update(ESP, STATE, DATA, transaction, pending['targetSlot'], pending['release'], receipt_path)
                return save(job, terminal['phase'])
            except BaseException:
                save(job, 'NEEDS_ATTENTION', errorCode='UPDATER_PARTIAL_BLESS_REQUIRES_REVIEW')
                raise
        if pending['phase'] in ('ARMED', 'ARM_INTENT', 'ROLLED_BACK') and boot['dotger.slot'] == pending['sourceSlot']:
            if Path('/proc/sys/kernel/random/boot_id').read_text().strip() == pending['source']['bootId']:
                return job  # armed on this source boot, not yet a fallback
            terminal = finish_rollback(pending)
            return save(job, terminal['phase'])
        return save(job, 'NEEDS_ATTENTION', errorCode='UPDATER_INTERRUPTED_PRE_ARM_REQUIRES_REVIEW')


def queue_reconcile():
    initialize()
    with store.lock():
        require(job_path().exists(), 'UPDATER_NO_TRANSACTION')
        job = store.read(job_path())
        if job['phase'] not in TERMINAL:
            spawn_worker(job['transactionId'], 'recover')
        return job


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('run', 'recover', 'boot', 'plan'))
    parser.add_argument('transaction', nargs='?')
    args = parser.parse_args()
    if args.operation == 'plan':
        run_plan(args.transaction)
    elif args.operation == 'run':
        run(args.transaction)
    else:
        recover(args.transaction)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        import json
        from datetime import datetime, timezone
        code = str(error) if isinstance(error, ValueError) and re.fullmatch('[A-Z][A-Z0-9_]{0,79}', str(error)) else 'UPDATER_WORKER_FAILED'
        print(json.dumps({'timestamp': datetime.now(timezone.utc).isoformat(), 'level': 'error',
                          'service': 'dotger-updater', 'operation': 'update.worker', 'errorCode': code,
                          'errorType': type(error).__name__}), file=sys.stderr, flush=True)
        raise SystemExit(1) from None
