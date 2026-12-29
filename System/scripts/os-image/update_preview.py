#!/usr/bin/env python3
"""Read-only authenticated release/held-device preview. Candidate, not deployed.

Import is inert. Only preview(release) starts explicit host observation. Serialized
snapshots are review data, never write authority or a live observation provider.
No CLI, journal mutation, maintenance change, RAUC context/submit or arm exists.
"""
from contextlib import contextmanager
import hashlib
import json
import math
import time

import update_binding as binding

live = binding.live
require = live.image.require
FORMAT = "dotger-readonly-update-preview-v1"
PROFILE = "READ_ONLY_RELEASE_AND_TARGET_OBSERVATION_NO_WRITE_AUTHORITY"
_AUTHORITY = object()
_DISABLED = frozenset(("executionEnabled", "writeAuthorityIssued", "raucContextIssued",
                       "bundleAdmission", "submitAllowed", "armAllowed"))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _pair(plan, snapshot):
    """Check relationships only; plain dictionaries confer no live authority."""
    live.validate_plan(plan)
    binding.validate_snapshot(snapshot)
    require(canonical(plan["source"]) == canonical(snapshot["source"]), "PREVIEW_SOURCE_CHANGED")
    parts = {part["name"]: part for part in snapshot["geometry"]["partitions"]}
    source_slot = plan["source"]["slot"]
    target_slot = "B" if source_slot == "A" else "A"
    require(plan["target"]["slot"] == target_slot, "PREVIEW_OPPOSITE_TARGET_REQUIRED")
    disk, active, target = (snapshot[key] for key in ("disk", "active", "target"))
    require(disk["partition"] == 0 and disk["parentKname"] is None
            and disk["startBytes"] == 0 and disk["sizeBytes"] == snapshot["geometry"]["deviceBytes"]
            and not disk["readOnly"] and not disk["holders"] and not disk["slaves"],
            "PREVIEW_DIRECT_PARENT_REQUIRED")
    for node, slot in ((active, source_slot), (target, target_slot)):
        part = parts["OS_" + slot]
        require((node["partition"], node["startBytes"], node["sizeBytes"], node["parentKname"])
                == (part["number"], part["startBytes"], part["lengthBytes"], disk["kname"])
                and node["sizeBytes"] == live.image.OS_BYTES, "PREVIEW_OS_REGION_CHANGED")
    identities = {(node["major"], node["minor"]) for node in (disk, active, target, snapshot["rootMapper"])}
    require(len(identities) == 4 and not target["readOnly"] and not target["holders"]
            and not target["slaves"], "PREVIEW_TARGET_IN_USE_OR_COLLIDING")


def validate_snapshot(value):
    """Validate a review document's claims, without observing or authorizing IO."""
    fields = {"schemaVersion", "format", "profile", "observedAt", "plan", "binding",
              "readOnlyTargetObservationVerified", "previewSha256"} | _DISABLED
    require(type(value) is dict and set(value) == fields and type(value["schemaVersion"]) is int
            and value["schemaVersion"] == 1 and value["format"] == FORMAT and value["profile"] == PROFILE
            and value["readOnlyTargetObservationVerified"] is True
            and all(value[key] is False for key in _DISABLED), "PREVIEW_SNAPSHOT_SCHEMA")
    _pair(value["plan"], value["binding"])
    observed = value["observedAt"]
    require(type(observed) is int and value["plan"]["createdAt"] <= observed < value["plan"]["expiresAt"],
            "PREVIEW_OBSERVED_TIME_REQUIRED")
    supplied = live.digest(value["previewSha256"])
    require(supplied == hashlib.sha256(canonical({key: item for key, item in value.items()
                                                if key != "previewSha256"})).hexdigest(), "PREVIEW_HASH_MISMATCH")
    return value


def _clock(value):
    require(type(value) in (int, float) and math.isfinite(value), "PREVIEW_CLOCK_REQUIRED")
    return value


class HeldPreview:
    """Snapshot remains readable after close; live revalidation never does."""
    def __init__(self, observed_plan, observed_binding, authority, started):
        require(authority is _AUTHORITY, "PREVIEW_INTERNAL_OBSERVATION_REQUIRED")
        require(type(observed_plan) is live.ObservedPlan and observed_plan._authority is live._AUTHORITY,
                "PREVIEW_ACTUAL_PLAN_REQUIRED")
        require(type(observed_binding) is binding.BindingObservation, "PREVIEW_HELD_BINDING_REQUIRED")
        # Copy canonical bytes immediately: ObservedPlan's nested dict is mutable.
        self._plan_raw = canonical(observed_plan.value)
        plan = json.loads(self._plan_raw)
        live.validate_plan(plan)
        self._started_wall = self._last_wall = _clock(started[0])
        self._started_mono = self._last_mono = _clock(started[1])
        self._remaining = plan["expiresAt"] - self._started_wall
        self._binding = observed_binding
        self._closed = False
        self._fresh(plan)
        snapshot = observed_binding.as_dict()
        _pair(plan, snapshot)
        value = {"schemaVersion": 1, "format": FORMAT, "profile": PROFILE,
                 "observedAt": int(self._last_wall), "plan": plan, "binding": snapshot,
                 "readOnlyTargetObservationVerified": True, **dict.fromkeys(_DISABLED, False)}
        value["previewSha256"] = hashlib.sha256(canonical(value)).hexdigest()
        validate_snapshot(value)
        self._raw = canonical(value)
        self._binding_raw = canonical(snapshot)

    def _fresh(self, plan):
        wall, mono = _clock(time.time()), _clock(time.monotonic())
        require(wall >= self._last_wall and mono >= self._last_mono, "PREVIEW_CLOCK_MOVED_BACKWARDS")
        require(plan["createdAt"] <= wall < plan["expiresAt"]
                and 0 <= mono - self._started_mono < self._remaining, "PREVIEW_EXPIRED")
        self._last_wall, self._last_mono = wall, mono

    def as_dict(self):
        return json.loads(self._raw)

    def revalidate(self):
        require(not self._closed and self._binding is not None, "PREVIEW_OBSERVATION_CLOSED")
        plan = json.loads(self._plan_raw)
        self._fresh(plan)
        current = self._binding.revalidate()
        require(canonical(current) == self._binding_raw, "PREVIEW_BINDING_CHANGED")
        _pair(plan, current)
        self._fresh(plan)
        return self.as_dict()

    def _close(self):
        self._closed = True
        self._binding = None


@contextmanager
def preview(release):
    """Verify release once, bind while O_RDONLY descriptors are held, then close.

    No caller-supplied plan, snapshot, path or provider is accepted. The object
    returned here has read-only revalidation capability, never write authority.
    Target payload verification is a point-in-time admission, not a held payload
    lease or permission to consume mutable paths in a later installation.
    """
    live.image.name(release)
    observed_plan = live.plan(release)
    require(type(observed_plan) is live.ObservedPlan and observed_plan._authority is live._AUTHORITY,
            "PREVIEW_ACTUAL_PLAN_REQUIRED")
    # Reject stale/bad authenticated plans before even the read-only collector.
    live.validate_plan(observed_plan.value)
    require(observed_plan.value["target"]["release"] == release, "PREVIEW_REQUESTED_RELEASE_CHANGED")
    now = _clock(time.time())
    require(observed_plan.value["createdAt"] <= now < observed_plan.value["expiresAt"], "PREVIEW_EXPIRED")
    started = now, _clock(time.monotonic())
    with binding.collect_binding() as observed_binding:
        result = HeldPreview(observed_plan, observed_binding, _AUTHORITY, started)
        try:
            result.revalidate()
            yield result
        finally:
            result._close()
