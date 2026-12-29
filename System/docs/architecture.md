# Implemented architecture — alpha 0.1

```mermaid
flowchart TD
    Browser[한국어 웹 콘솔] -->|HTTPS · 세션 쿠키 · CSRF| API[control · 일반 서비스 사용자]
    API --> Store[(SQLite WAL · 프로젝트 · 계정 · 작업 · 감사)]
    Worker[worker · 동일 서비스 사용자] --> Store
    Worker -->|Unix socket · typed operations| Host[hostd · root]
    API -->|Unix socket · 제한된 조회| Host
    Host --> Journal[(root 전용 영속 실행 원장)]
    Host -->|고정된 로컬 Unix socket| Docker[Docker Engine]
    Docker --> Containerd[containerd · runc]
    Guard[데이터 UUID · 설치 ID 검사] --> Store
    Guard --> Docker
```

## Application and domain boundaries

`apps/control` wires HTTPS, configuration, storage, the vault and optional embedded worker. `internal/control` handles request schemas, authentication, authorization and use cases. `internal/domain` defines roles and persistent resource types. `internal/store` owns transactional data access and versioned migrations. `apps/worker` shares the same application code and SQLite database, but can run as an independent systemd service. The default Windows launcher uses the embedded worker; the Linux units disable it and run the separate worker.

`internal/hostd` owns the privileged allowlist, durable execution state and permitted Docker operation construction. `internal/engine` owns the actual local Docker HTTP protocol, supported API range, bounded response reading and sanitized error conversion. A browser cannot provide a Docker socket, daemon URL, host path or shell command to this boundary. Container command arrays are image arguments only, executed inside the restricted container.

The Linux units use `User=root` plus the dedicated control group for hostd's socket filesystem access; hostd independently checks the configured numeric service UID from the provisioning environment. UID/GID allocation is dynamic and does not assume Debian's IDs are free. Root state parents belong to root so an unprivileged service cannot rename them into symlinks.

## Actual job flow

1. A permitted HTTPS mutation validates the session, Origin, CSRF, body and scoped idempotency key.
2. An immediate SQLite transaction stores encrypted parameters, actor, request digest, queued state and an audit event. A duplicate key returns the existing job only if the original request matches.
3. A worker transaction claims a pending job with a lease and fencing value; another database connection cannot claim it concurrently.
4. The worker decrypts the payload and sends a typed request with job ID and fence to hostd. Hostd validates again, checks its own resource quarantine and persists intent before contacting Docker.
5. Hostd constructs the Docker request itself and persists a terminal result. The worker persists the result and audit transition in SQLite.
6. Interrupted or ambiguous effects become `needs_attention`. Both the control store and host journal prevent silent replay. Reconciliation is a documented administrator procedure, not an automatic retry button.

Operation contexts, response waits and durable leases follow the [deadline decision](adr/0003-align-operation-deadlines.md). The QEMU development profile uses a 120-second normal-operation budget; image pulls remain bounded to 210 seconds below the worker's four-minute total and five-minute lease. Read requests have shorter independent budgets.

Project records currently track ownership and description only. They do not create Compose stacks. Volume and network creation is supported, but arbitrary attachment, mounts and deletion are intentionally absent until policy and data-loss acceptance are implemented. Docker's CLI/Buildx/Compose packages in the guest are separate from the implemented management API.

## State ownership

| Path in guest | Owner and purpose |
|---|---|
| `/data/system` | Control service user: database, vault, certificate and pairing state |
| `/data/privileged/hostd` | root: journal and process lock, protected root-owned parent |
| `/data/runtime/docker` | Docker daemon data root |
| `/data/runtime/containerd` | containerd persistent root |
| `/data/runtime/buildkit` | Reserved for a separately managed BuildKit service; not currently enabled |
| `/data/workloads` | Reserved workload data layout; host bind-mount API not enabled |
| `/data/staging` | Reserved future update/restore staging; no updater currently enabled |

The current Debian cloud root is writable. The UEFI VM is a reproducible development input, not the proposed immutable A/B production image. Package versions and boot inputs are pinned in `os/versions.lock.json`; that lock does not constitute a signed release chain.

## Configuration and recovery

Environment variables are read by the Go services; `.env.example` is documentation and is not implicitly sourced by `npm start`. The local launcher deliberately fixes loopback listener/transport addresses; installed Linux services use explicit flags and root-owned provisioning configuration. See [API](api.md), [database](database.md), [security](security.md), [deployment](deployment.md), and [recovery](recovery.md) for exact configuration and remaining acceptance gates.
