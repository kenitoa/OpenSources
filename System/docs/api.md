# Dotger control API — implemented alpha contract

Updated 2026-12-29 for the development build of `0.1.0-alpha.1`. HTTPS is mandatory. The browser never receives a Docker socket or broker credential.

## HTTP and browser security

Every API response has `{ "data": ..., "error": null, "meta": { "requestId": "..." } }`. Errors have `data: null` and `error: {code,message}`; internal SQL errors, stack traces, request bodies and credentials are not returned or logged. `X-Request-ID` correlates the response with structured control logs.

The listener accepts only configured Host values and explicit HTTPS origins. Forwarded headers are not trusted. Configure `--public-url https://example.test` for a reverse proxy or forwarded VM port and preserve the actual HTTPS connection to control. A non-loopback listener requires explicit certificate/key files and public URL. The local generated certificate is a development certificate valid for 90 days; configure a trusted certificate for production and before expiry.

Bodies are capped at 64 KiB, require `application/json`, reject unknown fields and extra JSON values, and validate lengths/ranges. Mutation requests require an allowed `Origin`; authenticated mutations additionally require `X-CSRF-Token`. No credentialed wildcard CORS is provided. GET requests do not change user-facing resources.

The `__Host-dotger-session` cookie is Secure, HttpOnly, SameSite=Strict, Path=/ with no Domain. A session has a 12-hour absolute and 30-minute idle lifetime, is checked against persistent storage on every request, and is limited to five active sessions per user. Session/CSRF tokens belong in browser memory, not localStorage. Logout revokes the server-side session.

Authentication limits are 10 attempts per source IP and 60 per process per minute, with at most two concurrent Argon2 operations. Proxy headers cannot select the rate-limit identity. Limits are intentionally process local in this single-control alpha; a restart resets the counters. Persistent distributed enforcement is required before a multi-control deployment.

## Authentication

| Method | Path | Input / result |
|---|---|---|
| GET | `/api/v1/bootstrap` | `{initialized,version,pairingRequired}` |
| POST | `/api/v1/bootstrap` | `{username,password,pairingToken}` → `{user,csrfToken}`, 201 plus cookie |
| POST | `/api/v1/sessions` | `{username,password}` → `{user,csrfToken}`, 201 plus cookie |
| GET | `/api/v1/session` | `{user,csrfToken}` |
| DELETE | `/api/v1/session` | Revokes cookie/session; `{signedOut:true}` |

`user` is `{id,username,role}`. A username is lowercase ASCII, 3–64 characters, starts with a letter, and subsequently accepts letters, digits, `_`, `.`, `-`. Passwords are 12–1024 bytes. Stored password hashes use Argon2id v19, 64 MiB memory, three passes, two lanes, random 16-byte salt and 32-byte output. These parameters still need hardware-specific load evaluation.

The first owner must supply a random pairing value from the local `config/pairing-token` file. Only its location is printed by the service; the value is never logged. The DB holds a hash and 15-minute expiry. Bootstrap atomically creates the sole first owner, creates a session and consumes the token. Restart an uninitialized control service to issue a fresh token. An initialized installation cannot rerun bootstrap. There is no default account/password, remote reset endpoint, MFA or account recovery implementation in this alpha.

## Roles and ownership

| Capability | Viewer | Operator | Admin | Owner |
|---|---|---|---|---|
| Read Docker metadata and dashboard | yes | yes | yes | yes |
| Read own projects/jobs | yes | yes | all | all |
| Create/change own project metadata | no | yes | all | all |
| Docker mutation / container logs | no | no | yes | yes |
| Audit and user directory | no | no | yes | yes |
| Create operator/viewer account | no | no | yes | yes |
| Create admin account | no | no | no | yes |

Docker mutations are deliberately administrator-only until a broker-enforced resource ownership ledger is implemented. Docker labels alone are not a user authorization boundary. Broker policy further rejects lifecycle changes to externally managed containers. Host administrators with direct CLI access are trusted separately; this is not hostile tenant isolation. Project metadata does not claim or deploy Docker resources.

## Read APIs

`limit` defaults to 100 (500 for users, accepted range 1–500). `offset` defaults to 0 (range 0–1000000). The four Docker lists, jobs, audit events, projects and users support a literal text query `q` up to 256 UTF-8 bytes. The server applies permissions and search before slicing and returns `meta.hasMore`. Docker lists also return the matching `meta.total`. They use a bounded host snapshot and fail if the broker response exceeds its size limit. SQL lists fetch one lookahead row. Job history excludes encrypted payloads. Search data goes into the URL, so keep credentials out of queries.

| GET path | Data |
|---|---|
| `/api/v1/dashboard` | `{host,metrics,configured,engine,counts,observed,jobs}` |
| `/api/v1/containers/:id/details` | Full 64-character lowercase hex ID. Authenticated users can see state, optional health, start/finish times, exit status, OOM flag, restart count and policy, memory/CPU/PID limits, root mode, volume count and optional current memory/PID usage. |
| `/api/v1/containers` | `[{id,names:[],image,state,status,created,ports:[{privatePort,publicPort?,type,ip?}],managed}]` |
| `/api/v1/images` | `[{id,tags:[],size,created}]` |
| `/api/v1/volumes` | `[{name,driver,mountpoint,scope}]` |
| `/api/v1/networks` | `[{id,name,driver,scope,internal}]` |
| `/api/v1/containers/:id/logs?tail=100` | `{lines:[]}`, admin/owner only, tail 1–1000 |
| `/api/v1/jobs`, `/api/v1/jobs/:id` | Job list / one job, payload excluded |
| `/api/v1/audit-events` | `[{id,actorId,operation,targetId,outcome,createdAt}]`, admin/owner |
| `/api/v1/users` | `[{id,username,role}]`, admin/owner |
| `/api/v1/projects`, `/api/v1/projects/:id` | Project list / one owned project; admins may read all |
| `/healthz` | `{status:"ok",version}` after a real management DB query; does not promise Docker is connected |

`uptimeSource` is `control_process`: the displayed duration is the control process lifetime, not the OS boot uptime. Dashboard returns `engine.connected=false` with an error code when hostd/Engine cannot be reached. Its zero counts are unavailable snapshot placeholders, not verified absence of resources; callers must check the connection/error state. A partial read sets `ENGINE_PARTIAL_READ` and does not publish partial totals.

Container logs may contain secrets emitted by workloads. Only administrators can request them. Responses use no-store; values are treated as plain text by the UI. Log access adds an audit event, never copies the log text into the audit log.

## Docker operations and durable jobs

Every Docker mutation requires an `Idempotency-Key` (8–128 ASCII identifier characters, starting with an alphanumeric, then alphanumeric/`_.:-`). Scope is `(actorId,key)`. Reusing a key with the same normalized operation/target/parameters returns the same job; a different request returns 409. A 202 response means queued, not that Docker completed the operation.

| POST path | Input | Broker operation |
|---|---|---|
| `/api/v1/containers` | `{name,image,command:[],ports:[],memoryMiB,cpus,readonlyRootfs,restartPolicy?,pidsLimit?}` | `container.create` |
| `/api/v1/containers/:id/actions` | `{action:"start"|"stop"|"restart"|"remove"}` | `container.<action>` |
| `/api/v1/images/pulls` | `{image}` | `image.pull` |
| `/api/v1/volumes` | `{name}` | `volume.create` |
| `/api/v1/networks` | `{name,internal}` | `network.create` |
| `/api/v1/jobs/:id/cancel` | No body; queued jobs only | DB cancellation, admin/owner |

Names are 1–63 ASCII letters/digits/`_.-` starting with a letter/digit. Container IDs are 12–64 lowercase hex characters. Images are nonempty ASCII references up to 255 characters from letters/digits/`._:/@-`, starting with an alphanumeric; hostd performs the authoritative Docker policy validation. Container command is an argv array (at most 64 arguments, 2048 bytes each), not shell text. Environment, mounts, devices, privilege, host namespaces and arbitrary Docker options are not accepted in this API.

`memoryMiB` is 16–16384 and `cpus` is 0.1–16. At most 16 published ports are accepted, with hostPort 1024–65535, containerPort 1–65535, protocol tcp/udp and no duplicate host-port/protocol pair. `restartPolicy` accepts `unless-stopped` (default), `always`, `on-failure` or `no`. Omit `pidsLimit` or send 0 for the existing daemon default, or supply 16–4096. Both control and hostd validate these limits.

### Dashboard observations

- `host.uptimeSeconds` retains the original control process lifetime. `metrics.uptimeSeconds` measures host uptime. Other metrics are `cores`, `cpuPercent`, `memory`, `dataDisk`, `inodes`, `networkBytes` and `networkBytesPerSecond`. Capacity fields carry `total` and `available` in bytes or inode counts for the management data directory. Network fields carry `received` and `sent` across non-loopback interfaces, including virtual interfaces. They can include internal traffic more than once.
- A single previous sample is retained per process. CPU and traffic rates require two observations 1–90 seconds apart. Unavailable values are omitted. When the engine reports `ENGINE_PARTIAL_READ`, display only counts whose resource has `observed[resource] === true`. Container observations also supply running, unhealthy and restarting counts. A missing healthcheck never establishes application health.
- `configured` reports the server configuration of `backup`, `fleet`, `update` and `recovery`. It carries no secrets and does not attest to service availability. Detail and log routes use distinct permissions. The broker never forwards raw inspect responses, mounts, labels, environment or health logs on the detail route.

A job is `{id,actorId,operation,targetId,state,fence,createdAt,updatedAt,errorCode?}`. Parameters are AES-256-GCM encrypted at rest using the job ID as authenticated context. They never appear in job responses or audit records. The worker decrypts only when executing the typed operation.

States are `queued → running → succeeded|failed|needs_attention`, or `queued → cancelled`. Claims increment a fence and reserve a five-minute lease. Operations have a four-minute timeout; no automatic operation retry is performed. One unresolved operation per resource key is allowed. A crashed worker lease is quarantined as `needs_attention` with `WORKER_LEASE_EXPIRED`; subsequent jobs for the same key remain queued. Transport failures after mutation dispatch and broker `OUTCOME_UNKNOWN`/`OPERATION_IN_PROGRESS` produce `needs_attention`. Stale workers cannot overwrite that result. In this alpha, inspect Docker and the broker journal manually; no UI or API can automatically clear an uncertain job or replay it.

## Project and user writes

`POST /api/v1/projects` and `PATCH /api/v1/projects/:id` accept `{name,description}` (description at most 2000 bytes). `DELETE /api/v1/projects/:id` removes project metadata only. Ownership is checked on the server; unknown and other users' projects both return 404. Changes and their audit records commit in the same DB transaction.

`POST /api/v1/users` accepts `{username,password,role}`. It never returns password hashes. There are no account deletion, password reset, role editing or MFA endpoints yet.

## Broker boundary

Control/worker communicate with hostd over a filesystem Unix socket in production. Development TCP is restricted to loopback and requires a random bearer token file. Requests cannot select arbitrary URLs; redirects and environment proxies are disabled. Requests/credentials are not forwarded from the browser. Read requests use 10-second timeouts; mutation calls use four minutes. Broker output is bounded to 8 MiB and must use the response envelope.

Hostd reads return Docker-native container/image/network arrays and `{Volumes,Warnings}` for volumes. `POST /v1/operations` receives `{jobId,fence,operation,targetId,parameters}`. The independent broker revalidates the allowlisted operation and safeguards and persists its operation journal. The API does not claim direct Docker compatibility for its management endpoints.

## Inventory and deployment

- Authenticated `GET /api/v1/engine/status` returns engine connectivity, version, optional `composeEnabled` and the optional `publishIp` shared by control and hostd. `GET /api/v1/dashboard` also exposes these fields and the visible project count. Linux metrics may include `swap` and `memoryPressure.someAvg10` and `fullAvg10` percentages.
- Authenticated `GET /api/v1/publications` returns `{items,matched}` for published ports. The query covers the container name, protocol, IP and both port numbers. These observations do not probe the application.
- Authenticated `GET /api/v1/storage` returns `{usage,matched,unreferenced,unknownReferences,observedAt}`. The optional name filter and page apply to volumes only. Summary counts cover the whole host. Unknown measurements are null. Concurrent scans can return `STORAGE_BUSY`. Both routes accept `limit` (default 25), `offset` and `q`. Neither deletes resources.
- Container creation accepts optional `ports[].hostIp`. Omit it for 127.0.0.1. To publish on a LAN, control and hostd both require the same private IPv4 address. The installed image derives this candidate from a static RFC 1918 management profile. A separate Linux deployment can configure `--publish-ip` or `DOTGER_PUBLISH_IP` on both services. The broker requires its Unix socket transport.
- Owner/admin `POST /api/v1/compose/preview` reviews a new project without creating it. Existing projects use the project-scoped route. Send a JSON object or a JSON string containing a supported YAML document. The normalized definition, change summary, port check, host memory and disk observations are documented in [Compose](compose-deployment.md). Resource limits express ceilings. A preview reserves no capacity.
- `GET /api/v1/backup-repositories/{id}/readiness` and the `readiness` operation on `POST /api/v1/operations/recovery` return `{targetId,checkedAt,checks,issue?}` for an authorized, configured target. Application parameters contain `profileId` and optionally `setId`. The probe does not stop services or grant permission to restore.

See [management backup](backup.md), [device management](fleet.md) and [release scope](platform-upgrade-20261229.md) for the separately configured services and limitations.
