import { useEffect, useRef, useState } from "react";
import {
  ApiError,
  array,
  canManageUsers,
  errorMessage,
  formatBytes,
  formatDate,
  record,
  request,
  string,
} from "./api";
import type { Session } from "./api";
import { Empty, ErrorNotice, Field, Icon, Loading } from "./components";
import { useRemote } from "./hooks";
import { ReadinessPanel, useReadiness } from "./recovery-readiness";
import { Header, Refresh, StateBadge } from "./view-components";
import {
  backupSummary,
  parseBackupArchive,
  parseBackupPolicy,
  parseBackupRepository,
  parseBackupRun,
} from "./backup-evidence";
import type { BackupPolicy, BackupRepository, BackupRun } from "./backup-evidence";
import "./recovery.css";

export { parseBackupPolicy, parseBackupRepository, parseBackupRun } from "./backup-evidence";
export type { BackupPolicy, BackupRepository, BackupRun } from "./backup-evidence";

const actionNames: Record<string, string> = {
  create: "백업",
  verify: "검증",
  upload: "외부 전송",
  restore: "분리 복원",
};
const timeLabel = (value?: string) => (value ? formatDate(value) : "기록 없음");
const defaultRetention = 14;

export function BackupPage({ session }: { session: Session }) {
  if (!canManageUsers(session.user.role))
    return (
      <>
        <Header title="백업 · 복원" english="RECOVERY" description="백업 상태와 분리 복원을 관리하세요." />
        <div className="notice">백업과 복구 정보에는 소유자 또는 관리자 권한이 필요합니다.</div>
      </>
    );
  return <BackupManager session={session} />;
}

function BackupManager({ session }: { session: Session }) {
  const repositories = useRemote("/backup-repositories", array(parseBackupRepository));
  const [selected, setSelected] = useState("");
  const repository =
    repositories.data?.find((r) => r.id === selected) ??
    (repositories.data?.length === 1 ? repositories.data[0] : undefined);
  return (
    <>
      <Header
        title="백업 · 복원"
        english="BACKUP & RECOVERY"
        description="관리 데이터의 백업 시점과 분리 복원 결과를 확인하세요."
      >
        <Refresh busy={repositories.loading} onClick={repositories.refresh} />
      </Header>
      <div className="notice">
        <div>
          <strong>관리 DB와 작업 암호화 키를 백업합니다.</strong>
          <p>
            장비 신원과 다중 장비 DB는 제외됩니다. 앱 DB와 파일은{" "}
            <a href="#application-recovery">앱 백업 · 복원</a>에서 관리하세요.
          </p>
        </div>
      </div>
      {repositories.error instanceof ApiError && repositories.error.code === "BACKUP_DISABLED" ? (
        <Empty
          icon="drive"
          title="백업 저장소가 설정되지 않았습니다"
          description="관리 서버와 작업 실행기에 같은 백업 저장소를 등록한 후 새로고침하세요."
        />
      ) : (
        !!repositories.error && <ErrorNotice error={repositories.error} onRetry={repositories.refresh} />
      )}
      {repositories.loading && !repositories.data && <Loading />}
      {repositories.data?.length === 0 && (
        <Empty
          icon="drive"
          title="등록된 백업 저장소가 없습니다"
          description="관리자가 서버의 저장소와 해독키 경로를 먼저 등록해야 합니다."
        />
      )}
      {!!repositories.data?.length && !repositories.error && (
        <>
          <section className="panel compose-selector">
            <Field label="백업 저장소">
              <select value={repository?.id ?? ""} onChange={(e) => setSelected(e.target.value)}>
                <option value="">
                  {repositories.data.length === 1 ? "저장소를 선택하세요" : "모든 저장소의 작업 보기"}
                </option>
                {repositories.data.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name}
                  </option>
                ))}
              </select>
            </Field>
          </section>
          <BackupHistory key={repository?.id ?? ""} session={session} repository={repository} />
        </>
      )}
    </>
  );
}

function BackupHistory({ session, repository }: { session: Session; repository?: BackupRepository }) {
  const path = repository ? `/backup-repositories/${encodeURIComponent(repository.id)}/runs` : "/backups";
  const runs = useRemote(`${path}?limit=100`, array(parseBackupRun), 5000);
  return (
    <>
      {repository && (
        <BackupActions
          repository={repository}
          session={session}
          runs={runs.data ?? []}
          historyReady={!!runs.data && !runs.error}
          refreshHistory={runs.refresh}
        />
      )}
      <section className="panel resource-panel recovery-panel">
        <div className="panel-header">
          <div>
            <h2>백업 작업 이력</h2>
            <p>{repository?.name ?? "모든 저장소"} · 최근 100개 작업을 표시합니다.</p>
          </div>
          <Refresh busy={runs.loading} onClick={runs.refresh} />
        </div>
        {!!runs.error && <ErrorNotice error={runs.error} onRetry={runs.refresh} />}
        {runs.loading && !runs.data ? (
          <Loading />
        ) : runs.data?.length === 0 ? (
          <Empty icon="drive" title="백업 작업이 없습니다" description="저장소를 선택하고 첫 백업을 실행하세요." />
        ) : (
          <div className="table-scroll">
            <table className="deployment-table">
              <thead>
                <tr>
                  <th>저장소 · 작업</th>
                  <th>결과</th>
                  <th>사본 · 복원 ID</th>
                  <th>시각</th>
                </tr>
              </thead>
              <tbody>
                {runs.data?.map((r) => (
                  <tr key={r.jobId}>
                    <td>
                      {r.repositoryId}
                      <small>
                        {actionNames[r.action] ?? r.action} · {r.jobId.slice(0, 12)}
                      </small>
                    </td>
                    <td>
                      <StateBadge state={r.state} />
                      {r.result && <small>{r.result.state}</small>}
                      {!!r.result?.removed && <small>보존 정책으로 사본 {r.result.removed}개 정리</small>}
                      {!!r.result?.quarantinedJobs && <small>미완료 작업 {r.result.quarantinedJobs}개 격리</small>}
                      {r.errorCode && <small className="text-danger">{r.errorCode}</small>}
                    </td>
                    <td className="mono">
                      {r.result?.archive || r.archive || "—"}
                      {r.result?.restoreId && <small>복원 ID {r.result.restoreId}</small>}
                    </td>
                    <td>{formatDate(r.result?.completedAt || r.createdAt)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

function PolicyForm({
  repository,
  policy,
  session,
  refresh,
}: {
  repository: BackupRepository;
  policy?: BackupPolicy;
  session: Session;
  refresh: () => void;
}) {
  const [enabled, setEnabled] = useState(policy?.enabled ?? false);
  const [interval, setInterval] = useState(policy?.intervalSeconds ?? 86400);
  const [keep, setKeep] = useState(policy?.keep ?? defaultRetention);
  const [reviewed, setReviewed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  async function save() {
    setBusy(true);
    setError(undefined);
    try {
      await request(`/backup-policies/${encodeURIComponent(repository.id)}`, parseBackupPolicy, {
        method: "PUT",
        csrf: session.csrfToken,
        body: { enabled, intervalSeconds: interval, keep, expectedVersion: policy?.version ?? 0 },
      });
      refresh();
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form
      className="compose-form"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      {!!error && <ErrorNotice error={error} />}
      <label className="checkbox-field">
        <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
        <span>자동 백업 사용</span>
      </label>
      <div className="form-columns">
        <Field label="실행 간격 · 초" hint="60초부터 31일까지 설정할 수 있습니다.">
          <input
            type="number"
            min={60}
            max={2678400}
            value={interval}
            onChange={(e) => setInterval(Number(e.target.value))}
            required
          />
        </Field>
        <Field label="보존할 정상 사본 수" hint="정책은 수동 백업에도 적용됩니다.">
          <input
            type="number"
            min={1}
            max={1000}
            value={keep}
            onChange={(e) => {
              setKeep(Number(e.target.value));
              setReviewed(false);
            }}
            required
          />
        </Field>
      </div>
      <label className="checkbox-field">
        <input type="checkbox" checked={reviewed} onChange={(e) => setReviewed(e.target.checked)} />
        <span>새 사본을 검증한 뒤 정상 사본이 {keep}개를 넘으면 오래된 사본을 삭제하는 정책을 확인했습니다.</span>
      </label>
      <div>
        <button className="button button-secondary" type="submit" disabled={busy || !reviewed}>
          정책 저장
        </button>
      </div>
    </form>
  );
}

function BackupActions({
  repository,
  session,
  runs,
  historyReady,
  refreshHistory,
}: {
  repository: BackupRepository;
  session: Session;
  runs: BackupRun[];
  historyReady: boolean;
  refreshHistory: () => void;
}) {
  const policies = useRemote("/backup-policies", array(parseBackupPolicy), 15000);
  const readiness = useReadiness(session);
  const policy = policies.data?.find((p) => p.repositoryId === repository.id);
  const inventory = useRemote(
    `/backup-repositories/${encodeURIComponent(repository.id)}/archives`,
    array(parseBackupArchive),
    30000,
  );
  const [archive, setArchive] = useState("");
  const [filter, setFilter] = useState("");
  const [reviewed, setReviewed] = useState("");
  const [reconcileReason, setReconcileReason] = useState("");
  const [reconcileReviewed, setReconcileReviewed] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [notice, setNotice] = useState("");
  const pending = useRef<{ body: string; key: string } | undefined>(undefined);
  const blocked = runs.find((r) => ["queued", "running", "needs_attention"].includes(r.state));
  const unknown = blocked?.state === "needs_attention" ? blocked : undefined;
  const archives = inventory.data ?? [];
  const selected = archives.find((a) => a.name === archive);
  const reviewKey = selected ? JSON.stringify(selected) : "";
  const reconcileKey = JSON.stringify([unknown?.jobId, reviewKey, reconcileReason]);
  const reasonBytes = new TextEncoder().encode(reconcileReason.trim()).length;
  const canResolve =
    !busy && historyReady && reconcileReviewed === reconcileKey && reasonBytes >= 10 && reasonBytes <= 256;
  const ready = historyReady && !!inventory.data && !inventory.error && !!policies.data && !policies.error;
  const disabled = busy || !!blocked || !ready;
  const summary = backupSummary(archives, runs);
  const keep = policy?.keep ?? defaultRetention;
  const refresh = () => {
    refreshHistory();
    policies.refresh();
    inventory.refresh();
  };
  const completed = runs.find((run) => run.action === "create" && run.result)?.jobId;
  const refreshInventory = inventory.refresh;
  useEffect(() => {
    if (completed) refreshInventory();
  }, [completed, refreshInventory]);
  const listed = (filter ? archives.filter((a) => a.name.includes(filter)) : archives).slice(0, 100);
  async function run(action: "create" | "verify" | "restore" | "upload") {
    if (disabled || (action !== "create" && !selected)) return;
    readiness.clear();
    setBusy(true);
    setError(undefined);
    setNotice("");
    try {
      const body = {
        repositoryId: repository.id,
        action,
        archive: action === "create" ? "" : archive,
        reviewed: action === "restore" && reviewed === reviewKey,
        expectedVersion: action === "create" ? (policy?.version ?? 0) : undefined,
      };
      const fingerprint = JSON.stringify(body);
      if (!pending.current || pending.current.body !== fingerprint) {
        pending.current = { body: fingerprint, key: crypto.randomUUID() };
      }
      const accepted = await request("/backups", (input) => string(record(input).id), {
        method: "POST",
        csrf: session.csrfToken,
        idempotencyKey: pending.current.key,
        body,
      });
      pending.current = undefined;
      setReviewed("");
      setNotice(
        `${actionNames[action]} 작업을 접수했습니다. 아래 이력에서 결과를 확인하세요. 작업 ID ${accepted}`,
      );
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
      refresh();
    }
  }
  async function reconcile(outcome: "succeeded" | "failed") {
    if (!unknown || !canResolve) return;
    readiness.clear();
    setBusy(true);
    setError(undefined);
    setNotice("");
    try {
      await request(
        `/backups/${encodeURIComponent(unknown.jobId)}/reconciliations`,
        (input) => string(record(input).state),
        {
          method: "POST",
          csrf: session.csrfToken,
          body: { outcome, archive, reviewed: true, reason: reconcileReason.trim() },
        },
      );
      setReconcileReviewed("");
      setReconcileReason("");
      setNotice(
        outcome === "succeeded"
          ? "실제 사본을 검증하여 결과 원장을 조정했습니다."
          : "실패로 기록했습니다. 불완전 사본과 복원 경로는 보존했습니다.",
      );
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
      refresh();
    }
  }
  function changeArchive(name: string) {
    setArchive(name);
    setReviewed("");
    setReconcileReviewed("");
  }
  return (
    <section className="panel compose-editor-panel recovery-panel">
      <div className="panel-header">
        <div>
          <h2>{repository.name}</h2>
          <p>
            {policies.error || !policies.data
              ? "자동 실행 상태 확인 중"
              : policy?.enabled
                ? `다음 자동 실행 ${formatDate(policy.nextDue)}`
                : "자동 실행이 꺼져 있습니다."}
          </p>
        </div>
        <Refresh busy={inventory.loading || policies.loading} onClick={refresh} />
      </div>
      {ready && (
        <dl className="recovery-stats">
          <div>
            <dt>저장된 파일</dt>
            <dd>
              {archives.length}개 · {formatBytes(summary.bytes)}
            </dd>
          </div>
          <div>
            <dt>최근 검증 사본의 데이터 시점</dt>
            <dd>{timeLabel(summary.snapshot)}</dd>
          </div>
          <div>
            <dt>마지막 외부 사본 재확인</dt>
            <dd>{timeLabel(summary.remote)}</dd>
          </div>
          <div>
            <dt>마지막 분리 복원</dt>
            <dd>{timeLabel(summary.detached)}</dd>
          </div>
        </dl>
      )}
      <div className="compose-form">
        <ReadinessPanel
          target={{ kind: "management", id: repository.id }}
          readiness={readiness}
          disabled={busy}
        />
        {!!policies.error && <ErrorNotice error={policies.error} onRetry={policies.refresh} />}
        {!!inventory.error && <ErrorNotice error={inventory.error} onRetry={inventory.refresh} />}
        {!!error && (
          <div role="alert" className="notice notice-error">
            {errorMessage(error)}
          </div>
        )}
        {notice && (
          <div role="status" className="notice notice-success">
            {notice}
          </div>
        )}
        {ready && (
          <p className="recovery-hint">
            최근 100건의 이력과 현재 파일 이름을 대조했습니다. 현재 파일의 무결성은 사본 검증으로 확인하세요.
          </p>
        )}
        {blocked && (
          <div className="notice notice-warning">
            <div>
              <strong>
                {unknown ? "결과 확인 필요" : "저장소 작업 진행 중"} · {actionNames[blocked.action]}
              </strong>
              <p>
                {blocked.jobId} {blocked.archive}
              </p>
              <p>
                {unknown
                  ? "소유자가 원본 프로세스 종료와 실제 출력을 확인한 뒤 결과를 기록하세요."
                  : "작업이 끝날 때까지 같은 저장소의 추가 작업을 보류합니다."}
              </p>
            </div>
          </div>
        )}
        <div className="recovery-action">
          <button className="button button-primary" disabled={disabled} onClick={() => void run("create")}>
            <Icon name="drive" />
            지금 백업 · 검증
          </button>
          {ready && (
            <p className="recovery-hint">
              검증 후 최신 정상 사본 {keep}개를 남깁니다.{" "}
              {repository.remoteEnabled
                ? "외부 저장소로 전송하고 다시 읽어 확인합니다."
                : "별도 장비에도 사본과 해독키를 각각 보관하세요."}
            </p>
          )}
        </div>
      </div>
      {policies.data && !policies.error && (
        <details>
          <summary>자동 백업 및 보존 정책</summary>
          <PolicyForm
            key={policy?.version ?? 0}
            repository={repository}
            policy={policy}
            session={session}
            refresh={() => {
              setNotice("백업 정책을 저장했습니다.");
              refresh();
            }}
          />
        </details>
      )}
      <div className="compose-form">
        {archives.length > 100 && (
          <Field label="사본 이름 검색" hint="검색 결과 중 앞의 100개를 표시합니다.">
            <input
              type="search"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value);
                changeArchive("");
              }}
            />
          </Field>
        )}
        <Field
          label="검증하거나 복원할 사본"
          hint={
            selected
              ? `수정 시각 ${formatDate(selected.modifiedAt)} · ${formatBytes(selected.bytes)}`
              : "사본을 선택해 검증하거나 새 경로로 복원할 수 있습니다."
          }
        >
          <select
            disabled={busy || !inventory.data || !!inventory.error}
            value={selected?.name ?? ""}
            onChange={(e) => changeArchive(e.target.value)}
          >
            <option value="">
              {inventory.data && !archives.length ? "저장된 사본이 없습니다" : "사본을 선택하세요"}
            </option>
            {selected && !listed.includes(selected) && <option value={selected.name}>{selected.name}</option>}
            {listed.map((a) => (
              <option key={a.name} value={a.name}>
                {a.name}
              </option>
            ))}
          </select>
        </Field>
        <div className="compose-actions">
          <button
            className="button button-secondary"
            disabled={disabled || !selected}
            onClick={() => void run("verify")}
          >
            사본 검증
          </button>
          {repository.remoteEnabled && (
            <button
              className="button button-secondary"
              disabled={disabled || !selected}
              onClick={() => void run("upload")}
            >
              외부 전송 · readback 검증
            </button>
          )}
        </div>
        {session.user.role === "owner" && !unknown && (
          <>
            <label className="checkbox-field">
              <input
                type="checkbox"
                disabled={!ready || !selected || busy}
                checked={!!selected && reviewed === reviewKey}
                onChange={(e) => setReviewed(e.target.checked ? reviewKey : "")}
              />
              <span>
                새 분리 경로로 복원합니다. 복원본의 로그인·등록 코드를 폐기하고 미완료 작업과 자동 예약을
                차단합니다. 운영 전환에는 별도 확인이 필요합니다.
              </span>
            </label>
            <div>
              <button
                className="button button-secondary"
                disabled={disabled || !selected || reviewed !== reviewKey}
                onClick={() => void run("restore")}
              >
                검토한 사본 분리 복원
              </button>
            </div>
          </>
        )}
        {session.user.role === "owner" && unknown && (
          <>
            <Field
              label="결과 불명 작업의 확인 근거"
              hint="실제 출력과 프로세스를 확인한 근거를 10~256바이트로 입력하세요."
            >
              <input
                maxLength={256}
                value={reconcileReason}
                onChange={(e) => {
                  setReconcileReason(e.target.value);
                  setReconcileReviewed("");
                }}
              />
            </Field>
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={reconcileReviewed === reconcileKey}
                onChange={(e) => setReconcileReviewed(e.target.checked ? reconcileKey : "")}
              />
              <span>실제 출력과 실행 프로세스를 확인했습니다. 변경 작업을 재실행하지 않고 원장을 조정합니다.</span>
            </label>
            <div className="compose-actions">
              <button
                className="button button-secondary"
                disabled={!canResolve || !selected || !ready}
                onClick={() => void reconcile("succeeded")}
              >
                사본 검증 후 성공 기록
              </button>
              <button
                className="button button-secondary"
                disabled={!canResolve}
                onClick={() => void reconcile("failed")}
              >
                실패 기록 · 불완전 출력 보존
              </button>
            </div>
          </>
        )}
      </div>
    </section>
  );
}
