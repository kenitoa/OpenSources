import { ApiError, array, boolean, errorMessage, formatBytes, number, parseCapacity, record, string } from "./api";
import { Badge } from "./components";

export const maxComposeBytes = 48 * 1024;
const utf8 = new TextEncoder();
export type ComposeFormat = "auto" | "json" | "yaml";
export function composeFormat(source: string, mode: ComposeFormat) {
  const text = source.trimStart();
  if (mode !== "auto") return mode;
  return text === "" || text.startsWith("{") || text.startsWith("[") ? "json" : "yaml";
}

export function previewText(source: string, format: ComposeFormat) {
  if (source.length > maxComposeBytes || utf8.encode(source).byteLength > maxComposeBytes)
    throw new ApiError("COMPOSE_SIZE", "", 400);
  if (composeFormat(source, format) === "json") {
    if (!source.trimStart().startsWith("{")) throw new ApiError("INVALID_INPUT", "", 400);
    return source;
  }
  // Leave space for the sequence, review hash and action on a later deployment.
  const encoded = JSON.stringify(source);
  if (utf8.encode(encoded).byteLength > 64 * 1024 - 256)
    throw new ApiError("COMPOSE_TRANSPORT_SIZE", "", 400);
  return encoded;
}

const messages: Record<string, string> = {
  INVALID_INPUT: "인용 부호와 쉼표를 확인하고 JSON 객체 한 개를 입력하세요.",
  COMPOSE_FORMAT: "지원하는 소문자 필드와 값 형식을 확인하세요. privileged, build, 외부 파일, 임의 재시작 정책은 지원하지 않습니다.",
  COMPOSE_YAML: "들여쓰기와 인용 부호를 확인하세요. YAML 문서 한 개만 지원하며 앵커, 별칭, 병합, 사용자 태그는 허용하지 않습니다.",
  COMPOSE_YAML_MEMORY: "mem_limit에 128m 또는 1g처럼 정수 MiB 단위로 환산되는 한도를 입력하세요. x-dotger-memory-mib와 함께 쓸 수 없습니다.",
  COMPOSE_SECRET: "비밀번호, 토큰, 키와 외부 설정 파일을 제외하세요. 이 가져오기 방식은 비밀 정보 주입을 지원하지 않습니다.",
  COMPOSE_TRANSPORT_SIZE: "전송할 YAML이 요청 크기 제한을 초과합니다. 주석과 불필요한 줄바꿈을 줄여 주세요.",
  COMPOSE_PUBLISH_IP: "host_ip를 생략하거나 127.0.0.1 또는 이 장비에 등록된 사설 IPv4 주소를 사용하세요.",
  COMPOSE_REVIEW_REQUIRED: "구성을 다시 검사하고 포트의 접근 범위를 확인해 주세요.",
  COMPOSE_DUPLICATE: "같은 객체 안에 중복된 키가 있습니다. 각 항목은 한 번만 선언하세요.",
  COMPOSE_SIZE: "공백을 포함한 원본과 저장용 JSON 모두 48 KiB 이내여야 합니다.",
  COMPOSE_COUNTS: "서비스는 1~16개, 볼륨은 최대 16개까지 등록할 수 있습니다.",
  COMPOSE_NAME: "서비스 이름은 영문 소문자로 시작하며 최대 40자입니다. 이미지 이름도 확인하세요.",
  COMPOSE_RESOURCES: "서비스마다 메모리 16 MiB 이상과 cpus 0.1 이상을 지정하세요. 합계 한도는 16 GiB와 16 CPU입니다.",
  COMPOSE_PORT_CONFLICT: "동일 프로토콜에서 호스트 포트가 중복됩니다. published 값을 변경하세요.",
  RESOURCE_CONFLICT: "다른 컨테이너가 호스트 포트나 리소스를 사용하고 있습니다. 구성을 불러와 다시 검사하고 충돌한 호스트 포트를 변경하세요.",
  COMPOSE_PORT: "protocol은 tcp 또는 udp, published는 1024~65535, target은 1~65535 사이여야 합니다.",
  COMPOSE_VOLUME: "선언한 볼륨 이름과 컨테이너의 절대 경로를 확인하세요. 같은 경로에 두 번 연결할 수 없습니다.",
  COMPOSE_DEPENDENCY: "depends_on의 중복, 누락된 서비스, 자기 참조 또는 순환 관계를 확인하세요.",
  COMPOSE_SERVICE_LIMIT: "서비스별 명령 인자와 환경 변수는 각각 64개, 포트·볼륨·의존 서비스는 각각 16개까지 지원합니다.",
  COMPOSE_COMMAND: "명령 인자는 4 KiB 이내여야 합니다. 변수 치환과 제어 문자는 허용하지 않습니다.",
  COMPOSE_ENVIRONMENT: "환경 변수 이름과 값을 확인하세요. 변수 치환과 제어 문자는 허용하지 않습니다.",
  COMPOSE_REVIEW_CHANGED: "검토한 구성과 제출한 구성이 다릅니다. 구성을 다시 검사하세요.",
  COMPOSE_NOT_APPLIED: "성공한 배포가 없습니다. 아래 이력에서 이전 구성을 선택할 수 있습니다.",
  COMPOSE_UNAVAILABLE: "호스트의 Compose 실행기가 꺼져 있습니다. 장비 관리자에게 활성화를 요청하세요.",
  COMPOSE_VALIDATION_FAILED: "호스트에서 구성을 검증하지 못했습니다. 설치된 Compose 플러그인과 버전을 확인하세요.",
  COMPOSE_POLICY_DENIED: "호스트의 이미지 레지스트리 허용 목록과 자원 한도를 확인하세요.",
  DENIED_EXTERNAL_RESOURCE: "같은 이름의 외부 리소스가 있습니다. 관리 대상과 소유권을 확인하세요.",
  CONFLICT: "프로젝트 상태가 달라졌습니다. 최신 작업 결과를 확인하고 구성을 다시 검사하세요.",
};

export function composeError(reason: unknown) {
  if (reason instanceof ApiError && Object.hasOwn(messages, reason.code)) return messages[reason.code];
  return errorMessage(reason);
}

function invalidResponse(): never {
  throw new ApiError("INVALID_RESPONSE", "구성 검토 결과를 확인할 수 없습니다.", 502);
}

export function sequenceNumber(value: unknown) {
  const sequence = number(value);
  return Number.isSafeInteger(sequence) && sequence >= 0 ? sequence : invalidResponse();
}

function parseService(input: unknown) {
  const value = record(input);
  const change = string(value.change);
  if (change !== "added" && change !== "changed" && change !== "unchanged") invalidResponse();
  return {
    name: string(value.name), change, image: string(value.image),
    cpus: number(value.cpus), memoryMiB: number(value.memoryMiB), readOnly: boolean(value.readOnly),
    dependsOn: array(string)(value.dependsOn ?? []),
    ports: array((item) => {
      const port = record(item);
      return { published: number(port.published), target: number(port.target), protocol: string(port.protocol),
        hostIP: port.host_ip === undefined ? "127.0.0.1" : string(port.host_ip) || "127.0.0.1" };
    })(value.ports ?? []),
    mounts: array((item) => {
      const mount = record(item);
      return { source: string(mount.source), target: string(mount.target), readOnly: boolean(mount.read_only ?? false) };
    })(value.mounts ?? []),
  };
}

export function parsePreview(input: unknown) {
  const value = record(input);
  const expectedSequence = sequenceNumber(value.expectedSequence);
  const appliedSequence = sequenceNumber(value.appliedSequence);
  const definitionHash = string(value.definitionHash);
  const services = array(parseService)(value.services);
  const hasPorts = services.some((service) => service.ports.length > 0);
  const portsChecked = value.portsChecked === undefined ? false : boolean(value.portsChecked);
  const portConflicts = array((item) => {
    const row = record(item);
    const conflict = {
      service: string(row.service), hostIP: string(row.hostIp), published: number(row.published),
      protocol: string(row.protocol), container: string(row.container),
    };
    if (!portsChecked || !services.some((service) => service.name === conflict.service &&
      service.ports.some((p) => p.hostIP === conflict.hostIP && p.published === conflict.published && p.protocol === conflict.protocol)))
      invalidResponse();
    return conflict;
  })(value.portConflicts ?? []);
  if (appliedSequence > expectedSequence || !/^[0-9a-f]{64}$/.test(definitionHash) ||
      services.length < 1 || services.length > 16) invalidResponse();
  return {
    definitionHash, expectedSequence, appliedSequence, services, hasPorts, portsChecked, portConflicts,
    hostMemory: parseCapacity(value.hostMemory),
    dataDisk: parseCapacity(value.dataDisk),
    published: services.some((service) => service.ports.some((p) => p.hostIP !== "127.0.0.1")),
    removedServices: array(string)(value.removedServices ?? []),
    removedVolumes: array(string)(value.removedVolumes ?? []),
  };
}

export type Preview = ReturnType<typeof parsePreview>;

export function ComposeReview({ preview }: { preview: Preview }) {
  const { services, appliedSequence, removedServices, removedVolumes } = preview;
  const cpus = services.reduce((sum, service) => sum + service.cpus, 0);
  const memory = services.reduce((sum, service) => sum + service.memoryMiB, 0);
  const { hostMemory, dataDisk } = preview;
  return <section className="compose-review" aria-label="구성 검토 결과">
    <header>
      <h3>{appliedSequence ? `마지막 성공 배포 #${appliedSequence}과 비교` : "첫 배포 구성"}</h3>
      <strong>{services.length}개 서비스 · {cpus.toLocaleString("ko-KR")} CPU · {memory.toLocaleString("ko-KR")} MiB</strong>
    </header>
    {(hostMemory || dataDisk) && <p>검사 시점의 여유 공간 · 메모리 {hostMemory ? formatBytes(hostMemory.available) : "미측정"} · 데이터 디스크 {dataDisk ? formatBytes(dataDisk.available) : "미측정"}</p>}
    {hostMemory && memory * 1024 * 1024 > hostMemory.available && <p className="notice notice-warning">
      서비스 메모리 한도 합계가 현재 가용 메모리를 넘습니다. 한도는 예약량과 다릅니다. 기존 서비스를 함께 실행할 수 있는지 확인하세요.
    </p>}
    {dataDisk && dataDisk.available <= dataDisk.total / 10 && <p className="notice notice-warning">
      데이터 디스크의 여유가 10% 이하입니다. 이미지와 볼륨에 필요한 공간을 확인하세요.
    </p>}
    {removedServices.length > 0 && <p className="notice notice-warning">제거될 수 있는 서비스 · {removedServices.join(", ")}</p>}
    {removedVolumes.length > 0 && <p className="notice">구성에서 제외되는 볼륨 · {removedVolumes.join(", ")} (데이터 유지)</p>}
    {preview.published && <p role="alert" className="notice notice-warning">이 포트는 사설 IP에서 열립니다. 해당 주소로 연결할 수 있는 다른 장비도 접근할 수 있으므로 방화벽과 서비스 인증을 확인하세요.</p>}
    {preview.hasPorts && (preview.portConflicts.length > 0 ? <div role="alert" className="notice notice-error">
      <strong>다른 컨테이너가 사용 중인 포트가 있습니다.</strong>
      {preview.portConflicts.map((p) => <div key={p.published + p.protocol}>
        {p.service} · {p.hostIP}:{p.published}/{p.protocol} · 사용 중인 컨테이너 {p.container || "이름 미확인"}
      </div>)}
      기존 컨테이너는 유지됩니다. 호스트 포트를 변경한 뒤 구성을 다시 검사하세요.
    </div> : preview.portsChecked ?
      <p>현재 다른 Docker 컨테이너와 충돌하는 포트가 없습니다. 호스트의 다른 프로그램과 검사 후 생긴 변경은 별도로 확인하세요.</p> :
      <p role="alert" className="notice notice-warning">Docker에 연결할 수 없거나 포트 목록을 읽지 못했습니다. 배포 전에 호스트 포트가 사용 중인지 직접 확인하세요.</p>)}
    <ul>{services.map((service) => <li key={service.name}>
      <div>
        <strong>{service.name}</strong>
        <Badge tone={service.change === "added" ? "good" : service.change === "changed" ? "info" : "neutral"}>
          {service.change === "added" ? "추가" : service.change === "changed" ? "변경" : "동일"}
        </Badge>
        <span className="mono">{service.image}</span>
      </div>
      <small>{service.cpus} CPU · {service.memoryMiB} MiB · 루트 {service.readOnly ? "읽기 전용" : "쓰기 허용"}</small>
      {service.dependsOn.length > 0 && <small>먼저 시작할 서비스 · {service.dependsOn.join(", ")}</small>}
      {service.ports.map((p) => <small key={p.published + p.protocol}>{p.hostIP}:{p.published} → {p.target}/{p.protocol}</small>)}
      {service.mounts.map((v) => <small key={v.target}>{v.source} → {v.target} · {v.readOnly ? "읽기 전용" : "쓰기 허용"}</small>)}
    </li>)}</ul>
    <small>저장된 구성과 비교한 결과입니다. 호스트 정책과 실제 실행 가능 여부는 배포 시 확인합니다.</small>
    {services.some((s) => !/@sha256:[a-f0-9]{64}$/.test(s.image)) &&
      <small>고정하지 않은 이미지는 같은 태그로 다시 배포해도 내용이 달라질 수 있습니다.</small>}
  </section>;
}
