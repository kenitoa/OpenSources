export type Role = "owner" | "admin" | "operator" | "viewer";
export type User = { id: string; username: string; role: Role };
export type Session = { user: User; csrfToken: string };
export type Bootstrap = {
  initialized: boolean;
  version: string;
  pairingRequired: boolean;
};
export type Container = {
  id: string;
  names: string[];
  image: string;
  state: string;
  status: string;
  created: number;
  managed: boolean;
  ports: {
    privatePort: number;
    publicPort?: number;
    type: string;
    ip?: string;
  }[];
};
export type Image = {
  id: string;
  tags: string[];
  size: number;
  created: number;
};
export type Volume = {
  name: string;
  driver: string;
  mountpoint: string;
  scope: string;
};
export type Network = {
  id: string;
  name: string;
  driver: string;
  scope: string;
  internal: boolean;
};
export type Job = {
  id: string;
  operation: string;
  targetId: string;
  state: string;
  createdAt: string;
  updatedAt: string;
  errorCode?: string | null;
};
export type Audit = {
  id: string;
  actorId: string;
  operation: string;
  targetId: string;
  outcome: string;
  createdAt: string;
};
export type Project = {
  id: string;
  name: string;
  description: string;
  ownerId: string;
  createdAt: string;
  updatedAt: string;
};
type Capacity = { total: number; available: number };
type Traffic = { received: number; sent: number };
export type HostMetrics = {
  cores: number;
  uptimeSeconds?: number;
  cpuPercent?: number;
  memory?: Capacity;
  swap?: Capacity;
  memoryPressure?: { someAvg10?: number; fullAvg10?: number };
  dataDisk?: Capacity;
  inodes?: Capacity;
  networkBytes?: Traffic;
  networkBytesPerSecond?: Traffic;
};
export type Dashboard = {
  metrics?: HostMetrics;
  observed?: Partial<
    Record<"containers" | "images" | "volumes" | "networks", boolean>
  >;
  configured?: Record<"backup" | "fleet" | "update" | "recovery", boolean>;
  host: { hostname: string; os: string; arch: string; uptimeSeconds: number };
  engine: {
    connected: boolean;
    composeEnabled?: boolean;
    publishIp?: string;
    version: string;
    apiVersion: string;
    errorCode?: string | null;
  };
  counts: {
    projects?: number;
    containers: number;
    running: number;
    images: number;
    volumes: number;
    networks: number;
    unhealthy?: number;
    restarting?: number;
  };
  jobs: Job[];
};
export type Parser<T> = (input: unknown, meta?: unknown) => T;

export class ApiError extends Error {
  constructor(
    public readonly code: string,
    message: string,
    public readonly status: number,
    public readonly requestId?: string,
  ) {
    super(message);
  }
}

export function record(input: unknown): Record<string, unknown> {
  if (!input || typeof input !== "object" || Array.isArray(input))
    throw new ApiError(
      "INVALID_RESPONSE",
      "서버 응답 형식을 확인할 수 없습니다.",
      502,
    );
  return input as Record<string, unknown>;
}
export function string(input: unknown): string {
  if (typeof input !== "string")
    throw new ApiError(
      "INVALID_RESPONSE",
      "서버 응답 형식을 확인할 수 없습니다.",
      502,
    );
  return input;
}
export function number(input: unknown): number {
  if (typeof input !== "number" || !Number.isFinite(input))
    throw new ApiError(
      "INVALID_RESPONSE",
      "서버 응답 형식을 확인할 수 없습니다.",
      502,
    );
  return input;
}
export function boolean(input: unknown): boolean {
  if (typeof input !== "boolean")
    throw new ApiError(
      "INVALID_RESPONSE",
      "서버 응답 형식을 확인할 수 없습니다.",
      502,
    );
  return input;
}
export function array<T>(parse: Parser<T>): Parser<T[]> {
  return (input) => {
    if (!Array.isArray(input))
      throw new ApiError(
        "INVALID_RESPONSE",
        "서버 응답 형식을 확인할 수 없습니다.",
        502,
      );
    return input.map(parse);
  };
}
const optionalString = (input: unknown): string | null | undefined =>
  input === undefined || input === null ? input : string(input);
export const parseUser: Parser<User> = (input) => {
  const v = record(input);
  const role = string(v.role);
  if (!["owner", "admin", "operator", "viewer"].includes(role))
    throw new ApiError(
      "INVALID_RESPONSE",
      "계정 역할을 확인할 수 없습니다.",
      502,
    );
  return { id: string(v.id), username: string(v.username), role: role as Role };
};
export const parseSession: Parser<Session> = (input) => {
  const v = record(input);
  return { user: parseUser(v.user), csrfToken: string(v.csrfToken) };
};
export const parseBootstrap: Parser<Bootstrap> = (input) => {
  const v = record(input);
  return {
    initialized: boolean(v.initialized),
    version: string(v.version),
    pairingRequired: boolean(v.pairingRequired),
  };
};
export const parseContainer: Parser<Container> = (input) => {
  const v = record(input);
  return {
    id: string(v.id),
    names: array(string)(v.names),
    image: string(v.image),
    state: string(v.state),
    status: string(v.status),
    created: number(v.created),
    managed: v.managed === true,
    ports: array((p) => {
      const x = record(p);
      return {
        privatePort: number(x.privatePort),
        publicPort:
          x.publicPort === undefined ? undefined : number(x.publicPort),
        type: string(x.type),
        ip: optionalString(x.ip) ?? undefined,
      };
    })(v.ports),
  };
};
export const parseImage: Parser<Image> = (input) => {
  const v = record(input);
  return {
    id: string(v.id),
    tags: array(string)(v.tags),
    size: number(v.size),
    created: number(v.created),
  };
};
export const parseVolume: Parser<Volume> = (input) => {
  const v = record(input);
  return {
    name: string(v.name),
    driver: string(v.driver),
    mountpoint: string(v.mountpoint),
    scope: string(v.scope),
  };
};
export const parseNetwork: Parser<Network> = (input) => {
  const v = record(input);
  return {
    id: string(v.id),
    name: string(v.name),
    driver: string(v.driver),
    scope: string(v.scope),
    internal: boolean(v.internal),
  };
};
export const parseJob: Parser<Job> = (input) => {
  const v = record(input);
  return {
    id: string(v.id),
    operation: string(v.operation),
    targetId: typeof v.targetId === "string" ? v.targetId : "",
    state: string(v.state),
    createdAt: string(v.createdAt),
    updatedAt: string(v.updatedAt),
    errorCode: optionalString(v.errorCode),
  };
};
export const parseAudit: Parser<Audit> = (input) => {
  const v = record(input);
  return {
    id: string(v.id),
    actorId: string(v.actorId),
    operation: string(v.operation),
    targetId: typeof v.targetId === "string" ? v.targetId : "",
    outcome: string(v.outcome),
    createdAt: string(v.createdAt),
  };
};
export const parseProject: Parser<Project> = (input) => {
  const v = record(input);
  return {
    id: string(v.id),
    name: string(v.name),
    description: string(v.description),
    ownerId: string(v.ownerId),
    createdAt: string(v.createdAt),
    updatedAt: string(v.updatedAt),
  };
};
export const parseLogs: Parser<string[]> = (input) =>
  array(string)(record(input).lines);

function positiveOrZero(input: unknown) {
  const value = number(input);
  if (value < 0)
    throw new ApiError("INVALID_RESPONSE", "잘못된 측정값입니다.", 502);
  return value;
}
export function parseCapacity(input: unknown): Capacity | undefined {
  if (input === undefined) return;
  const v = record(input);
  const total = positiveOrZero(v.total),
    available = positiveOrZero(v.available);
  if (!total || available > total)
    throw new ApiError("INVALID_RESPONSE", "잘못된 용량 정보입니다.", 502);
  return { total, available };
}
function parseTraffic(input: unknown): Traffic | undefined {
  if (input === undefined) return;
  const v = record(input);
  return { received: positiveOrZero(v.received), sent: positiveOrZero(v.sent) };
}
export function parseMetrics(input: unknown): HostMetrics {
  const v = record(input);
  const swap = v.swap === undefined ? undefined : record(v.swap);
  const pressure =
    v.memoryPressure === undefined ? undefined : record(v.memoryPressure);
  function stall(input: unknown) {
    if (input === undefined) return;
    const percent = positiveOrZero(input);
    if (percent > 100)
      throw new ApiError("INVALID_RESPONSE", "잘못된 메모리 압력입니다.", 502);
    return percent;
  }
  const cpuPercent =
    v.cpuPercent === undefined ? undefined : positiveOrZero(v.cpuPercent);
  if (cpuPercent !== undefined && cpuPercent > 100)
    throw new ApiError("INVALID_RESPONSE", "잘못된 CPU 정보입니다.", 502);
  return {
    cores: positiveOrZero(v.cores),
    cpuPercent,
    uptimeSeconds:
      v.uptimeSeconds === undefined
        ? undefined
        : positiveOrZero(v.uptimeSeconds),
    memory: parseCapacity(v.memory),
    swap:
      swap?.total === 0 && swap.available === 0
        ? { total: 0, available: 0 }
        : parseCapacity(swap),
    memoryPressure: pressure && {
      someAvg10: stall(pressure.someAvg10),
      fullAvg10: stall(pressure.fullAvg10),
    },
    dataDisk: parseCapacity(v.dataDisk),
    inodes: parseCapacity(v.inodes),
    networkBytes: parseTraffic(v.networkBytes),
    networkBytesPerSecond: parseTraffic(v.networkBytesPerSecond),
  };
}
export const parseEngine: Parser<Dashboard["engine"]> = (input) => {
  const e = record(input);
  return {
    connected: boolean(e.connected),
    composeEnabled:
      e.composeEnabled === undefined ? undefined : boolean(e.composeEnabled),
    publishIp: e.publishIp === undefined ? undefined : string(e.publishIp),
    version: typeof e.version === "string" ? e.version : "",
    apiVersion: typeof e.apiVersion === "string" ? e.apiVersion : "",
    errorCode: optionalString(e.errorCode),
  };
};

export const parseDashboard: Parser<Dashboard> = (input) => {
  const v = record(input);
  const h = record(v.host);
  const c = record(v.counts);
  const seen = v.observed === undefined ? undefined : record(v.observed);
  const configured =
    v.configured === undefined ? undefined : record(v.configured);
  return {
    metrics: v.metrics === undefined ? undefined : parseMetrics(v.metrics),
    observed: seen && {
      containers: seen.containers === true,
      images: seen.images === true,
      volumes: seen.volumes === true,
      networks: seen.networks === true,
    },
    configured: configured && {
      backup: boolean(configured.backup),
      fleet: boolean(configured.fleet),
      update: boolean(configured.update),
      recovery: boolean(configured.recovery),
    },
    host: {
      hostname: string(h.hostname),
      os: string(h.os),
      arch: string(h.arch),
      uptimeSeconds: number(h.uptimeSeconds),
    },
    engine: parseEngine(v.engine),
    counts: {
      projects:
        c.projects === undefined ? undefined : positiveOrZero(c.projects),
      containers: number(c.containers),
      running: number(c.running),
      images: number(c.images),
      volumes: number(c.volumes),
      networks: number(c.networks),
      unhealthy:
        c.unhealthy === undefined ? undefined : positiveOrZero(c.unhealthy),
      restarting:
        c.restarting === undefined ? undefined : positiveOrZero(c.restarting),
    },
    jobs: array(parseJob)(v.jobs),
  };
};

const safeMessages: Record<string, string> = {
  STORAGE_BUSY: "다른 저장소 분석이 진행 중입니다. 잠시 후 다시 시도해 주세요.",
  FLEET_DISABLED:
    "다중 장비 관리가 설정되지 않았습니다. 시스템에서 장비 설정을 확인하세요.",
  BACKUP_DISABLED:
    "백업 저장소가 설정되지 않았습니다. 시스템에서 설정을 확인하세요.",
  ENGINE_UNAVAILABLE:
    "Docker Engine과 연결되지 않았습니다. 장비에서 Docker 서비스 상태를 확인하세요.",
  OUTCOME_UNKNOWN:
    "실행 결과를 확인할 수 없습니다. 다시 요청하기 전에 작업 기록과 실제 리소스를 대조하세요.",
  OPERATION_SERVICE_DISABLED:
    "이 장비의 업데이트 또는 앱 복구 서비스가 구성되지 않았습니다.",
  OPERATION_OUTCOME_REVIEW_REQUIRED:
    "작업 결과를 확인할 수 없습니다. 다시 요청하기 전에 저장된 작업 상태를 확인해 주세요.",
  OWNER_REVIEW_REQUIRED:
    "소유자가 정확한 업데이트 계획 또는 복원 검사 결과를 확인하고 승인해야 합니다.",
  RESOURCE_CONFLICT:
    "작업 상태가 변경됐거나 다음 배치의 관찰 조건이 충족되지 않았습니다. 상태를 새로 확인해 주세요.",
  INVALID_CREDENTIALS: "아이디 또는 비밀번호를 확인해 주세요.",
  UNAUTHENTICATED: "세션이 만료되었습니다. 다시 로그인해 주세요.",
  AUTH_REQUIRED: "로그인이 필요합니다.",
  FORBIDDEN: "이 작업을 수행할 권한이 없습니다.",
  CSRF_INVALID: "보안 토큰을 갱신하려면 다시 로그인해 주세요.",
  DOCKER_UNAVAILABLE:
    "Docker Engine에 연결할 수 없습니다. 호스트 서비스 상태를 확인해 주세요.",
  BROKER_UNAVAILABLE:
    "호스트 브로커에 연결할 수 없습니다. 시스템 서비스를 확인해 주세요.",
  CONFLICT:
    "같은 이름 또는 진행 중인 작업이 있습니다. 현재 상태를 확인해 주세요.",
  VALIDATION_ERROR: "입력한 값과 필수 항목을 확인해 주세요.",
  RATE_LIMITED: "요청이 너무 많습니다. 잠시 후 다시 시도해 주세요.",
  PAIRING_INVALID: "등록 코드가 올바르지 않거나 만료되었습니다.",
  INVALID_PAIRING_TOKEN: "등록 코드를 확인해 주세요.",
};
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError)
    return (
      safeMessages[error.code] ??
      (error.status === 401
        ? "세션을 확인하거나 다시 로그인해 주세요."
        : error.status === 403
          ? "이 작업을 수행할 권한이 없습니다."
          : error.status === 409
            ? "이미 존재하거나 현재 상태에서 실행할 수 없는 작업입니다."
            : error.status === 400 || error.status === 422
              ? "입력값을 확인해 주세요. 요청이 거부되었습니다."
              : error.status === 503
                ? "Docker 또는 호스트 서비스에 연결할 수 없습니다. 서비스 상태를 확인해 주세요."
                : error.status === 429
                  ? "잠시 후 다시 시도해 주세요."
                  : error.code === "INVALID_RESPONSE"
                    ? error.message
                    : "요청을 완료하지 못했습니다. 잠시 후 상태를 확인해 주세요.")
    );
  if (error instanceof TypeError)
    return "서버에 연결할 수 없습니다. 네트워크와 관리 서비스 상태를 확인해 주세요.";
  return "요청을 완료하지 못했습니다. 현재 상태를 확인한 뒤 다시 시도해 주세요.";
}

export async function request<T>(
  path: string,
  parse: Parser<T>,
  options: {
    method?: string;
    body?: unknown;
    jsonText?: string;
    csrf?: string;
    idempotencyKey?: string;
    signal?: AbortSignal;
  } = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.body !== undefined || options.jsonText !== undefined)
    headers["Content-Type"] = "application/json";
  if (options.csrf) headers["X-CSRF-Token"] = options.csrf;
  if (options.idempotencyKey)
    headers["Idempotency-Key"] = options.idempotencyKey;
  const timeout = AbortSignal.timeout(20000);
  const response = await fetch(`/api/v1${path}`, {
    method: options.method ?? "GET",
    credentials: "same-origin",
    headers,
    body:
      options.jsonText ??
      (options.body === undefined ? undefined : JSON.stringify(options.body)),
    signal: options.signal
      ? AbortSignal.any([options.signal, timeout])
      : timeout,
  });
  let input: unknown;
  try {
    input = await response.json();
  } catch {
    throw new ApiError(
      "INVALID_RESPONSE",
      "서버 응답 형식을 확인할 수 없습니다.",
      response.status,
    );
  }
  const envelope = record(input);
  if (!response.ok || envelope.error) {
    const error = envelope.error ? record(envelope.error) : {};
    const trace = response.headers.get("X-Request-ID");
    throw new ApiError(
      typeof error.code === "string" ? error.code : "REQUEST_FAILED",
      "요청을 완료할 수 없습니다.",
      response.status,
      trace && /^[a-zA-Z0-9_-]{8,64}$/.test(trace) ? trace : undefined,
    );
  }
  return parse(envelope.data, envelope.meta);
}

export function parseList<T>(parse: Parser<T>) {
  return (input: unknown, meta?: unknown) => {
    const items = array(parse)(input);
    const m = meta === undefined ? {} : record(meta);
    return {
      items,
      hasMore: m.hasMore === true,
      total: m.total === undefined ? undefined : positiveOrZero(m.total),
    };
  };
}

export const canOperate = (role: Role): boolean =>
  role === "owner" || role === "admin";
export const canManageUsers = (role: Role): boolean =>
  role === "owner" || role === "admin";
export function validateResourceName(name: string): boolean {
  return /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$/.test(name);
}
export function parseCommand(command: string): string[] {
  if (!command.trim()) return [];
  const value: unknown = JSON.parse(command);
  if (
    !Array.isArray(value) ||
    !value.every((item) => typeof item === "string") ||
    value.length > 64
  )
    throw new Error("명령은 문자열 JSON 배열로 입력해 주세요.");
  return value;
}
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let amount = bytes / 1024;
  let index = 0;
  while (amount >= 1024 && index < units.length - 1) {
    amount /= 1024;
    index++;
  }
  return `${amount.toLocaleString("ko-KR", { maximumFractionDigits: 1 })} ${units[index]}`;
}
export function formatDate(value: string | number): string {
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  return Number.isNaN(date.getTime())
    ? "시간 정보 없음"
    : new Intl.DateTimeFormat("ko-KR", {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      }).format(date);
}
export const shortId = (id: string): string =>
  id.replace(/^sha256:/, "").slice(0, 12);
