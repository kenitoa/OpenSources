"""Block runtime startup after an interrupted pre-arm update.

No pending transaction is the legacy behavior. Counted candidate/fallback boots
still require the existing immutable boot policy and dual DATA gate afterwards.
"""
from pathlib import Path
import re

import health
import update_store as store

PENDING = Path('/os-state/pending-update.json')


def validate(pending, boot):
    store.require(type(pending) is dict, 'UPDATER_BOOT_PENDING_INVALID')
    store.identifier(pending.get('transactionId'), 'update')
    phase = pending.get('phase')
    store.require(phase in ('ARMED', 'ARM_INTENT', 'BLESSED', 'ROLLED_BACK'), 'UPDATER_PREARM_INTERRUPTION_BOOT_BLOCKED')
    source = pending.get('source')
    store.require(type(source) is dict and source.get('slot') in ('A', 'B')
                  and pending.get('sourceSlot') == source['slot']
                  and pending.get('targetSlot') == ('B' if source['slot'] == 'A' else 'A'), 'UPDATER_BOOT_PAIR_INVALID')
    source_boot = boot.get('dotger.slot') == source['slot'] and boot.get('dotger.roothash') == source.get('rootHash')
    target_boot = boot.get('dotger.slot') == pending['targetSlot'] and boot.get('dotger.roothash') == pending.get('rootHash')
    store.require(source_boot or target_boot, 'UPDATER_BOOT_ROOT_OUTSIDE_TRANSACTION')
    store.require(phase != 'ROLLED_BACK' or source_boot, 'UPDATER_ROLLBACK_SOURCE_BOOT_REQUIRED')
    store.require(phase != 'BLESSED' or target_boot, 'UPDATER_BLESSED_TARGET_BOOT_REQUIRED')
    return True


def check():
    store.root()
    if not PENDING.exists() and not PENDING.is_symlink():
        return True
    return validate(store.read(PENDING), health.commandline())


if __name__ == '__main__':
    try:
        check()
    except Exception:
        raise SystemExit('UPDATER_PENDING_BOOT_REQUIRES_REVIEW') from None
