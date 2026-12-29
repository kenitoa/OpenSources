# Security boundaries for the development alpha

## Principals and privileged actions

The Linux control and worker processes run as the dedicated unprivileged service UID. They have no membership in the `docker` group and cannot open Docker's socket. The root hostd service accepts only a protected Unix socket, checks `SO_PEERCRED`, and exposes typed operations rather than arbitrary Docker paths or shell commands. Systemd creates the socket directory with the shared control group; directory traversal and socket mode checks complement the peer UID check.

The root operation journal lives at `/data/privileged/hostd`, below root-owned parents. It must never be placed under a directory renameable by the control user. Control database, vault key and sessions live at `/data/system`. The data mount guard verifies the installation identity and filesystem before services use it. The project-local Windows TCP transport is explicitly development only: loopback IP, random private bearer token, no access from network interfaces. Unix permission modes do not provide a complete Windows ACL sandbox.

Owner and administrator may mutate Docker resources and manage users. Operator may manage its own project records; viewer reads permitted inventory. Project ownership is checked in the repository. Docker containers are not yet mapped to per-project authorization, so operators cannot mutate host containers. `io.dotger.managed` marks hostd-created resources; the label is not a substitute for user authorization. Externally created containers remain read-only through the broker even for an administrator.

Hostd accepts image registries from a fixed administrator allowlist, defaults to `docker.io,ghcr.io`, and does not accept a registry URL from API users. Container creates impose CPU/memory limits, drop all capabilities, set `no-new-privileges`, prohibit privileged mode, host bind mounts, devices and arbitrary labels, and publish requested ports only on host loopback. Workload images remain untrusted code: this alpha does not establish strong hostile multi-tenant isolation. Root-in-image execution is not claimed to be rootless Docker.

## Identity and browser requests

HTTPS is mandatory with TLS 1.3 minimum. A non-loopback management listener needs explicit certificate/key files and explicit allowed HTTPS origins. The local certificate is self-signed. Production certificate enrollment and rotation remain operational work. Host and Origin checks reject unexpected management addresses, and cookies are opaque `__Host-` cookies with Secure, HttpOnly and SameSite restrictions. Mutations also require the session-derived CSRF header. Session bearer tokens are hashed in SQLite, never stored in browser localStorage.

Passwords use the pinned `x/crypto/argon2` Argon2id implementation; bootstrap requires an expiring console token stored only as a digest in the database. The file is removed after successful owner creation. Unknown-user logins still verify a dummy hash; bounded hashing concurrency and rate limits reduce authentication abuse. This first version does not implement MFA, password reset, account revocation UI, SSO or external identity providers. Administrative account recovery must not be improvised by disabling authorization.

The API rejects unsupported JSON fields, bounds bodies and queries, validates IDs and resource names, uses SQL parameter binding, and sends CSP, nosniff, framing and referrer protections. Vite's built static files are served by the HTTPS API; its development server is not a production management endpoint.

## Persistence and uncertain results

Queued payloads are AES-256-GCM ciphertext with job identity as associated data. The local vault key is a sensitive recovery dependency; encryption at rest is not protection against a compromised control UID. Preserve the key and database together during a stopped, consistent backup. Full backup automation and rotation are future requirements.

Initial vault publication writes and fsyncs a complete private temporary key, publishes it with an exclusive hard link, and syncs the final file and Linux parent directory before use. Competing initializers read the same complete key and sync publication before using it. Existing keys are never replaced; a partial key or sync failure stops startup. Thread and separate-process cross-decryption tests cover concurrency. Windows directory fsync is outside the Linux durability claim, and an actual power-loss acceptance test remains outstanding.

SQLite transactions enforce scoped idempotency, authorization, resource locking and job claim fencing. Expired running leases are quarantined for human reconciliation, not retried blindly. Hostd writes its operation intent before contacting Docker and its result afterwards, locks the journal against a second broker, and turns interrupted operations into `needs_attention` on startup. Network loss after sending a mutation, an invalid success response or failure to persist the result remains an unknown outcome. A successful control API enqueue only means acceptance, not completed Docker execution.

Hostd's initial journal is a bounded JSON snapshot with a 100,000-entry ceiling and fsync+rename on Linux. Compaction, retention policy and high-throughput operation storage are not yet implemented; a capacity or journal error must stop effects rather than lose intent. Never delete journal entries merely to make a failed operation run again.

## Logging and remaining acceptance

Structured logs use request/job IDs and error codes. Passwords, session cookies, pairing tokens, vault plaintext, registry credentials, Docker inspect environment and raw daemon error bodies are not logged. Container log output can itself contain secrets; log access is administrator-only, audited, returned with no-store, and never copied into audit bodies. Only reserved management metadata is returned from container labels.

The present tests cover authentication/CSRF, role denial, strict requests, storage restarts, independent worker claims, fencing, privilege policy, journal replay and Docker transport uncertainty. They do not prove kernel isolation, resistance to a hostile root process, real hardware reliability, signed updates, Secure Boot, offline disaster recovery or a third-party security audit. Those gates remain required before operational release.
