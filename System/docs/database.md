# Persistent control data and migrations

The implemented management store is SQLite in WAL mode with foreign keys and `synchronous=FULL`. The pure Go driver is pinned in `go.mod`/`go.sum`; no CGO or separate database server is required. Startup verifies WAL and a SQLite runtime of at least 3.53.4, including the upstream WAL fixes. The pinned runtime version is printed by the persistence test, not inferred from the driver package name.

Default local layout:

```text
.local-data/
  db/control.db             management data
  db/control.db-wal         live WAL; part of active DB state
  db/control.db-shm         live WAL coordination
  identity/secrets.key      AES-256-GCM job payload key
  identity/localhost.key    development HTTPS private key
  identity/localhost.crt    development HTTPS certificate
  config/broker.token       development loopback bearer credential
  config/pairing-token      first-owner token; deleted after use
```

For the Linux appliance, point `--data-dir` at `/data/system`; TLS files, public origins and the broker Unix socket are explicit service configuration. Keep this directory on local persistent storage. WAL on a network filesystem and concurrent control instances are not supported.

Directories are created with mode 0700 and sensitive files with 0600 on platforms supporting Unix modes. Windows mode bits do not implement a complete ACL boundary; local development must run under a private user profile and production Linux uses dedicated service users and protected data mounts. Never commit data files or print their contents into diagnostic logs.

## Schema

`db/migrations/0001_control.sql` is embedded in the binaries and creates:

| Table | Responsibility |
|---|---|
| `schema_migrations` | Applied immutable forward migration filenames and UTC timestamps |
| `bootstrap_guard` | Unique, transactional first-owner claim |
| `pairing` | Pairing hash and short expiry, removed in bootstrap transaction |
| `users` | Unique case-insensitive username, Argon2id hash, checked role, UTC creation time |
| `sessions` | Opaque-token hash, user FK, absolute and idle expiry; never the bearer token |
| `projects` | Unique name, description, owner FK, UTC timestamps |
| `jobs` | Actor FK, typed operation, resource lock key, authenticated ciphertext, scoped idempotency and request hash, state/fence/lease |
| `audit_events` | Actor/operation/target/outcome metadata without request bodies, passwords, tokens or workload logs |

All timestamps are stored as integer UTC Unix seconds and serialized as RFC 3339 UTC strings. State/role constraints reject unsupported values. Queue, resource lock, session expiry and audit time columns are indexed. List endpoints page results. Docker object data stays in Docker; the DB is not a second runtime state repository.

The control connection pool is deliberately limited to one connection. Separate control and worker processes coordinate through SQLite WAL, a 10-second busy timeout and writer transactions. Migration discovery/application occurs under a transaction writer lock to avoid two startup processes applying the same migration. A first-owner transaction and a scoped idempotency uniqueness constraint protect cross-request races.

`0002_compose.sql` additively creates encrypted Compose revisions linked to durable jobs, unique project sequences and indexes. Existing migrations remain immutable. Fleet uses a separate database and migration registry.

## Deployment and rollback

1. Stop control and worker before a migration/maintenance backup. Keep hostd and Docker running if the operation does not require host downtime.
2. Make an offline backup of the complete management data directory, including `secrets.key`. The new [management backup CLI](backup.md) uses SQLite VACUUM INTO and independent validation; simply copying the live `control.db` file is not a valid backup policy.
3. Start the new control binary to apply unapplied forward migrations. Start the worker with the same data directory and broker endpoint. Use `--worker=false` on control when a separate worker service is enabled.
4. Verify `/healthz`, first-owner/session behavior, existing project/job visibility, and hostd status before reopening management access.
5. For this first schema, rollback means stop the new services, restore the complete offline pre-upgrade management snapshot and its original binary/configuration, then verify reads. Do not delete migration records or edit already-applied migration files.

There is no automatic schema downgrade. Future migrations must state compatibility and data recovery before shipping. Restoring the control DB does not undo Docker side effects, restore volumes, or reset a broker journal. Treat restored/running operations as uncertain and compare the actual host and broker journal before any manual action. In particular, do not retry old jobs merely because a restored DB says queued.

Losing `secrets.key` makes queued job payloads unreadable. Copying it without the DB does not restore accounts or idempotency history. The management-only encrypted snapshot/restore CLI is implemented; key rotation, application-volume/offsite recovery, recovery UI and production disaster recovery drills remain separate gates. Restored directories carry markers enforced before control/worker opens SQLite.

## Verification

`go test ./internal/security ./internal/store ./internal/control` exercises Argon2id validation, authenticated encryption/persistence/tamper detection, real SQLite migrations/WAL/reopen, first-owner consumption, session persistence/revocation, ownership/RBAC, durable idempotency, concurrent claims, stale fences, crash quarantine and HTTPS/CSRF/origin/Host boundaries. Broker tests use an explicitly identified HTTP contract fixture, not a real Docker daemon. Running those tests does not prove Docker operations, physical boot, signed image updates, power-loss behavior, independent restore or production security acceptance.

Dependency references verified on 2026-10-18: [modernc SQLite package](https://pkg.go.dev/modernc.org/sqlite), [Go Argon2 package](https://pkg.go.dev/golang.org/x/crypto/argon2). The resolved module proxy releases are `modernc.org/sqlite v1.60.1` and `golang.org/x/crypto v0.58.0`. Licenses and transitive checksums are part of the dependency graph; release packaging must include the relevant notices and vulnerability scan evidence.
