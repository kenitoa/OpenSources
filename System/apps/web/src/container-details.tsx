import {
  ApiError,
  boolean,
  formatBytes,
  formatDate,
  number,
  record,
  string,
} from "./api";
import type { Container } from "./api";
import { ErrorNotice, Loading, Modal } from "./components";
import { useRemote } from "./hooks";
import { Refresh, StateBadge } from "./view-components";

export function parseDetails(input: unknown, id: string) {
  const v = record(input);
  if (v.id !== id)
    throw new ApiError(
      "INVALID_RESPONSE",
      "선택한 컨테이너와 응답이 일치하지 않습니다.",
      502,
    );
  const usage = v.usage ? record(v.usage) : {};
  return {
    state: string(v.state),
    health: v.health === undefined ? "" : string(v.health),
    startedAt: v.startedAt === undefined ? "" : string(v.startedAt),
    finishedAt: v.finishedAt === undefined ? "" : string(v.finishedAt),
    restarts: number(v.restarts),
    exitCode: number(v.exitCode),
    oomKilled: boolean(v.oomKilled),
    policy: string(v.restartPolicy),
    readOnly: boolean(v.readOnly),
    volumes: number(v.volumes),
    memory: number(v.memoryBytes),
    cpu: number(v.nanoCPUs) / 1e9,
    pids: number(v.pidsLimit),
    used:
      usage.memoryBytes === undefined ? undefined : number(usage.memoryBytes),
    processes: usage.pids === undefined ? undefined : number(usage.pids),
  };
}

function observedTime(raw: string) {
  return !raw || raw.startsWith("0001-") ? "기록 없음" : formatDate(raw);
}

export function ContainerDetails({
  container,
  onClose,
}: {
  container: Container;
  onClose: () => void;
}) {
  const remote = useRemote(
    `/containers/${container.id}/details`,
    (input) => parseDetails(input, container.id),
    10000,
  );
  const d = remote.data;
  return (
    <Modal
      title={`${container.names[0]?.replace(/^\//, "") || container.id.slice(0, 12)} · 상세 정보`}
      description={container.image}
      onClose={onClose}
      wide
    >
      <div className="modal-body">
        <div className="log-toolbar">
          <span className="mono">{container.id.slice(0, 12)}</span>
          <Refresh busy={remote.loading} onClick={remote.refresh} />
        </div>
        {remote.error !== undefined ? (
          <ErrorNotice error={remote.error} onRetry={remote.refresh} />
        ) : !d ? (
          <Loading />
        ) : (
          <>
            {d.oomKilled && (
              <div className="notice notice-warning">
                메모리 부족으로 종료된 기록이 있습니다. 메모리 제한과 호스트
                여유 공간을 확인하세요.
              </div>
            )}
            <dl className="detail-list">
              <div>
                <dt>프로세스 상태</dt>
                <dd>
                  <StateBadge state={d.state} />
                </dd>
              </div>
              <div>
                <dt>Docker 상태 검사</dt>
                <dd>
                  {d.health ? (
                    <StateBadge state={d.health} />
                  ) : (
                    "보고된 검사 결과 없음"
                  )}
                </dd>
              </div>
              <div>
                <dt>마지막 시작</dt>
                <dd>{observedTime(d.startedAt)}</dd>
              </div>
              <div>
                <dt>마지막 종료</dt>
                <dd>
                  {observedTime(d.finishedAt)}
                  {["dead", "exited"].includes(d.state) &&
                    ` · 코드 ${d.exitCode}`}
                </dd>
              </div>
              <div>
                <dt>재시작 횟수 · 정책</dt>
                <dd>
                  {d.restarts}회 · {d.policy || "없음"}
                </dd>
              </div>
              <div>
                <dt>메모리 사용량 / 제한</dt>
                <dd>
                  {d.used === undefined ? "—" : formatBytes(d.used)} /{" "}
                  {d.memory > 0 ? formatBytes(d.memory) : "미지정"}
                </dd>
              </div>
              <div>
                <dt>프로세스 수 / 제한</dt>
                <dd>
                  {d.processes ?? "—"} / {d.pids > 0 ? d.pids : "미지정"}
                </dd>
              </div>
              <div>
                <dt>CPU 제한 (NanoCPUs)</dt>
                <dd>{d.cpu > 0 ? `${d.cpu}코어` : "미지정"}</dd>
              </div>
              <div>
                <dt>루트 파일 시스템</dt>
                <dd>{d.readOnly ? "읽기 전용" : "쓰기 가능"}</dd>
              </div>
              <div>
                <dt>연결된 Docker 볼륨</dt>
                <dd>{d.volumes}개</dd>
              </div>
            </dl>
            <small>
              10초마다 갱신 · 실행 중인 컨테이너의 사용량을 확인할 수 없으면 —
              로 표시합니다.
            </small>
          </>
        )}
      </div>
    </Modal>
  );
}
