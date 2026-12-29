import { ApiError, array, number, record, string } from "./api";

function count(input: unknown, min = 0, max = Number.MAX_SAFE_INTEGER) {
  const value = number(input);
  if (!Number.isSafeInteger(value) || value < min || value > max)
    throw new ApiError("INVALID_RESPONSE", "측정 범위를 벗어났습니다.", 502);
  return value;
}

const measurement = (input: unknown) => (input === null ? null : count(input));
export function parseStorage(input: unknown) {
  const v = record(input);
  const usage = record(v.usage);
  return {
    matched: count(v.matched),
    unreferenced: count(v.unreferenced),
    unknownReferences: count(v.unknownReferences),
    observedAt: string(v.observedAt),
    layers: measurement(usage.layersBytes),
    writable: measurement(usage.writableBytes),
    cache: measurement(usage.cacheBytes),
    unusedCache: measurement(usage.unusedCacheBytes),
    volumes:
      usage.volumes === null
        ? null
        : array((item) => {
            const row = record(item);
            return {
              name: string(row.name),
              size: measurement(row.bytes),
              references: measurement(row.references),
            };
          })(usage.volumes),
  };
}

export function parsePublications(input: unknown) {
  const v = record(input);
  return {
    matched: count(v.matched),
    items: array((item) => {
      const row = record(item);
      return {
        id: string(row.id),
        name: string(row.name),
        state: string(row.state),
        hostPort: count(row.publicPort, 1, 65535),
        target: count(row.privatePort, 1, 65535),
        protocol: string(row.type),
        ip: row.ip === undefined ? "" : string(row.ip),
      };
    })(v.items),
  };
}

function ipv4Scope(ip: string) {
  const parts = ip.split(".").map(Number);
  if (
    parts.length !== 4 ||
    parts.some((n) => !Number.isInteger(n) || n < 0 || n > 255) ||
    parts.join(".") !== ip
  )
    return "unknown";
  const [a, b] = parts;
  if (a === 127) return "loopback";
  if (a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168))
    return "private";
  return "other";
}

export function privateBinding(engine?: {
  connected: boolean;
  publishIp?: string;
}) {
  const ip = engine?.connected ? engine.publishIp : undefined;
  return ip && ipv4Scope(ip) === "private" ? ip : undefined;
}

// A published port may speak any protocol. Never construct a browser URL from it.
export function describeAddress(ip: string, port: number) {
  if (ip === "0.0.0.0" || ip === "::")
    return { scope: "모든 인터페이스", warn: true };
  const kind = ipv4Scope(ip);
  if (ip === "::1" || kind === "loopback")
    return { scope: "호스트 내부", warn: false };
  if (kind === "unknown") return { scope: "주소 확인 필요", warn: true };
  if (kind === "private")
    return { scope: "사설 IPv4", endpoint: ip + ":" + port, warn: false };
  return { scope: "게시 범위 확인", warn: true };
}
