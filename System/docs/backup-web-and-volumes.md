# Backup web operations, remote copies and offline named volumes

The separate [registered application recovery operator](backup-application-recovery.md)
now provides typed PostgreSQL/MySQL logical dumps, multi-component sets,
independent filesystem copies, isolated service restore and owner-reviewed
activation. The management jobs and offline-volume commands documented below
retain their original scope; provider and physical acceptance remain separate.

The Backup and Restore page now submits encrypted durable jobs, displays final evidence and edits versioned policies. A separate Linux root CLI exports stopped local named volumes and restores into separately prepared empty volumes. Management archives and volume archives have different formats and scope. A file roundtrip does not establish application-level consistency or production RPO/RTO.

## Register management storage

Pass the same private JSON registry through `DOTGER_BACKUP_CONFIG` or `--backup-config` on control and worker. Prepare the repository and independently retained key using `keygen` and `init`. Directories must be absolute, private and owned by the correct service identity.

```json
{
  "repositories": [{
    "id": "management",
    "name": "Management snapshots",
    "config": {
      "sourceDataDir": "/data/system",
      "repositoryDir": "/data/backup-repository",
      "keyFile": "/data/backup-identity/recovery.key",
      "keep": 14,
      "maxDatabaseBytes": 67108864
    },
    "restoreRoot": "/data/detached-restores"
  }]
}
```

Up to 32 repositories may be registered. The response exposes ID, label, scope and remote capability; paths, executable names and credentials never come from web input. Source, repository, restore and encryption-key locations must not overlap. Protect the registry's parent directory with 0700 or stricter.

| API | Effect |
|---|---|
| `GET /api/v1/backup-repositories` | owner/admin; registered capabilities |
| `GET /api/v1/backup-repositories/{id}/archives` | owner/admin; inventory explicitly marked not verified |
| `GET /api/v1/backup-policies` | owner/admin; durable settings |
| `PUT /api/v1/backup-policies/{id}` | owner/admin + CSRF; versioned policy |
| `GET /api/v1/backups?limit=100&offset=0` | owner/admin; paginated evidence and live job states |
| `GET /api/v1/backup-repositories/{id}/runs?limit=100&offset=0` | owner/admin, paginated evidence for one registered repository |
| `POST /api/v1/backups` | owner/admin + CSRF + idempotency; create/verify/upload |
| same route, `action=restore` | owner only + reviewed=true; generated detached destination |
| `POST /api/v1/backups/{job}/reconciliations` | owner + CSRF + review; inspect durable output without replaying create/restore |

Policy input is `enabled`, `intervalSeconds`, `keep`, `expectedVersion`. A stale version returns 409. Interval is 60..2678400 seconds; keep is 1..1000 authenticated local copies. The web page requires retention-deletion review. Additive migration `0003_backup.sql` stores policy and evidence; original migrations are unchanged.

### Reviewing backups in the web console

Choose a repository to inspect its own last 100 jobs. A busy repository can no longer hide an unresolved job in another repository by filling the global history. The file count and total size come from the current directory listing. The snapshot time is the creation time in the newest previously verified manifest whose filename is still listed. A same-name file can change. Run verification again before relying on a copy. Remote readback and detached restore show independent completion times and can refer to other snapshots. Missing history does not establish that no other copy exists.

The archive picker shows up to 100 matching names. Search by name to find an older copy. If the selected file's size or modification time changes on refresh, the owner must review the target again. The server still authenticates the archive, checks schema and SQLite integrity and writes exclusively to a new destination. The web button sends the visible retention policy's `expectedVersion` on manual creation, using 0 when no policy exists. A changed version returns 409 before creating a new job. Older clients can omit this field. Repeating an accepted idempotency key with the same body still retrieves the accepted job.

The standalone scheduler and managed worker verify published bytes and SQLite integrity before retention. Both inventory and retention stop when the directory has more than 5,000 entries. An interrupted snapshot with a matching job ID is left intact. Clock skew that would prune the newly verified copy stops automatic retention for operator review. Existing encrypted archives keep their format. The remote upload stages ciphertext in bounded chunks and releases that temporary file before downloading the readback.

The worker consumes due policy time and queues one backup in one transaction, then schedules from the current UTC time. It does not replay every missed interval. Use this scheduler or the old CLI/systemd timer, never both. Policy, queue and worker execution share runtime-maintenance admission. Each repository has one queued/running/unresolved operation. The web execution budget is four minutes under the existing five-minute lease; slower jobs need a planned CLI window until long-running renewable leases are implemented.

Each web create binds manifest ID to job ID. Reconciliation verifies the actual archive identity, or the generated detached restore marker and SQLite state; an unrelated old copy cannot resolve a new unknown job. A reason digest and owner are audited. Stale worker fences cannot overwrite reconciliation. Legacy archives lacking operation binding cannot resolve an unknown create automatically. Failure is not an automatic retry or a reason to delete a journal.

Detached restore revokes saved sessions and pairing, quarantines queued/running work, disables restored backup schedules and retains `RESTORE_REVIEW_REQUIRED.json`. Neither API nor worker activates the recovered source or changes its service configuration. Existing control/worker startup guards reject review and incomplete markers.

For an unknown restore outcome, reconciliation compares the full authenticated manifest, the saved vault key digest and the restored schema. It refuses a successful outcome if a live session, pairing record, automatic schedule, queued job or running job is found in the detached database. The original service and archive remain unchanged.

## Automatic encrypted remote copy and independent import

An optional repository `remote` object has `rcloneBinary`, actual `binarySha256`, private `configFile` and a registered `destination` such as `offsite:dotger-backups`. Pin the installed executable. The provider-specific rclone config contains credentials; web input cannot alter it or add flags. The process receives fixed argv and a minimal environment, without a shell, inherited home config or secrets in argv.

Automatic jobs execute create → SQLite/authentication verification → immutable ciphertext upload → full download into a fresh private verification directory → length/SHA-256 comparison → local retention. A remote failure preserves old local copies. The authenticated repository ID namespaces destination objects. Manual `upload` is also exposed. No remote prune, sync-with-delete, bucket deletion or credential discovery is performed. The rclone immutable flag is not provider WORM, Object Lock, account isolation or an offsite restore claim.

Standalone transfer is `dotger-backup upload --config <management.json> --remote-config <remote.json> --archive <name>`. If only recovered ciphertext and a separately preserved key survive, use `import --config <recovery.json> --archive-file <absolute ciphertext>` with an **empty** private repository. Import authenticates contents and SQLite/schema, preserves the original repository ID and publishes its marker after the ciphertext. Then verify and restore to a new directory. Source DB and source directory need not survive. Partial imports remain unavailable for diagnosis; no automatic cleanup resets them.

## Linux offline named volumes

Commands are `volume-keygen`, `volume-prepare`, `volume-export`, `volume-verify`, `volume-restore`. They are explicit operator operations. The web worker has no Docker socket and does not automatically stop every workload to perform volume backups.

Root configuration includes exact `volume`, 32-hex `projectId`, `dockerDataRoot`, `socket`, `receiptFile`, separate `targetReceiptFile`, private `archiveDir`, trusted GNU `tarBinary` and actual `tarSha256`, dedicated age `recipient`/`identityFile`, and `maxBytes` (1 MiB..1 TiB). Recovery keys, archive paths and Docker data must be separate. Size bounds do not substitute for a filesystem quota, IO budget or reserve-space policy.

`volume-keygen --key-file <new identity>` prints only the public X25519 recipient and never overwrites an identity. Independently retain the recovery identity. Large archives stream through upstream age 1.3.2 (BSD-3-Clause), pinned in Go modules; management AES-GCM JSON is not expanded to multi-gigabyte volumes. No plaintext full-volume staging file is created.

While Docker is live, explicitly create a new empty target volume, then prepare source and target receipts separately. Prepare reads the real local Docker API, accepts managed/project-owned driver=local/scope=local volumes without driver options, verifies the exact mount path and records `_data` device/inode. NFS options, plugins, bind paths and adopted external volumes are rejected. Removing/recreating the volume invalidates its receipt.

Before offline work, enter the shared root maintenance gate, drain/stop management services, stop containers and stop Docker/socket/containerd. Runtime-mask all three units for the maintenance window. Export/restore hold `maintenance.Exclusive`, require root-owned masks, reject every live dockerd/containerd/shim/runc and reject an accepting Docker socket. A refused stale socket may remain. Live-restore containers are therefore not mistaken for a stopped application. Root commands deliberately bypassing this boundary remain the administrator's responsibility. The adapter never stops, masks, unmasks or starts a service itself.

After exclusive admission, receipts are checked again. GNU tar streams numeric ownership, modes, ACL, xattrs, safe relative links and hardlinks into age. The complete archive is authenticated and structurally validated before no-replace publication. The archive contains an encrypted manifest specifying `stopped-consistent`; it does not claim an online application snapshot.

The supported profile rejects traversal/absolute paths, duplicate members, children beneath symlinks, parent-traversing symlink targets, external hardlinks, device/FIFO entries, setuid/setgid, privileged security metadata and sparse formats. Unsupported objects fail the backup; they are not silently omitted as a success. Ordinary user xattrs and links are tested. Not every Linux filesystem object is supported.

Restore requires the separately prepared, still-empty target and refuses the source. It authenticates the whole archive before writing, fsyncs `RESTORE_INCOMPLETE`, extracts with no replacement of old files, verifies again, writes `.dotger-volume-review.json`, calls syncfs and removes the incomplete marker after durable review evidence. Failure preserves the target for diagnosis; use a new target rather than erase its marker. The source stays unchanged. Review application behavior, compatible image/config revision and DATA epoch before any traffic switch. No restored application is automatically started.

After all offline operations, resume the exact maintenance transaction, remove only masks created for this window and start necessary services. Pre-existing masks must be preserved. Keep restore review markers and evidence. Do not treat OS rollback as application-data rollback.

## Verification and limits

Tests cover real WAL snapshots, independent archive import, restored-policy disabling, CAS, scheduler consumption, role/CSRF checks, job idempotency, atomic fenced result/evidence, unknown-outcome reconciliation, archive escapes, unsafe link graphs, key preservation and truncated authenticated streams. The opt-in Linux test `DOTGER_TEST_OFFLINE_VOLUME=1 ... -run TestOfflineVolumeGNUtarAgeOwnershipXattrsAndNewTarget` exercises actual GNU tar, age, numeric UID/GID, modes, user xattrs and links in disposable paths. Real Docker prepare/export/new-target evidence is kept under `artifacts/evidence/phase3`.

Provider S3/NAS authentication, WORM/remote retention, network-resume, PostgreSQL/MySQL application adapters, live quiescence automation, incremental/deduplicated engines, monthly retention tiers, physical power-loss, fleet backup and production RPO/RTO remain separate acceptance work. Linux fixture success is not physical-disk, application or remote-account acceptance.

Primary references checked 2026-10-18: [rclone copyto](https://rclone.org/commands/rclone_copyto/), [age 1.3.2](https://pkg.go.dev/filippo.io/age@v1.3.2), [age license](https://github.com/FiloSottile/age/blob/v1.3.2/LICENSE), [packaged GNU tar manual](https://manpages.debian.org/trixie/tar/tar.1.en.html). Source notes are in `ResearchData/OS_Research/sources/backup-restore`.
