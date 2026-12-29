import { useRef, useState } from "react";
import {
  array,
  boolean,
  errorMessage,
  formatDate,
  number,
  record,
  request,
  string,
} from "./api";
import type { Session } from "./api";
import type { Device } from "./fleet-page";
import { ErrorNotice, Field, Loading } from "./components";
import { useRemote } from "./hooks";
import { StateBadge } from "./view-components";

type Target = {
  deviceId: string;
  generation: number;
  targetId: string;
  state: string;
};
type Rollout = {
  id: string;
  name: string;
  operation: string;
  state: string;
  revision: number;
  batch: number;
  observeUntil: string;
  errorCode?: string;
  targets: Target[];
};
export function parseRollout(input: unknown): Rollout {
  const v = record(input);
  return {
    id: string(v.id),
    name: string(v.name),
    operation: string(v.operation),
    state: string(v.state),
    revision: number(v.revision),
    batch: number(v.batch),
    observeUntil: string(v.observeUntil),
    errorCode: typeof v.errorCode === "string" ? v.errorCode : undefined,
    targets: array((input) => {
      const t = record(input);
      return {
        deviceId: string(t.deviceId),
        generation: number(t.generation),
        targetId: typeof t.targetId === "string" ? t.targetId : "",
        state: string(t.state),
      };
    })(v.targets),
  };
}

export function targetCurrent(
  target: Target,
  devices: Device[],
  operation: string,
) {
  const device = devices.find((d) => d.id === target.deviceId);
  if (
    !device ||
    !device.online ||
    device.status !== "active" ||
    device.generation !== target.generation
  )
    return false;
  if (operation === "inventory.refresh") return true;
  if (operation === "compose.apply" || operation === "os.update")
    return /^[a-f0-9]{64}$/.test(target.targetId);
  return (
    device.inventory.engineConnected &&
    device.inventory.containers.some(
      (c) => c.managed && c.id === target.targetId,
    )
  );
}
export function FleetRollouts({
  session,
  devices,
  unavailable,
}: {
  session: Session;
  devices: Device[];
  unavailable: boolean;
}) {
  const health = useRemote(
    "/fleet/operational-summary",
    (input) => {
      const v = record(input);
      return {
        devices: number(v.devices),
        online: number(v.online),
        queued: number(v.queued),
        unknown: number(v.unknown),
        oldestQueuedSeconds: number(v.oldestQueuedSeconds),
        deploymentEnabled: boolean(v.deploymentEnabled),
      };
    },
    10000,
  );
  const [cursor, setCursor] = useState("");
  const rollouts = useRemote(
    `/fleet/rollouts?limit=10${cursor ? `&cursor=${cursor}` : ""}`,
    (input) => {
      const v = record(input);
      return {
        items: array(parseRollout)(v.items),
        nextCursor: string(v.nextCursor),
      };
    },
    5000,
  );
  const [name, setName] = useState("");
  const [operation, setOperation] = useState("inventory.refresh");
  const [targets, setTargets] = useState<Record<string, Target>>({});
  const [batchSize, setBatchSize] = useState(5);
  const [observeSeconds, setObserveSeconds] = useState(30);
  const [timeoutSeconds, setTimeoutSeconds] = useState(1800);
  const [reviewed, setReviewed] = useState("");
  const deployment = operation === "compose.apply" || operation === "os.update";
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const intent = useRef<{ value: string; key: string } | undefined>(undefined);
  const selected = Object.values(targets);
  const targetKey = JSON.stringify([
    name,
    operation,
    batchSize,
    observeSeconds,
    timeoutSeconds,
    selected,
  ]);
  const invalid =
    unavailable || selected.some((t) => !targetCurrent(t, devices, operation));
  const canSave =
    selected.length > 0 &&
    !invalid &&
    (!deployment ||
      (health.data?.deploymentEnabled &&
        !health.error &&
        reviewed === targetKey));
  async function create() {
    if (!canSave || busy) return;
    setBusy(true);
    setError(undefined);
    setNotice("");
    try {
      const selection = selected.map((t) => ({
        deviceId: t.deviceId,
        generation: t.generation,
        targetId: operation === "inventory.refresh" ? "" : t.targetId,
      }));
      const body = {
        name,
        operation,
        targets: selection,
        canary: 1,
        batchSize,
        observeSeconds,
        timeoutSeconds,
      };
      const value = JSON.stringify(body);
      if (intent.current?.value !== value)
        intent.current = { value, key: crypto.randomUUID() };
      const result = await request("/fleet/rollouts", parseRollout, {
        method: "POST",
        csrf: session.csrfToken,
        body: { ...body, idempotencyKey: intent.current.key },
      });
      intent.current = undefined;
      setNotice(
        `계획을 저장했습니다: ${result.name}. 첫 배치 승인 후 실행됩니다.`,
      );
      setTargets({});
      setReviewed("");
      rollouts.refresh();
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
    }
  }
  async function act(r: Rollout, action: string) {
    setBusy(true);
    setError(undefined);
    setNotice("");
    try {
      await request(`/fleet/rollouts/${r.id}/actions`, parseRollout, {
        method: "POST",
        csrf: session.csrfToken,
        body: { action, revision: r.revision },
      });
      rollouts.refresh();
    } catch (reason) {
      setError(reason);
      rollouts.refresh();
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel compose-editor-panel">
      <div className="panel-header">
        <div>
          <h2>단계별 장비 작업</h2>
          <p>
            첫 장비의 결과·새 상태 보고·관찰 시간을 확인한 뒤 다음 배치를
            승인합니다.
          </p>
        </div>
      </div>
      {!!health.error && (
        <ErrorNotice error={health.error} onRetry={health.refresh} />
      )}
      {health.data && !health.error && (
        <div className="notice" role="status">
          장비 {health.data.online}/{health.data.devices} 온라인 · 대기{" "}
          {health.data.queued} · 결과 불명 {health.data.unknown} · 가장 오래된
          대기 {health.data.oldestQueuedSeconds}초
        </div>
      )}
      <form
        className="compose-form"
        onSubmit={(e) => {
          e.preventDefault();
          void create();
        }}
      >
        <div className="three-columns">
          <Field label="계획 이름">
            <input
              required
              maxLength={80}
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </Field>
          <Field label="장비 작업">
            <select
              value={operation}
              onChange={(e) => {
                setOperation(e.target.value);
                setTargets({});
                setReviewed("");
              }}
            >
              <option value="inventory.refresh">장비 목록 갱신</option>
              <option value="container.restart">컨테이너 재시작</option>
              <option value="container.start">컨테이너 시작</option>
              <option value="container.stop">컨테이너 중지</option>
              {health.data?.deploymentEnabled && (
                <>
                  <option value="compose.apply">
                    등록한 애플리케이션 배포
                  </option>
                  <option value="os.update">등록한 OS 업데이트</option>
                </>
              )}
            </select>
          </Field>
          <Field label="후속 배치 크기">
            <input
              type="number"
              required
              min={1}
              max={100}
              value={batchSize}
              onChange={(e) => setBatchSize(Number(e.target.value))}
            />
          </Field>
        </div>
        <Field label="배치 관찰 시간 · 초">
          <input
            type="number"
            required
            min={30}
            max={3600}
            value={observeSeconds}
            onChange={(e) => setObserveSeconds(Number(e.target.value))}
          />
        </Field>
        <Field label="배치 실행 제한 · 초">
          <input
            type="number"
            required
            min={60}
            max={86400}
            value={timeoutSeconds}
            onChange={(e) => setTimeoutSeconds(Number(e.target.value))}
          />
        </Field>
        <div className="table-scroll">
          <table className="deployment-table">
            <thead>
              <tr>
                <th>선택</th>
                <th>장비 · 현재 페이지</th>
                <th>대상</th>
              </tr>
            </thead>
            <tbody>
              {devices.map((d) => (
                <tr key={d.id}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`${d.name} 배포 대상 선택`}
                      disabled={
                        (!d.online || d.status !== "active") && !targets[d.id]
                      }
                      checked={!!targets[d.id]}
                      onChange={(e) =>
                        setTargets((old) => {
                          const next = { ...old };
                          if (e.target.checked)
                            next[d.id] = {
                              deviceId: d.id,
                              generation: d.generation,
                              targetId: "",
                              state: "",
                            };
                          else delete next[d.id];
                          return next;
                        })
                      }
                    />
                  </td>
                  <td>
                    {d.name} · 세대 {d.generation}
                  </td>
                  <td>
                    {operation === "inventory.refresh" ? (
                      "장비 목록"
                    ) : deployment ? (
                      <input
                        className="mono"
                        aria-label={`${d.name} 승인된 배포 SHA-256`}
                        pattern="[a-f0-9]{64}"
                        maxLength={64}
                        disabled={!targets[d.id]}
                        required={!!targets[d.id]}
                        value={targets[d.id]?.targetId ?? ""}
                        onChange={(e) =>
                          setTargets((old) => ({
                            ...old,
                            [d.id]: {
                              ...old[d.id],
                              targetId: e.target.value.trim(),
                            },
                          }))
                        }
                      />
                    ) : (
                      <select
                        aria-label={`${d.name} 컨테이너`}
                        disabled={!targets[d.id]}
                        required={!!targets[d.id]}
                        value={targets[d.id]?.targetId ?? ""}
                        onChange={(e) =>
                          setTargets((old) => ({
                            ...old,
                            [d.id]: { ...old[d.id], targetId: e.target.value },
                          }))
                        }
                      >
                        <option value="">컨테이너 선택</option>
                        {d.inventory.containers
                          .filter((c) => c.managed)
                          .map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.name} · {c.id.slice(0, 12)}
                            </option>
                          ))}
                      </select>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {deployment && (
          <label className="checkbox-field">
            <input
              type="checkbox"
              required
              checked={reviewed === targetKey}
              onChange={(e) => setReviewed(e.target.checked ? targetKey : "")}
            />
            <span>
              각 장비에 등록된 배포의 SHA-256과 현재 버전을 확인했습니다. 실행
              승인 후 서비스가 다시 시작되며 OS 업데이트는 장비를 재부팅합니다.
            </span>
          </label>
        )}
        {selected.length > 0 && invalid && (
          <p role="status">
            현재 목록의 온라인 장비와 대상, 등록 세대 및 입력값을 다시
            확인하세요.
          </p>
        )}
        {selected.length > 0 && (
          <div>
            <button
              className="button button-small button-ghost"
              type="button"
              onClick={() => {
                setTargets({});
                setReviewed("");
              }}
            >
              대상 선택 초기화
            </button>
          </div>
        )}
        <p>
          선택 {selected.length}대 · 첫 배치 1대 · 계획 저장 후 별도 실행 승인
        </p>
        <div>
          <button
            className="button button-primary"
            type="submit"
            disabled={busy || !canSave}
          >
            단계별 작업 계획 저장
          </button>
        </div>
      </form>
      {!!error && (
        <div className="notice notice-error" role="alert">
          {errorMessage(error)}
        </div>
      )}
      {notice && (
        <div className="notice" role="status">
          {notice}
        </div>
      )}
      {!!rollouts.error && (
        <ErrorNotice error={rollouts.error} onRetry={rollouts.refresh} />
      )}
      {rollouts.error ? null : rollouts.loading && !rollouts.data ? (
        <Loading />
      ) : (
        rollouts.data?.items.map((r) => (
          <div className="compose-form" key={r.id}>
            <h3>
              {r.name} <StateBadge state={r.state} />
            </h3>
            <details>
              <summary>대상별 진행 상태 ({r.targets.length})</summary>
              {r.targets.map((t) => (
                <p key={t.deviceId} className="diagnosis-code">
                  {devices.find((d) => d.id === t.deviceId)?.name ?? t.deviceId}{" "}
                  · 세대 {t.generation} · {t.targetId || "장비"}{" "}
                  <StateBadge state={t.state} />
                </p>
              ))}
            </details>
            <p>
              {r.operation} · 배치 {r.batch} · 성공{" "}
              {r.targets.filter((t) => t.state === "succeeded").length}/
              {r.targets.length}
              {r.state === "observing" &&
                ` · 관찰 종료 ${formatDate(r.observeUntil)}`}
            </p>
            {r.errorCode && <p role="alert">{r.errorCode}</p>}
            <div className="compose-actions">
              {!["complete", "aborted"].includes(r.state) && (
                <>
                  <button
                    className="button button-primary"
                    disabled={busy || r.state === "paused"}
                    onClick={() => void act(r, "advance")}
                  >
                    {r.state === "planned"
                      ? "첫 배치 승인"
                      : "상태 확인 및 다음 배치 승인"}
                  </button>
                  <button
                    className="button button-ghost"
                    disabled={busy}
                    onClick={() =>
                      void act(r, r.state === "paused" ? "resume" : "pause")
                    }
                  >
                    {r.state === "paused" ? "계획 재개" : "다음 배치 일시 중지"}
                  </button>
                  <button
                    className="button button-secondary"
                    disabled={busy}
                    onClick={() => void act(r, "abort")}
                  >
                    계획 중단
                  </button>
                </>
              )}
            </div>
          </div>
        ))
      )}
      <div className="compose-actions">
        <button
          className="button button-ghost"
          disabled={!cursor || busy}
          onClick={() => setCursor("")}
        >
          처음 목록
        </button>
        <button
          className="button button-ghost"
          disabled={!rollouts.data?.nextCursor || busy}
          onClick={() => setCursor(rollouts.data?.nextCursor ?? "")}
        >
          다음 계획
        </button>
      </div>
    </section>
  );
}
