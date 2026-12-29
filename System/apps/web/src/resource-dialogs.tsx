import { useState } from "react";
import type { FormEvent } from "react";
import {
  parseCommand,
  parseEngine,
  parseJob,
  parseLogs,
  parseProject,
  parseUser,
  request,
  shortId,
  validateResourceName,
} from "./api";
import type { Container, Job, Session } from "./api";
import { ErrorNotice, Field, Icon, Loading, Modal } from "./components";
import { useRemote } from "./hooks";
import { privateBinding } from "./inventory";
import { Refresh, StateBadge } from "./view-components";

function BindingChoice({
  value,
  onChange,
}: {
  value: string;
  onChange: (ip: string) => void;
}) {
  const { data } = useRemote("/engine/status", parseEngine);
  const ip = privateBinding(data);
  if (!ip) return null;
  return (
    <>
      <Field label="게시 범위">
        <select value={value} onChange={(e) => onChange(e.target.value)}>
          <option value="">호스트 내부 전용 · 127.0.0.1</option>
          <option value={ip}>사설 네트워크 · {ip}</option>
        </select>
      </Field>
      {value && (
        <label className="checkbox-field">
          <input key={value} type="checkbox" required />이 주소에 도달할 수 있는
          다른 기기도 접속할 수 있습니다. 앱 인증과 방화벽 설정을 확인했습니다.
        </label>
      )}
    </>
  );
}

export type CreateKind =
  "containers" | "images" | "volumes" | "networks" | "projects" | "users";
export type ContainerAction = {
  container: Container;
  action: "start" | "stop" | "restart" | "remove";
  refresh: () => void;
};
const createMeta: Record<CreateKind, { title: string; action: string }> = {
  containers: { title: "컨테이너", action: "컨테이너 만들기" },
  images: { title: "이미지", action: "이미지 가져오기" },
  volumes: { title: "볼륨", action: "볼륨 만들기" },
  networks: { title: "네트워크", action: "네트워크 만들기" },
  projects: { title: "프로젝트", action: "프로젝트 만들기" },
  users: { title: "사용자", action: "사용자 추가" },
};
export const containerName = (container: Container) =>
  container.names[0]?.replace(/^\//, "") || shortId(container.id);
export function LogsDialog({
  container,
  onClose,
}: {
  container: Container;
  onClose: () => void;
}) {
  const [tail, setTail] = useState("100");
  const [query, setQuery] = useState("");
  const remote = useRemote(
    `/containers/${encodeURIComponent(container.id)}/logs?tail=${tail}`,
    parseLogs,
  );
  const term = query.trim().toLowerCase();
  const lines = term
    ? remote.data?.filter((line) => line.toLowerCase().includes(term))
    : remote.data;
  return (
    <Modal
      title={`${containerName(container)} · 로그`}
      description={`최근 최대 ${tail}줄 · 조회할 때마다 감사 기록이 남습니다.`}
      onClose={onClose}
      wide
    >
      <div className="modal-body">
        <div className="log-toolbar">
          <div className="log-options">
            <select
              value={tail}
              aria-label="로그 줄 수"
              onChange={(e) => setTail(e.target.value)}
            >
              {[50, 100, 250, 500, 1000].map((n) => (
                <option value={n} key={n}>
                  {n}줄
                </option>
              ))}
            </select>
            <input
              type="search"
              aria-label="로그 내용 검색"
              placeholder="로그 내용 검색"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              maxLength={128}
            />
          </div>
          <Refresh busy={remote.loading} onClick={remote.refresh} />
        </div>
        {remote.error !== undefined && (
          <ErrorNotice error={remote.error} onRetry={remote.refresh} />
        )}
        {remote.error ? null : remote.loading && !remote.data ? (
          <Loading />
        ) : (
          <pre className="log-output" tabIndex={0} aria-label="컨테이너 로그">
            {lines?.length
              ? lines.join("\n")
              : term
                ? "일치하는 로그가 없습니다."
                : "출력된 로그가 없습니다."}
          </pre>
        )}
      </div>
    </Modal>
  );
}

export function ContainerActionDialog({
  selected,
  session,
  onClose,
}: {
  selected: ContainerAction;
  session: Session;
  onClose: () => void;
}) {
  const [confirmation, setConfirmation] = useState("");
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [key] = useState(() => crypto.randomUUID());
  const [job, setJob] = useState<Job>();
  const label = {
    start: "시작",
    stop: "중지",
    restart: "재시작",
    remove: "삭제",
  }[selected.action];
  const name = containerName(selected.container);
  const destructive = selected.action !== "start";
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || (destructive && confirmation !== name)) return;
    setBusy(true);
    setError(undefined);
    try {
      const created = await request(
        `/containers/${encodeURIComponent(selected.container.id)}/actions`,
        parseJob,
        {
          method: "POST",
          body: { action: selected.action },
          csrf: session.csrfToken,
          idempotencyKey: key,
        },
      );
      setJob(created);
      selected.refresh();
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={`컨테이너 ${label}`}
      description={`대상: ${name}`}
      busy={busy}
      onClose={onClose}
    >
      <form onSubmit={submit}>
        <div className="modal-body">
          {job ? (
            <div className="notice notice-success">
              <Icon name="check" />
              <div>
                <strong>작업이 접수되었습니다</strong>
                <p>
                  작업 ID: <span className="mono">{shortId(job.id)}</span>. 실제
                  완료 여부는 작업 기록에서 확인하세요.
                </p>
                <a className="text-button" href="#jobs" onClick={onClose}>
                  작업 기록 보기
                  <Icon name="arrow" size={15} />
                </a>
              </div>
            </div>
          ) : (
            <>
              {destructive && (
                <div className="notice notice-warning">
                  <Icon name="warning" />
                  <div>
                    <strong>
                      {selected.action === "remove"
                        ? "컨테이너와 쓰기 계층이 삭제됩니다."
                        : "실행 중인 서비스가 일시 중단될 수 있습니다."}
                    </strong>
                    <p>
                      {selected.action === "remove"
                        ? "컨테이너 내부의 영속화되지 않은 데이터는 복구할 수 없습니다. 볼륨은 이 작업으로 삭제되지 않습니다."
                        : "작업을 실행하기 전에 영향을 받는 워크로드를 확인하세요."}
                    </p>
                  </div>
                </div>
              )}
              <dl className="detail-list">
                <div>
                  <dt>컨테이너 ID</dt>
                  <dd className="mono">{shortId(selected.container.id)}</dd>
                </div>
                <div>
                  <dt>현재 관측 상태</dt>
                  <dd>
                    <StateBadge state={selected.container.state} />
                  </dd>
                </div>
                <div>
                  <dt>요청 작업</dt>
                  <dd>{label}</dd>
                </div>
              </dl>
              {error !== undefined && <ErrorNotice error={error} />}
              {destructive && (
                <Field label={`확인을 위해 “${name}”을 입력하세요`}>
                  <input
                    autoComplete="off"
                    required
                    value={confirmation}
                    onChange={(event) => setConfirmation(event.target.value)}
                  />
                </Field>
              )}
            </>
          )}
        </div>
        <div className="modal-footer">
          <button
            type="button"
            className="button button-ghost"
            disabled={busy}
            onClick={onClose}
          >
            {job ? "닫기" : "취소"}
          </button>
          {!job && (
            <button
              className={`button ${destructive ? "button-danger" : "button-primary"}`}
              disabled={busy || (destructive && confirmation !== name)}
            >
              {busy ? "요청 중…" : `${label} 요청`}
            </button>
          )}
        </div>
      </form>
    </Modal>
  );
}

export function CreateDialog({
  kind,
  session,
  onClose,
  onCreated,
}: {
  kind: CreateKind;
  session: Session;
  onClose: () => void;
  onCreated: () => void;
}) {
  const [name, setName] = useState("");
  const [image, setImage] = useState("");
  const [command, setCommand] = useState("");
  const [memory, setMemory] = useState("256");
  const [cpus, setCpus] = useState("1");
  const [pidsLimit, setPidsLimit] = useState("");
  const [restartPolicy, setRestartPolicy] = useState("unless-stopped");
  const [hostPort, setHostPort] = useState("");
  const [containerPort, setContainerPort] = useState("");
  const [protocol, setProtocol] = useState("tcp");
  const [publishIp, setPublishIp] = useState("");
  const [readonly, setReadonly] = useState(true);
  const [internal, setInternal] = useState(true);
  const [description, setDescription] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState("viewer");
  const [error, setError] = useState<unknown>();
  const [validation, setValidation] = useState("");
  const [busy, setBusy] = useState(false);
  const [key] = useState(() => crypto.randomUUID());
  const [job, setJob] = useState<Job>();
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setValidation("");
    setError(undefined);
    if (kind !== "images" && !validateResourceName(name)) {
      setValidation(
        "이름은 영문·숫자로 시작하는 1~63자의 영문, 숫자, 점, 밑줄, 하이픈이어야 합니다.",
      );
      return;
    }
    let body: unknown = { name };
    let path: string = `/${kind}`;
    if (kind === "containers") {
      let args: string[];
      try {
        args = parseCommand(command);
      } catch {
        setValidation(
          '실행 명령은 ["프로그램", "인수"] 형태의 JSON 문자열 배열로 입력하세요.',
        );
        return;
      }
      if (Boolean(hostPort) !== Boolean(containerPort)) {
        setValidation("호스트 포트와 컨테이너 포트를 함께 입력하세요.");
        return;
      }
      body = {
        name,
        image: image.trim(),
        command: args,
        memoryMiB: Number(memory),
        cpus: Number(cpus),
        restartPolicy,
        ...(pidsLimit ? { pidsLimit: Number(pidsLimit) } : {}),
        readonlyRootfs: readonly,
        ports: hostPort
          ? [
              {
                hostPort: Number(hostPort),
                ...(publishIp ? { hostIp: publishIp } : {}),
                containerPort: Number(containerPort),
                protocol,
              },
            ]
          : [],
      };
    }
    if (kind === "images") {
      body = { image: image.trim() };
      path = "/images/pulls";
    }
    if (kind === "networks") body = { name, internal };
    if (kind === "projects") body = { name, description };
    if (kind === "users") body = { username: name, password, role };
    setBusy(true);
    try {
      if (kind === "projects" || kind === "users") {
        await request(
          path,
          (input) => {
            if (kind === "users") parseUser(input);
            else parseProject(input);
            return null;
          },
          { method: "POST", body, csrf: session.csrfToken },
        );
        setPassword("");
        onCreated();
      } else {
        const created = await request(path, parseJob, {
          method: "POST",
          body,
          csrf: session.csrfToken,
          idempotencyKey: key,
        });
        setJob(created);
      }
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
    }
  }
  const meta = createMeta[kind];
  return (
    <Modal
      title={meta.action || meta.title}
      description="실행 대상: 현재 로컬 호스트"
      onClose={job ? onCreated : onClose}
      busy={busy}
      wide={kind === "containers"}
    >
      <form onSubmit={submit}>
        <div className="modal-body">
          {job ? (
            <div className="notice notice-success">
              <Icon name="check" />
              <div>
                <strong>작업을 접수했습니다</strong>
                <p>실제 완료 상태는 작업 기록에서 확인하세요.</p>
                <p className="mono">{shortId(job.id)}</p>
                <a className="text-button" href="#jobs" onClick={onCreated}>
                  작업 기록으로 이동
                  <Icon name="arrow" size={15} />
                </a>
              </div>
            </div>
          ) : (
            <>
              {error !== undefined && <ErrorNotice error={error} />}
              {validation && (
                <p role="alert" className="form-error">
                  {validation}
                </p>
              )}
              {kind !== "images" && (
                <Field
                  label={kind === "users" ? "사용자 이름" : "이름"}
                  hint="영문, 숫자, 점, 밑줄, 하이픈 · 최대 63자"
                >
                  <input
                    autoFocus
                    required
                    value={name}
                    minLength={kind === "users" ? 3 : 1}
                    maxLength={63}
                    pattern="[a-zA-Z0-9][a-zA-Z0-9_.-]*"
                    onChange={(event) => setName(event.target.value)}
                  />
                </Field>
              )}
              {(kind === "images" || kind === "containers") && (
                <Field
                  label="이미지 참조"
                  hint="레지스트리와 태그 또는 다이제스트를 명시하는 것을 권장합니다."
                >
                  <input
                    required
                    autoFocus={kind === "images"}
                    maxLength={512}
                    placeholder="예: nginx:stable"
                    value={image}
                    onChange={(event) => setImage(event.target.value)}
                  />
                </Field>
              )}
              {kind === "containers" && (
                <>
                  <Field
                    label="실행 명령 (선택)"
                    hint="비워 두면 이미지 기본 명령을 사용합니다. 셸 문자열 대신 JSON 문자열 배열을 입력하세요."
                  >
                    <input
                      className="mono"
                      placeholder={'["nginx", "-g", "daemon off;"]'}
                      value={command}
                      onChange={(event) => setCommand(event.target.value)}
                    />
                  </Field>
                  <div className="form-columns">
                    <Field label="메모리 제한 (MiB)">
                      <input
                        required
                        type="number"
                        min="16"
                        max="16384"
                        value={memory}
                        onChange={(event) => setMemory(event.target.value)}
                      />
                    </Field>
                    <Field label="CPU 제한 (코어)">
                      <input
                        required
                        type="number"
                        min="0.1"
                        max="16"
                        step="0.1"
                        value={cpus}
                        onChange={(event) => setCpus(event.target.value)}
                      />
                    </Field>
                  </div>
                  <div className="form-columns">
                    <Field label="재시작 정책">
                      <select
                        value={restartPolicy}
                        onChange={(e) => setRestartPolicy(e.target.value)}
                      >
                        <option value="unless-stopped">
                          직접 중지할 때까지
                        </option>
                        <option value="on-failure">오류 종료 시</option>
                        <option value="always">항상 재시작</option>
                        <option value="no">자동 재시작 안 함</option>
                      </select>
                    </Field>
                    <Field label="프로세스 수 제한 (선택)">
                      <input
                        type="number"
                        min="16"
                        max="4096"
                        placeholder="기본값 유지"
                        value={pidsLimit}
                        onChange={(e) => setPidsLimit(e.target.value)}
                      />
                    </Field>
                  </div>
                  <fieldset className="port-fields">
                    <legend>포트 게시 (선택)</legend>
                    <p>기본값은 호스트 내부 전용(127.0.0.1)입니다.</p>
                    {hostPort && (
                      <BindingChoice
                        value={publishIp}
                        onChange={setPublishIp}
                      />
                    )}
                    <div className="form-columns three-columns">
                      <Field label="호스트 포트">
                        <input
                          type="number"
                          min="1024"
                          max="65535"
                          placeholder="8080"
                          value={hostPort}
                          onChange={(event) => {
                            setHostPort(event.target.value);
                            setPublishIp("");
                          }}
                        />
                      </Field>
                      <Field label="컨테이너 포트">
                        <input
                          type="number"
                          min="1"
                          max="65535"
                          placeholder="80"
                          value={containerPort}
                          onChange={(event) => {
                            setContainerPort(event.target.value);
                            setPublishIp("");
                          }}
                        />
                      </Field>
                      <Field label="프로토콜">
                        <select
                          value={protocol}
                          onChange={(event) => {
                            setProtocol(event.target.value);
                            setPublishIp("");
                          }}
                        >
                          <option value="tcp">TCP</option>
                          <option value="udp">UDP</option>
                        </select>
                      </Field>
                    </div>
                  </fieldset>
                  <label className="checkbox-field">
                    <input
                      type="checkbox"
                      checked={readonly}
                      onChange={(event) => setReadonly(event.target.checked)}
                    />
                    <span>
                      <strong>루트 파일시스템을 읽기 전용으로 사용</strong>
                      <small>
                        이미지가 쓰기 가능한 루트 파일시스템을 요구하면 실행이
                        실패할 수 있습니다.
                      </small>
                    </span>
                  </label>
                  <div className="info-line">
                    <Icon name="shield" size={16} />
                    호스트 경로·Docker 소켓·특권 모드는 이 화면에서 허용되지
                    않습니다.
                  </div>
                </>
              )}
              {kind === "networks" && (
                <label className="checkbox-field">
                  <input
                    type="checkbox"
                    checked={internal}
                    onChange={(event) => setInternal(event.target.checked)}
                  />
                  <span>
                    <strong>내부 전용 네트워크</strong>
                    <small>네트워크의 외부 연결을 제한합니다.</small>
                  </span>
                </label>
              )}
              {kind === "projects" && (
                <Field
                  label="프로젝트 설명 (선택)"
                  hint="현재는 관리 기록만 생성하며 워크로드를 배포하지 않습니다."
                >
                  <textarea
                    rows={4}
                    maxLength={2000}
                    value={description}
                    onChange={(event) => setDescription(event.target.value)}
                  />
                </Field>
              )}
              {kind === "users" && (
                <>
                  <Field
                    label="초기 비밀번호"
                    hint="12자 이상. 사용자에게 안전한 경로로 직접 전달하세요."
                  >
                    <input
                      required
                      type="password"
                      minLength={12}
                      maxLength={256}
                      autoComplete="new-password"
                      value={password}
                      onChange={(event) => setPassword(event.target.value)}
                    />
                  </Field>
                  <Field label="역할">
                    <select
                      value={role}
                      onChange={(event) => setRole(event.target.value)}
                    >
                      <option value="viewer">조회자 — 상태 조회</option>
                      <option value="operator">
                        운영자 — 프로젝트 기록 관리 · Docker 조회
                      </option>
                      <option value="admin">
                        관리자 — 리소스 및 사용자 관리
                      </option>
                    </select>
                  </Field>
                  <div className="notice notice-warning">
                    <Icon name="shield" />
                    <p>
                      관리자는 이 장비의 컨테이너를 실행하고 다른 사용자를
                      추가할 수 있습니다.
                    </p>
                  </div>
                </>
              )}
            </>
          )}
        </div>
        <div className="modal-footer">
          <button
            type="button"
            className="button button-ghost"
            disabled={busy}
            onClick={job ? onCreated : onClose}
          >
            {job ? "닫기" : "취소"}
          </button>
          {!job && (
            <button className="button button-primary" disabled={busy}>
              {busy
                ? "요청 중…"
                : kind === "images"
                  ? "가져오기 요청"
                  : kind === "users"
                    ? "사용자 추가"
                    : "생성 요청"}
              <Icon name="arrow" size={16} />
            </button>
          )}
        </div>
      </form>
    </Modal>
  );
}
