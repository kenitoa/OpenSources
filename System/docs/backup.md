# Management backup and detached restore

Registered PostgreSQL/MySQL application sets, isolated service recovery and
reviewed activation now have a separate root operator. See
[Registered application recovery](backup-application-recovery.md) for its exact
supported contract, provenance authentication, deployment and verification limits.

Web policies/jobs, automatic encrypted remote transfer, independent archive import and Linux offline named-volume operations are now implemented separately. See [Backup web operations and volumes](backup-web-and-volumes.md). This page describes the bounded management archive; it does not silently include application volumes.

The executable `dotger-backup` now implements local encrypted snapshots of the management SQLite database and its original job payload vault key. It uses SQLite `VACUUM INTO` against a read-only source connection, checks integrity, foreign keys and the known immutable migration prefix, then authenticates and encrypts the result. It never copies a live main DB file directly. Docker volumes, image layers, hostd journals, TLS keys, Compose source files and firmware are outside this implemented archive scope.

The detailed whole-product design is in `ResearchData/OS_Research/planning/16_automatic_backup_restore_specification.md`. That document distinguishes implemented management/web/offline-volume behavior from application-consistency adapters, provider acceptance and recovery activation work.

## Prepare explicit locations

The operator creates three separate private locations: the existing source data directory, an empty repository, and a directory for the backup encryption key. On Linux, source/repository/key directories must be mode 0700 or stricter, and the key 0600 or stricter. Use a local filesystem supporting hard links and reliable fsync. Windows development requires a private user ACL; Go mode bits alone are insufficient. Network SQLite WAL, shared repository writers from several hosts, FAT and object storage are unsupported by this CLI.

Example configuration, with deployment-specific absolute paths supplied by the operator:

```json
{
  "sourceDataDir": "/data/system",
  "repositoryDir": "/data/backup-repository",
  "keyFile": "/data/backup-identity/recovery.key",
  "intervalSeconds": 86400,
  "keep": 14,
  "maxDatabaseBytes": 67108864
}
```

The repository must not contain the source, and neither the source nor repository may contain the backup key. The original job vault key is included **inside the encrypted archive**. A separately generated backup key opens the archive; preserve an independent offline copy before relying on backups. This is distinct from the LUKS recovery key and Secure Boot signing keys. Losing all backup-key copies makes the archive unrecoverable. Copying a key next to the archive does not provide useful theft separation.

The examples below are documentation, not commands executed against the current development VM or its data:

```sh
dotger-backup keygen --key-file /data/backup-identity/recovery.key
dotger-backup init --repository /data/backup-repository
dotger-backup run --config /etc/dotger/backup.json
dotger-backup verify --config /etc/dotger/backup.json --archive <basename-from-run>.dgbak
dotger-backup restore --config /etc/dotger/backup.json --archive <basename-from-run>.dgbak --target /data/restored-review-20261018
```

`keygen` creates a new 32-byte file exclusively, never prints or replaces a key. `init` accepts an empty directory only. The CLI strictly parses configuration and rejects unknown fields, traversal archive names, directory aliases, symlink archives and overlapping source/repository/target paths. Parent directories are trusted administrator-owned boundaries; concurrent malicious replacement of SQLite path ancestors by a local administrator is outside this CLI's security boundary. `os.Root` anchors repository and key operations.

## What a successful snapshot means

The format contains a versioned authenticated manifest, SQLite snapshot bytes and the original 32-byte vault key. SHA-256 hashes and byte lengths bind contents. A fresh random salt derives a per-archive AES-256 key with HKDF-SHA-256; Go's AES-GCM random nonce API produces an authenticated ciphertext. The header and salt are associated data. The final archive SHA-256 is returned for transfer verification. These symmetric checks do not provide third-party signatures or a hardware attestation claim.

A private plaintext `.snapshot-*` temporarily exists during SQLite validation; it is removed on normal success/failure. An abrupt process or machine crash can leave private plaintext staging files and stale locks. Encrypt the repository filesystem (for example LUKS), exclude staging from remote replication, and diagnose remnants in Recovery before clearing them. This CLI never automatically breaks a stale lock or recursively sweeps staging files. Secure deletion on SSDs is not promised.

Publication writes a private `.partial-*`, syncs the file, creates the final name using a no-replace hard link and syncs the repository directory on Linux. An interruption can leave a complete published archive even if the caller received an error; inspect and verify before retrying. Linux physical power-loss behavior still requires real filesystem/hardware tests. Windows tests establish file-level behavior and logical validation, not directory fsync durability.

The default logical database limit is 64 MiB, configurable between 4 KiB and 256 MiB. The tool checks logical page size/count (including WAL) before copying and checks the resulting snapshot again. Concurrent DB growth can still require more temporary disk than the initial estimate; apply a filesystem quota and reserve capacity in production. Encryption uses bounded in-memory JSON, with several copies of the DB in memory. This initial management profile is unsuitable for Docker volumes or unbounded multi-gigabyte databases; benchmark memory and IO with the selected limit.

## Scheduling and retention

`dotger-backup schedule --config /etc/dotger/backup.json` immediately creates one snapshot, then waits `intervalSeconds` after completion. It does not replay all missed periods. A repository-wide scheduler lock blocks a second loop; per-operation locks prevent run, verify, restore and retention from overlapping. Normal cancellation releases locks. A killed process leaves a stale lock requiring operator diagnosis. The scheduler emits structured results/errors without payloads or key bytes. Backup failure does not prune prior backups.

After a successful `run` or scheduler snapshot, retention keeps the newest `keep` authenticated archives belonging to this repository ID. It preserves corrupt, foreign, symlink, partial and unknown files. It does not implement daily/weekly/monthly tiers or WORM retention yet. Retention deletes prior snapshots by the explicit configured policy; review `keep` before enabling automation. A local successful snapshot does not prove offsite survival or restore readiness.

Prefer a systemd oneshot and persistent timer for production so systemd manages service overlap and missed boots. The following units are templates; installing/enabling them is a deployment step, not performed in this task. The user must match the service UID to the existing private management directory; do not weaken DB/key permissions to allow a new user.

```ini
# /etc/systemd/system/dotger-backup.service
[Unit]
Description=Dotger management snapshot
RequiresMountsFor=/data/system /data/backup-repository /data/backup-identity
After=local-fs.target

[Service]
Type=oneshot
User=dotger
Group=dotger
UMask=0077
ExecStart=/usr/lib/dotger/dotger-backup run --config /etc/dotger/backup.json
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/data/backup-repository /data/system/db
ReadOnlyPaths=/data/system/identity /data/backup-identity /etc/dotger/backup.json
RestrictAddressFamilies=AF_UNIX
CapabilityBoundingSet=
TimeoutStartSec=15min
```

The read-only source SQLite connection can need existing WAL/SHM coordination files. The service therefore permits writes to the private `db` directory at the filesystem sandbox layer; SQLite opens the DB in `mode=ro` and the tool does not run migrations or writes against it. The vault directory/key/config remain read-only. Test Linux sandbox access with the actual service ownership, WAL and mount policy before enabling. Do not mount the source with `immutable=1` to bypass WAL coordination while writers run.

```ini
# /etc/systemd/system/dotger-backup.timer
[Unit]
Description=Daily Dotger management backup
[Timer]
OnCalendar=*-*-* 03:00:00 UTC
RandomizedDelaySec=20min
Persistent=yes
Unit=dotger-backup.service
[Install]
WantedBy=timers.target
```

Use either the timer or the long-running scheduler for a repository. The JSON interval is used by `schedule`; a timer defines its own UTC schedule. Secret contents are never command-line arguments or environment variables.

## Restore drill and activation boundary

`restore` first authenticates the entire archive, then exclusively creates a **new** target directory. It refuses any existing target, the source tree, repository tree and directories containing the backup key. It also works when the original source directory no longer exists. Failed restoration can leave a `RESTORE_INCOMPLETE` directory for diagnosis; do not start services from it.

After integrity/schema validation, a transaction deletes all saved sessions and pairing tokens and moves queued/running jobs to `needs_attention` with `RESTORE_RECONCILIATION_REQUIRED`, increments their fence and clears leases. Restored automatic backup policies are disabled. Successful/failed historical jobs remain. A restored queue cannot silently replay Docker mutations. The original source remains untouched. The final marker is `RESTORE_REVIEW_REQUIRED.json`; the original archive DB hash describes the snapshot before this documented safety sanitation.

This CLI does **not** stop services, change service configuration, replace `/data/system`, restore the hostd journal, connect the recovered instance to a Docker daemon, start containers or activate a new owner. The coordinated control/worker integration calls `bootguard.CheckRestoreDirectory` before opening SQLite: either `RESTORE_INCOMPLETE` or `RESTORE_REVIEW_REQUIRED.json` blocks startup. Do not use two restored instances as writers for the same host.

Promotion is a separate operator-controlled maintenance procedure. Stop and fence the original control/worker, reconcile the original hostd journal and actual Docker state, inspect every unknown operation, and verify the detached restored accounts/projects/vault plus mount identity and release/data epoch. Recreate device/TLS credentials as required. Only after reviewing the evidence, move the review marker into a separate private evidence directory and switch the explicitly configured service data directory. Never remove `RESTORE_INCOMPLETE` to force startup or automatically erase markers. The later full Recovery activation workflow will coordinate these checks; this CLI does not perform the promotion. If promotion fails, stop the recovered services, preserve their state and restart the original source only after reconciliation. Never replay jobs whose Docker outcome is unknown simply because an old source DB says queued.

For a drill, choose a detached directory and separate test daemon, validate expected accounts/projects and original vault decryption, confirm session revocation and job quarantine, record duration and backup age, and destroy only the explicit disposable drill target after review. A successful management drill does not restore application databases or volumes. Production RPO/RTO, offsite restore, Linux fault injection and actual service activation remain unverified.

## Verification and sources

`node scripts/run-go.mjs test -count=1 -v ./internal/backup ./apps/backup` tests real temporary WAL DB snapshots, original vault decryption, restored session/pairing revocation, queued/running quarantine, tamper/truncation/wrong-key rejection, no-overwrite boundaries, retention, schema/size gates, source-loss recovery, key preservation and scheduler exclusion. The Windows symlink test is skipped when the host lacks symlink privilege; it must run on Linux before production acceptance. No current `.runtime` data, VM or real backup repository is read by these tests.

Primary documentation checked 2026-10-18: [SQLite VACUUM INTO](https://www.sqlite.org/lang_vacuum.html), [SQLite online backup](https://www.sqlite.org/backup.html), [Go AES-GCM](https://pkg.go.dev/crypto/cipher#NewGCMWithRandomNonce), [Go HKDF](https://pkg.go.dev/crypto/hkdf), [Go rooted filesystem access](https://pkg.go.dev/os#Root). The source explains available mechanisms; product retention, path policy and restore sanitation are Dotger design decisions.

## Backward-compatible detached restore

A historical archive with the exact known prefix of immutable migration names can be verified without modifying its source DB. New archives authenticate migration file SHA-256 witnesses; older archives lack those witnesses and are explicitly handled as legacy evidence. Unknown, reordered or missing-middle histories fail closed. Only the newly created marker-blocked restore destination is upgraded through missing additive migrations before session/job/policy sanitation. The original archive and live source stay unchanged. Restore evidence records both source and destination migration lists. Never use this mechanism as an in-place data downgrade.
