import { useState } from "react";
import {
  array,
  boolean,
  canManageUsers,
  errorMessage,
  formatBytes,
  formatDate,
  number,
  record,
  request,
  string,
} from "./api";
import type { Session } from "./api";
import { Empty, ErrorNotice, Field, Loading } from "./components";
import { useRemote } from "./hooks";
import { ReadinessPanel, useReadiness } from "./recovery-readiness";
import { Header, Refresh, StateBadge } from "./view-components";
import "./recovery.css";

type Profile = {
  id: string;
  name: string;
  composeRevision: string;
  dataEpoch: number;
  offsiteConfigured: boolean;
};
type RecoverySet = {
  profileId: string;
  setId: string;
  state: string;
  reviewDigest?: string;
  completedAt: string;
  backupAgeSeconds: number;
  recoveryMilliseconds: number;
  remoteReadbackVerified: boolean;
  errorCode?: string;
  manifest?: { frozenAt: string; composeRevision: string; dataEpoch: number; components: number; bytes: number };
};
type RecoveryOperation = "create" | "verify" | "restore" | "activate";

const operationNames: Record<string, string> = {
  create: "백업",
  verify: "인증 검사",
  restore: "격리 복원",
  activate: "서비스 전환",
};
const stateNames: Record<string, string> = {
  backup_verified: "백업 검증 완료",
  independent_copy_import_verified: "독립 사본 검증 완료",
  backup_in_progress: "백업 중",
  backup_needs_attention: "백업 확인 필요",
  source_resume_required: "원본 재시작 필요",
  restore_ready_for_owner_review: "전환 검토 대기",
  restore_in_progress: "격리 복원 중",
  restore_needs_attention: "복원 확인 필요",
  activation_in_progress: "전환 중",
  activation_rolled_back: "기존 서비스로 복귀",
  activation_needs_attention: "전환 확인 필요",
  active: "운영 중",
};

export function parseRecoveryProfile(input: unknown): Profile {
  const v = record(input);
  return {
    id: string(v.id),
    name: string(v.name),
    composeRevision: string(v.composeRevision),
    dataEpoch: number(v.dataEpoch),
    offsiteConfigured: boolean(v.offsiteConfigured),
  };
}

export function parseRecoverySet(input: unknown): RecoverySet {
  const v = record(input);
  const manifest = v.manifest === undefined ? undefined : record(v.manifest);
  const components = manifest ? array((c) => number(record(c).cipherBytes))(manifest.components) : [];
  return {
    profileId: string(v.profileId),
    setId: string(v.setId),
    state: string(v.state),
    reviewDigest: v.reviewDigest === undefined ? undefined : string(v.reviewDigest),
    completedAt: string(v.completedAt),
    backupAgeSeconds: number(v.backupAgeSeconds),
    recoveryMilliseconds: number(v.recoveryMilliseconds),
    remoteReadbackVerified: boolean(v.remoteReadbackVerified),
    errorCode: v.errorCode === undefined ? undefined : string(v.errorCode),
    manifest: manifest && {
      frozenAt: string(manifest.frozenAt),
      composeRevision: string(manifest.composeRevision),
      dataEpoch: number(manifest.dataEpoch),
      components: components.length,
      bytes: components.reduce((sum, n) => sum + n, 0),
    },
  };
}

export function recoveryApproval(set: RecoverySet) {
  if (
    set.state !== "restore_ready_for_owner_review" ||
    !set.reviewDigest ||
    !/^[a-f0-9]{64}$/.test(set.reviewDigest)
  )
    return "";
  return JSON.stringify([set.profileId, set.setId, set.reviewDigest]);
}

function parseRecoveryStatus(input: unknown) {
  const v = record(input);
  const jobs = array((input) => {
    const j = record(input);
    return {
      jobId: string(j.jobId),
      profileId: string(j.profileId),
      setId: string(j.setId),
      operation: string(j.operation),
      state: string(j.state),
      updatedAt: string(j.updatedAt),
      errorCode: typeof j.errorCode === "string" ? j.errorCode : undefined,
    };
  })(v.jobs);
  return { sets: array(parseRecoverySet)(v.sets), jobs, truncated: boolean(v.truncated) };
}

export function ApplicationRecoveryPage({ session }: { session: Session }) {
  if (!canManageUsers(session.user.role))
    return (
      <>
        <Header
          title="앱 백업 · 복원"
          english="APPLICATION RECOVERY"
          description="앱 데이터와 서비스 복원을 관리합니다."
        />
        <div className="notice">소유자 또는 관리자 권한이 필요합니다.</div>
      </>
    );
  return <RecoveryManager session={session} />;
}

function RecoveryManager({ session }: { session: Session }) {
  const status = useRemote("/operations/recovery", parseRecoveryStatus, 6000);
  const readiness = useReadiness(session);
  const [registered, setRegistered] = useState<Profile[]>();
  const [selected, setSelected] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [notice, setNotice] = useState("");
  const [reviewed, setReviewed] = useState("");
  const profile = registered?.find((p) => p.id === selected);
  const blocked = status.data?.jobs.find((j) => ["queued", "running", "needs_attention"].includes(j.state));
  const disabled = busy || readiness.busy || !!blocked || !status.data || !!status.error;
  const sets = status.data?.sets.filter((set) => !selected || set.profileId === selected);
  const jobs = status.data?.jobs.filter((job) => !selected || job.profileId === selected);

  async function loadProfiles() {
    readiness.clear();
    setBusy(true);
    setError(undefined);
    setNotice("");
    setReviewed("");
    try {
      const value = await request(
        "/operations/recovery",
        (input) => array(parseRecoveryProfile)(record(input).profiles),
        {
          method: "POST",
          csrf: session.csrfToken,
          body: { operation: "profiles", parameters: {} },
        },
      );
      setRegistered(value);
      if (!value.some((p) => p.id === selected)) setSelected("");
    } catch (reason) {
      setError(reason);
      setRegistered(undefined);
      setSelected("");
    } finally {
      setBusy(false);
    }
  }
  async function send(operation: RecoveryOperation, parameters: Record<string, string>) {
    if (disabled) return;
    readiness.clear();
    setBusy(true);
    setError(undefined);
    setNotice("");
    setReviewed("");
    try {
      const accepted = await request("/operations/recovery", (input) => string(record(input).jobId), {
        method: "POST",
        csrf: session.csrfToken,
        body: { operation, parameters, reviewed: operation === "activate" },
      });
      setNotice(
        `${operationNames[operation]} 작업을 접수했습니다. 결과 확인 전에는 다시 요청하지 마세요. 작업 ID ${accepted}`,
      );
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
      status.refresh();
    }
  }
  return (
    <>
      <Header
        title="앱 백업 · 복원"
        english="APPLICATION RECOVERY"
        description="앱 DB와 파일을 함께 백업하고 격리 환경에서 검증한 뒤 서비스를 전환합니다."
      >
        <Refresh busy={status.loading} onClick={status.refresh} />
      </Header>
      <div className="notice">
        앱 백업 중에는 데이터 변경을 막기 위해 서비스를 일시 중지합니다. 외부 사본의 전송 확인 기록만으로 실제
        장비의 복구까지 보장할 수는 없습니다.
      </div>
      {!!status.error && <ErrorNotice error={status.error} onRetry={status.refresh} />}
      {!!error && (
        <div className="notice notice-error" role="alert">
          {errorMessage(error)}
        </div>
      )}
      {notice && (
        <div className="notice recovery-panel" role="status">
          {notice}
        </div>
      )}
      {blocked && (
        <div className="notice notice-warning recovery-panel">
          <div>
            <strong>
              {blocked.profileId} · {operationNames[blocked.operation]} <StateBadge state={blocked.state} />
            </strong>
            <p>{blocked.jobId}</p>
            <p>
              {blocked.state === "needs_attention"
                ? "원본과 복원 서비스의 상태를 장비에서 확인하세요. 결과를 확인할 때까지 작업을 재실행하지 마세요."
                : "실행 결과를 확인하는 동안 추가 요청을 보류합니다."}
            </p>
          </div>
        </div>
      )}
      {status.loading && !status.data ? (
        <Loading />
      ) : (
        status.data && (
          <>
            <section className="panel compose-editor-panel recovery-panel">
              <div className="panel-header">
                <h2>등록된 앱</h2>
                <button
                  className="button button-ghost"
                  disabled={busy || !!status.error}
                  onClick={() => void loadProfiles()}
                >
                  프로필 불러오기
                </button>
              </div>
              <div className="compose-form">
                {registered ? (
                  <>
                    <Field
                      label="앱 복구 프로필"
                      hint={
                        profile
                          ? `Compose ${profile.composeRevision} · DATA ${profile.dataEpoch} · ${profile.offsiteConfigured ? "외부 사본 설정됨" : "로컬 사본"}`
                          : "프로필을 선택하면 해당 앱의 세트와 작업만 표시됩니다."
                      }
                    >
                      <select
                        disabled={busy}
                        value={selected}
                        onChange={(e) => {
                          readiness.clear();
                          setSelected(e.target.value);
                          setReviewed("");
                        }}
                      >
                        <option value="">전체 앱</option>
                        {registered.map((p) => (
                          <option key={p.id} value={p.id}>
                            {p.name}
                          </option>
                        ))}
                      </select>
                    </Field>
                    {profile && (
                      <ReadinessPanel
                        target={{ kind: "source", id: profile.id, offsite: profile.offsiteConfigured }}
                        readiness={readiness}
                        disabled={disabled}
                      />
                    )}
                    <div>
                      <button
                        className="button button-primary"
                        disabled={disabled || !profile}
                        onClick={() => void send("create", { profileId: selected })}
                      >
                        앱 일관 백업 시작
                      </button>
                    </div>
                  </>
                ) : (
                  <p className="recovery-hint">백업을 시작하려면 프로필을 불러오고 앱을 선택하세요.</p>
                )}
              </div>
            </section>
            {status.data.truncated && (
              <div className="notice">최근 기록만 표시합니다. 전체 기록은 장비의 복구 원장에서 확인하세요.</div>
            )}
            {sets?.length === 0 && (
              <Empty
                icon="drive"
                title="표시할 백업 세트가 없습니다"
                description="등록된 프로필의 백업이 완료되면 이곳에서 검증과 복원을 진행할 수 있습니다."
              />
            )}
            {sets?.map((set) => {
              const approval = recoveryApproval(set);
              const restorable = ["backup_verified", "independent_copy_import_verified"].includes(set.state);
              return (
                <section
                  className="panel compose-editor-panel recovery-panel"
                  key={set.profileId + ":" + set.setId}
                >
                  <div className="panel-header">
                    <div>
                      <h2>
                        {set.profileId} · {stateNames[set.state] ?? set.state}
                      </h2>
                      <p className="mono">세트 {set.setId}</p>
                    </div>
                  </div>
                  <dl className="recovery-stats">
                    <div>
                      <dt>데이터 기준 시각</dt>
                      <dd>{set.manifest ? formatDate(set.manifest.frozenAt) : "기록 없음"}</dd>
                    </div>
                    <div>
                      <dt>데이터 구성</dt>
                      <dd>
                        {set.manifest
                          ? `${set.manifest.components}개 · ${formatBytes(set.manifest.bytes)}`
                          : "기록 없음"}
                      </dd>
                    </div>
                    <div>
                      <dt>외부 사본 재확인</dt>
                      <dd>{set.remoteReadbackVerified ? "완료 기록 있음" : "기록 없음"}</dd>
                    </div>
                    <div>
                      <dt>격리 복원 소요 시간</dt>
                      <dd>
                        {set.recoveryMilliseconds > 0
                          ? `${(set.recoveryMilliseconds / 1000).toLocaleString("ko-KR")}초`
                          : "측정 전"}
                      </dd>
                    </div>
                  </dl>
                  <div className="compose-form">
                    {set.manifest && (
                      <p className="recovery-hint">
                        DATA {set.manifest.dataEpoch} · Compose {set.manifest.composeRevision}
                      </p>
                    )}
                    {set.errorCode && <p role="alert">{set.errorCode}</p>}
                    {restorable && (
                      <ReadinessPanel
                        target={{ kind: "restore", profileId: set.profileId, id: set.setId }}
                        readiness={readiness}
                        disabled={disabled}
                      />
                    )}
                    <div className="compose-actions">
                      <button
                        className="button button-ghost"
                        disabled={disabled || !set.manifest}
                        onClick={() => void send("verify", { setId: set.setId })}
                      >
                        백업 인증 검사
                      </button>
                      {restorable && (
                        <button
                          className="button button-secondary"
                          disabled={disabled}
                          onClick={() => void send("restore", { setId: set.setId })}
                        >
                          새 격리 환경에 복원·검증
                        </button>
                      )}
                    </div>
                    {approval && session.user.role === "owner" && (
                      <>
                        <p className="mono">검토 SHA-256 {set.reviewDigest}</p>
                        <label className="checkbox-field">
                          <input
                            type="checkbox"
                            checked={reviewed === approval}
                            disabled={disabled}
                            onChange={(e) => setReviewed(e.target.checked ? approval : "")}
                          />
                          <span>
                            이 세트의 격리 복원 검사 결과와 운영 서비스 중단 및 실패 시 복귀 계획을 확인했습니다.
                          </span>
                        </label>
                        <div>
                          <button
                            className="button button-primary"
                            disabled={disabled || reviewed !== approval}
                            onClick={() =>
                              void send("activate", { setId: set.setId, reviewDigest: set.reviewDigest ?? "" })
                            }
                          >
                            검토한 복원으로 서비스 전환
                          </button>
                        </div>
                      </>
                    )}
                  </div>
                </section>
              );
            })}
            {!!jobs?.length && (
              <section className="panel resource-panel recovery-panel">
                <div className="panel-header">
                  <h2>앱 복구 작업 이력</h2>
                </div>
                <div className="table-scroll">
                  <table className="deployment-table">
                    <thead>
                      <tr>
                        <th>앱 · 작업</th>
                        <th>상태</th>
                        <th>작업 ID · 세트</th>
                        <th>최근 변경</th>
                      </tr>
                    </thead>
                    <tbody>
                      {jobs.map((job) => (
                        <tr key={job.jobId}>
                          <td>
                            {job.profileId}
                            <small>{operationNames[job.operation] ?? job.operation}</small>
                          </td>
                          <td>
                            <StateBadge state={job.state} />
                            {job.errorCode && <small className="text-danger">{job.errorCode}</small>}
                          </td>
                          <td className="mono">
                            {job.jobId}
                            <small>{job.setId}</small>
                          </td>
                          <td>{formatDate(job.updatedAt)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}
          </>
        )
      )}
    </>
  );
}
