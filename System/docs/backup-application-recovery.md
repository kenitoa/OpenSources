# Registered application recovery

The management SQLite archive remains unchanged. `dotger-backup application-*`
adds a separate, Linux root operator for explicitly registered application sets.
It supports PostgreSQL logical custom dumps, MySQL 8 logical dumps and stopped
local named-volume files. Unsupported workloads fail closed. Installing this
code does not establish physical-device, real database-image, NAS/S3 account,
power-loss or production RPO/RTO acceptance.

## Reviewing a set in the web console

Load registered profiles to filter the current set and job list. Each set displays the original data freeze time, the combined encrypted component size, the recorded independent copy check and the isolated restore duration when available. The component size excludes the catalog and manifest. A changed profile, set ID or review digest invalidates the owner's service activation approval. Service activation still validates the registered business checks and the target containers before stopping the live generation.

Only a verified backup or a verified independent import can start an isolated restore. A repeated request cannot overwrite the existing restore evidence, approval digest or active generation. If restore needs attention, examine the durable job and isolated resources before intervention. The service rejects stale activation approvals before queueing new work and checks the digest again during activation.

Status keeps up to 32 jobs, giving queued, running and unresolved jobs priority. It retains up to 16 recent sets across all profiles within the existing response byte budget. The console indicates truncated history. The local operator ledger remains authoritative. The daemon reserves space in the 10,000-entry history limit for reconciliation and atomic writes. It rejects new jobs when the threshold is reached and never silently prunes earlier job files.

## Supported contract

Register every source service and every named volume in the set. Source
containers must have `io.dotger.managed=true` and the exact project label. The
operator checks the pinned image digest against the actual image ID, image or
registered command, complete environment, volume/secret mount membership, local
volume identity and production network membership. Bind mounts are limited to
registered read-only secret files. Source restart policies are `no` or
`unless-stopped`; `always`, auto-remove, privileged and host-network sources are
rejected. Non-database services need a direct executable health command and must
exit with code zero after the bounded Docker stop request.

Named volumes must also carry `io.dotger.managed=true` and the exact project
label, use the local driver and scope without driver options, and resolve below
the registered Docker data root. Their mount root must be a root-owned directory
without group/other write access. Trusted ancestors must also be root-owned
directories without symbolic links; writable ancestors require the sticky bit.
The sticky exception does not apply to the mount root itself.
An image that changes the mount root itself to its database UID does not meet
this contract. Keep the mount root owned by root and configure the database to
use a child directory: for example, mount `/var/lib/postgresql/data` with
`PGDATA=/var/lib/postgresql/data/pgdata`, or mount `/var/lib/mysql` with
`mysqld --datadir=/var/lib/mysql/data --event-scheduler=OFF`. Register that exact
environment or command so restoration preserves the same layout. This is a
profile compatibility requirement, not authorization to chown or migrate an
existing database. Test the pinned image's CPU ABI, bootstrap, actual ownership and
representative permissions before adopting the profile. Current native drill
results are recorded separately in [operations readiness](operations-readiness.md).

Database profiles accept an optional `readiness` policy. Omitted or `"query"`
preserves the socket `SELECT 1` policy, requiring exactly `1\n`. A MySQL image
that uses a temporary socket-only bootstrap server should explicitly register
`"readiness": "mysql-network"`. This policy runs
`SELECT 1, @@GLOBAL.skip_networking` and requires exactly `1\t0\n`; bootstrap
`1\t1\n`, extra rows, malformed output and expired query deadlines fail closed.
It does not publish a database port or establish remote network reachability.
PostgreSQL rejects the MySQL-specific policy. The field is part of the profile
digest; changing it requires reviewing the newly registered profile and its
bound operations rather than modifying an existing job. This source change is
not included in the existing R2 ISO. Native MySQL backup/restore acceptance for
the new binary remains unverified. Bootstrap completion and representative
application checks remain a profile acceptance requirement. A failed import or
witness check is not reported as a successful restore.

Recovery uses Docker's explicit stop operation and confirms stopped state; the
allowed `unless-stopped` policy preserves that manual stop across daemon restarts.
All isolated and newly promoted containers start with restart policy `no`.
Promoted containers receive `unless-stopped` only after the entire original
generation is stopped and target health/business checks succeed. This ordering
prevents a daemon restart from automatically starting both generations during
an interrupted activation; the durable job barrier still requires review of an
unknown activation outcome before runtime mutations resume.

Database ports must not be published. The production network can contain only
registered source services. After all business writers exit cleanly, the
operator refuses other database client sessions, PostgreSQL subscriptions,
recovery servers and preload/cron adapters, and MySQL replication or enabled
event scheduling. It checks these conditions before and after each dump. MySQL
base tables must be InnoDB. External root processes deliberately bypassing the
registered Docker boundary remain an administrator trust boundary. Workloads
with external writers, separate hosts, queue workers outside the set, cron
extensions, custom storage drivers or other databases need a separately reviewed
adapter; they are not labelled consistent by this adapter.

PostgreSQL uses `pg_dump --format=custom --no-owner --no-privileges` and
`pg_restore --clean --if-exists --no-owner --no-privileges --exit-on-error` in the
registered image. Ownership and ACL are provided by the registered bootstrap
identity policy, rather than replaying cluster-wide roles/grants from production.
MySQL uses the image's `mysqldump`/`mysql`, socket authentication and a registered
defaults file. Global users, roles and server configuration are bootstrap
responsibilities. Applications requiring additional roles, database-level
settings, external blobs or extensions must include and verify that provisioning
before adopting this profile. MariaDB tool compatibility is not assumed.

Database tools run through typed Docker exec HTTP requests and a non-TTY
multiplexed stream, with stdin for restoration. No host shell is used. PostgreSQL
credentials use `PGPASSFILE`; MySQL uses `--defaults-extra-file` as its first
option. Credentials are not passed as command-line values, inherited environment
secrets or logged stderr. Read-only validation queries are administrator-registered
SELECT statements with bounded output; only their result digests enter the
encrypted manifest.

## Prepare a profile

Create private, root-owned repository, independent-copy and job-state directories
outside Docker data and the recovery identity. Use the existing `volume-keygen`
to create an age identity, then retain an independent private copy. The identity
must be mode 0600, and configuration files must be root-owned private regular
files. Registered secret files permit root ownership with at most group-read
access for an explicitly provisioned container group; other access is rejected.
GNU tar must be a root-owned executable with its actual SHA-256 registered.

An application profile contains:

- `id`, `name`, exact 32-hex `projectId`;
- absolute `socket`, `repositoryDir`, optional `offsiteDirectory`,
  `identityFile`, `dockerDataRoot`, `tarBinary`, and `tarSha256`;
- public `recipient`, registered `composeRevision` SHA-256 and positive
  `dataEpoch`; the revision is an administrator declaration, not a claim that a
  Compose YAML file was fetched or reconstructed;
- `productionNetwork`, `timeoutSeconds` (30..21600), and
  `maxComponentBytes` (1 MiB..1 TiB), plus filesystem quotas/reserve capacity;
- `volumes`: unique `{id, source, kind}`, where kind is `database` or `files`;
- `secrets`: `{id, file}` references containing no secret values;
- `services`: `{id, sourceContainer, image, environment, command,
  healthCommand, mounts, secrets, ports, database, memoryBytes, nanoCpus}`.

`sourceContainer` is the exact 64-hex Docker ID. `image` is a complete
`registry/repository@sha256:...` reference. Mounts use
`{volumeId,destination,readOnly}` and secret mounts use
`{secretId,destination}` under `/run/secrets/`. Ports use
`{containerPort:"8080/tcp",hostIp:"127.0.0.1",hostPort:"8080"}` and are attached
only during reviewed activation. Secret environment settings must use registered
`*_FILE` mounts. A database definition is
`{kind:"postgresql"|"mysql",database,username,credentialFile,checks:[{id,query}]}`.
At least one deterministic business check is required per database, such as a
row count plus an ordered business checksum appropriate to that application.
Schema restoration alone is not its business acceptance test.

The root server registry is `{ "stateDir": <private job directory>, "profiles":
[<application profile>, ...] }`, with up to 32 nonoverlapping profiles. The state
directory must not overlap a repository, Docker data or a recovery key. A single
profile file is used for explicit CLI operations. Configuration accepts neither
unknown nor duplicate JSON fields. Do not commit production profiles or keys.

## Backup, independent copy and restore

```sh
dotger-backup application-create --config /etc/dotger/my-application.json
dotger-backup application-verify --config /etc/dotger/my-application.json --set-id <32hex>
dotger-backup application-restore --config /etc/dotger/my-application.json --set-id <32hex>
dotger-backup application-status --config /etc/dotger/my-application.json --set-id <32hex>
dotger-backup application-activate --config /etc/dotger/my-application.json --set-id <32hex> --review-digest <verified-digest>
```

Explicit mutating CLI commands require an already drained maintenance gate.
They never adopt, resume or erase another operator's gate. The RPC service owns
its own durable enter/drain/resume transaction, so a web request does not require
the owner to execute the CLI gate sequence first.

Backup stops business writers, takes logical dumps and business witnesses, then
requires clean database shutdown before taking file volumes. All source services
are restarted and checked even when backup fails. Each component streams through
age into an exclusive file; there is no complete plaintext dump staging file.
The encrypted manifest binds all members, images, registered Compose revision,
DATA epoch, secret reference IDs and frozen timestamp. Raw database storage is
not copied while the database is running.

Age recipient encryption alone does not authenticate the publisher. A final
`catalog.json` binds the manifest ciphertext SHA-256, length, set/profile IDs and
plan digest using HMAC-SHA256. Its key is derived with HKDF-SHA256 from the private
age identity and the separate `dotger-application-catalog-authentication-v1`
context. A party holding only the public recipient cannot publish a valid
replacement catalog. The catalog is fsynced last. Verification authenticates this
catalog before trusting the encrypted manifest or any component. Protect and
independently preserve the private identity; losing it prevents both decryption
and provenance verification.

An optional `offsiteDirectory` copies immutable encrypted members and the final
catalog to a separately configured filesystem location, fsyncs them and reads
back every file to compare full length/SHA-256. No remote prune or delete occurs.
A mounted NAS can supply this location, but filesystem readback does not prove
physical independence, provider authentication, WORM or object-lock acceptance.
To recover after repository loss, configure a new empty private repository with
the same profile/identity and run:

```sh
dotger-backup application-import --config /etc/dotger/replacement-application.json --set-id <32hex>
```

Import uses only the registered independent-copy location. It validates the MAC,
all ciphertext, scope and component membership before any application restore.

Restore creates entirely new named volumes, refuses existing targets and starts
fresh pinned containers on a new Docker `Internal=true` network with no published
ports. It imports each database through stdin, validates every business witness,
then checks application health. The evidence records backup age and elapsed
restore milliseconds. These are measured drill observations, not a guaranteed
production RPO/RTO or measured business data-loss figure.

Successful restore returns `restore_ready_for_owner_review` and `reviewDigest`.
Activation checks the exact digest, freezes isolated writers, rechecks every
business witness and cleanly stops the isolated databases before stopping the
old production generation. It then creates the production generation using the
restored volumes and registered network/ports. Database business checks and
service health are checked again. Failure stops the new generation before
restarting the original generation. If that exclusion or original restart cannot
be established, maintenance remains closed and state is
`activation_needs_attention`. Existing source volumes and failed targets are
preserved. A verified rollback is `activation_rolled_back`, not successful
activation. Changing application data while the owner reviews a restore
invalidates activation.

## Web broker and deployment

The optional `dotger-application-recovery.service` runs
`application-serve --config /etc/dotger/application-recovery.json`. Provision that
root-owned registry and the declared directories/secrets for the actual device;
the unit's condition leaves unconfigured installations disabled. On immutable
images this private registry must be provisioned by the operator's image/install
configuration process, never by a web-supplied path. Enable the service only
after reviewing the registered application contract and recovery key custody.

The only listener is `/run/dotger-recovery/control.sock`, mode 0660, root and
group 991. Linux peer credentials must identify UID 991, the deployed
`dotger-control` identity. The unprivileged control API remains responsible for
session/role, CSRF and owner activation review. The worker does not gain the
Docker socket. The optional unit uses `Type=notify`: it sends `READY=1` only
after interrupted durable jobs have restored the admission barrier and the
protected socket has its final owner/mode. Control/worker/hostd require and
follow this unit, so a configured recovery service failure blocks them;
an absent registry skips the optional unit. Startup has a bounded300-second
deadline. Its pre-start updater guard also blocks DATA write probes during an
interrupted pre-arm OS update.

Each newline-delimited RPC request is at most 64 KiB:
`{schemaVersion:1,requestId:<32hex>,operation,parameters:{...}}`. Supported
operations are `profiles`/`status` with empty parameters, `create` with
`{profileId}`, `verify`/`restore` with `{setId}`, and `activate` with
`{setId,reviewDigest}`. Responses use `{data,error,meta:{requestId}}`. Mutations
return a fsynced queued job immediately; clients poll status. Reusing a request
ID with different input is rejected. The status response includes at most 16
recent sets and 32 jobs and signals truncation. Interrupted queued/running jobs
become `needs_attention`; operations are not blindly replayed.

The RPC operator holds both the shared system maintenance operation lock and
the exclusive admission lease for its entire mutation, including exact resume.
It preserves foreign transactions. An uncertain runtime outcome, stale lock,
drain timeout or result-persistence failure leaves admission closed for review.

## Resolve a reviewed job without replay

Stop the recovery service after checking that no operation is active. The
permanent `.service.lock` prevents a local reviewer from racing the running
daemon. Preserve any stale operation lock and diagnose its originating process
and Docker state before considering manual recovery; this tool never breaks it.

```sh
dotger-backup application-job-review --config /etc/dotger/application-recovery.json --job-id <32hex>
dotger-backup application-job-reconcile --config /etc/dotger/application-recovery.json --job-id <32hex> --evidence-digest <digest-from-review> --outcome failed --reason-digest <sha256-of-retained-review>
```

The command compares the exact job/evidence digest and appends a separate
reconciliation record before changing its terminal state. Failed-outcome
reconciliation requires the original production generation's identity and health
and excludes new production peers. Successful create/restore/activation requires
the actual output bound to that job's operation ID; backup authentication,
container identity, business witnesses and health are rechecked as applicable.
Unknown writes are not replayed, archive/volume targets are not deleted, and
another maintenance transaction cannot be resumed. A stale review or unresolved
generation is refused. Restart the service after the recorded reconciliation.

## Verification boundary

`node scripts/run-go.mjs test -count=1 ./internal/backup ./apps/backup` includes
Engine HTTP upgrade/exec stream fixtures, encrypted set independent-copy import,
new-target restore, owner digest activation, changed business data rejection,
unclean shutdown/external writer rejection, public-recipient catalog forgery
rejection and activation rollback. Root Linux fixtures use disposable temporary
paths for maintenance drain/cancellation, persistent unknown-job quarantine and
operator CAS reconciliation. These protocol fixtures do not run real
PostgreSQL/MySQL binaries. Real pinned database images and representative
application permissions/data, service traffic switching and failure injection
must be accepted separately on the intended host before an operational-ready
claim.
