# Command-bound fleet Compose deployments

Fleet deployment reuses the existing local Compose revision queue, worker and
restricted host broker. The manager sends a signed artifact identity; it does
not send Compose source, environment values, registry credentials, file paths,
Docker API paths or commands. Acknowledging the handoff is not deployment success.

## Provision the artifact on each intended device

Prepare an artifact JSON object with:

- `projectId`: an existing local project ID;
- `expectedSequence`: the exact current local Compose sequence, or zero for the
  first revision;
- `expectedSourceDefinitionSha256`: the current canonical definition SHA-256, or
  the empty string for sequence zero;
- `definition`: the supported Compose JSON model.

Every service image must have an immutable `@sha256:` reference. This initial
fleet artifact profile rejects environment and command overrides. Applications
requiring local credentials must use a separately provisioned image/volume
contract; do not put credentials into this public catalog or central command.
The profile supports the existing bounded services, named volumes, ports,
dependencies and resource limits. Registry authentication remains on the host.

Use the packaged, read-only validator to obtain the actual catalog key:

```sh
dotger-fleet --compose-artifact-digest /absolute/path/to/artifact.json
```

Its artifact digest binds the project, expected sequence, expected source hash
and canonical target definition. Whitespace differences in the input definition
are normalized by the existing Compose parser. Secret-bearing overrides, floating
image tags, unknown fields and duplicate JSON keys are rejected.

Provision a root-owned public catalog, for example under `/etc/dotger/`, with:

```text
schemaVersion: 1
deviceId: exact enrolled device ID
generation: exact enrolled generation
managerCertificateFile: absolute root-owned public manager authority certificate
managerCertificateSha256: SHA-256 of that certificate's DER bytes
proofDirectory: /data/system/fleet-deployment-evidence
proofCommandLimit: 4096
actors: { managerActorId: localActorId }
artifacts: { artifactSha256: the validated artifact object }
```

The catalog is JSON. It and the public certificate must be regular root-owned
files with no group/other writes, one hard link and trusted root-owned ancestors.
The local control service reads them; fleet-agent never opens the control DB or
vault. Prepare the proof directory as UID 991, mode 0700, inside the control
service's allowed data directory. `proofCommandLimit` defaults to 4096 and must
be between 1 and 10000. It limits retained command slots, including every legacy
digest-named record. New records are at most 32 KiB each, with two records per
command and at most one retained partial write per command. The default
new-format budget is at most 256 MiB for completed records, or 384 MiB including
the worst-case accumulation of retained interrupted writes. Legacy files may be up to 256 KiB
each and consume a slot each; retained legacy evidence therefore needs its own
capacity allowance. Reaching the budget refuses new handoffs and new proof
commands, while existing command observations remain available. Admission checks
available capacity but does not reserve a slot until the first successful health
observation. Concurrent or long-running Start requests can therefore share the
last available slot; some already accepted local deployments may subsequently
return `needs_attention` when their first proof cannot be persisted. Capacity
never grows past the file budget. Provision adequate free command slots before
admitting a batch; this release does not provide durable admission reservations.

The local endpoint is opt-in through the control application's deployment
configuration. It listens only on
`/run/dotger-fleet-deployment/control.sock`, mode 0600, and checks Linux peer
credentials for the deployed UID 991. Its systemd runtime directory must be owned
by that service identity. It exposes only typed start and observe operations.

## Authentication and admission

At command claim, the manager reads the stored initiating actor identity and
resolves its current owner/admin role from the actual control user database.
HTTP-supplied role or actor fields do not create authority. Deployment signing
is unavailable when that resolver is not configured. The manager's pinned ECDSA
authority signs a domain-separated SHA-256 authorization binding:

```text
command ID, device ID, generation, operation, artifact SHA-256,
actor ID and role, stable command request SHA-256, issued time and expiry
```

Admission expires after at most five minutes. The local control service verifies
the signature, certificate pin, device/generation, command fingerprint, catalog
membership and root-provisioned remote-to-local actor mapping. It resolves the
current local user by ID, requires owner/admin rights and checks project access.
The local DB role is checked again in the queue transaction.

Only `Store.QueueComposeBoundSource` admits this deployment. Under the existing
SQLite writer transaction, it checks both the sequence and exact source
definition hash before committing an encrypted Compose revision and durable job.
The original web `QueueCompose` API remains compatible. The fleet path cannot
bypass queue admission by directly calling `Broker.Operate`.

## Lost acknowledgments and observation

The agent records its delegating intent before Start. Local job/revision IDs are
derived from the exact command/device/generation/request fingerprint, and the
accepted idempotency key is stable. A repeated accepted Start resolves the same
commit before sequence CAS; it cannot create another revision.

If the Start acknowledgment is lost or the agent restarts, Observe performs only
a deterministic lookup of that committed tuple. An empty reference is allowed
only for this lookup. No Observe path queues Compose or starts Docker work. An
expired authorization can be used for read-only observation only after the
stored job, actor, project, revision, sequence, canonical definition and command
fingerprint all match. Missing or unknown commits require review, rather than
another handoff.

A queued/running local job is `in_progress`. Compose exit zero is insufficient.
After the job succeeds, local observation checks that:

1. The accepted revision is still the latest local sequence and definition.
2. Every intended service appears exactly once in the expected managed project.
3. Its immutable image and rendered definition SHA-256 match the artifact.
4. Its state is running and Docker reports its image-defined healthcheck as
   healthy. An image without a healthcheck cannot produce a healthy proof.
5. The latest revision is unchanged after reading runtime state.

Compose rendering adds the public `io.dotger.service` and
`io.dotger.definition-sha256` labels. The host broker exposes only these labels,
the project ID and a computed `ProjectManaged` flag for observation. Existing
per-container `Managed=false` behavior for Compose members is retained, so this
metadata does not grant individual container mutation rights. Environment,
inspect output, workload commands and credentials remain filtered.

The canonical observation proof includes the command/device/generation, artifact
and request hashes, local job/revision/sequence, target definition and healthy
member identities. For each local job reference, `initial-REFERENCE.json`
preserves the first terminal healthy proof without overwriting it. Subsequent
observations atomically replace only `latest-REFERENCE.json`, using an exclusive
fixed partial filename, file fsync, rename and directory fsync. The result is
returned as `Outcome=HEALTHY` only after this publication. It binds the current
proof SHA-256, reference ID and observation time. The tuple is rechecked against
both retained records and observation timestamps cannot move backwards.
Follow-up observations of
the same accepted command can check the rollout observation window without
restarting a deployment. Superseded definitions, unmanaged/different members or
expired health waits become review-required outcomes.

Startup performs a bounded inventory and restores the command budget. Legacy
proofs are preserved. An unknown file, incomplete partial, invalid pair or
over-budget directory fails closed and requires operator review; no automatic
cleanup deletes original evidence. To rotate a full store, stop the local
endpoint, independently preserve the old directory and its catalog, provision
a fresh UID 991/mode 0700 directory, and update the root-owned catalog's
`proofDirectory` before restarting. Preserve previous rollout evidence for its
required retention period. This is an explicit operator provisioning action,
not a remote command or automatic pruning policy.

## Verification scope

The Go suites cover manager signature and scope tampering, expired admission,
source-hash substitution at the same sequence, idempotent queueing, lost Start
ACK lookup, existing worker execution, actual health-state requirements,
device/generation/actor rejection, runtime definition membership, durable proof
publication, bounded repeated observation, budget reconstruction, interrupted
write retention and client receipt matching. Tests use disposable SQLite stores and
typed broker/Unix-stream protocol fixtures. They do not establish real Docker
Compose/image-provider acceptance, application behavior on physical devices,
WAN fleet performance or a long-duration production soak.

Commands for local verification:

```sh
node scripts/run-go.mjs vet ./internal/fleetdeploy ./internal/fleetagent ./internal/control ./internal/store ./internal/compose ./internal/hostd
node scripts/run-go.mjs test -count=1 ./internal/fleetdeploy ./internal/fleetagent ./internal/control ./internal/store ./internal/compose ./internal/hostd
```
