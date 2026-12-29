import { useState } from "react";
import {
  array,
  boolean,
  canManageUsers,
  errorMessage,
  formatDate,
  record,
  request,
  string,
} from "./api";
import type { Session } from "./api";
import { ErrorNotice, Field, Loading } from "./components";
import { useRemote } from "./hooks";
import { Header, Refresh, StateBadge } from "./view-components";

type Plan = {
  planId: string;
  phase: string;
  executionAvailable: boolean;
  planSha256?: string;
  expiresAt?: number;
  release: string;
  sourceRelease?: string;
  slot?: string;
  errorCode?: string;
};
export function parseUpdatePlan(input: unknown): Plan {
  const v = record(input);
  const target = v.target ? record(v.target) : {};
  const source = v.source ? record(v.source) : {};
  return {
    executionAvailable: v.executionAvailable === true,
    planId: string(v.planId),
    phase: string(v.phase),
    planSha256: typeof v.planSha256 === "string" ? v.planSha256 : undefined,
    expiresAt: typeof v.expiresAt === "number" ? v.expiresAt : undefined,
    release:
      typeof v.release === "string"
        ? v.release
        : typeof target.release === "string"
          ? target.release
          : "",
    sourceRelease:
      typeof source.release === "string" ? source.release : undefined,
    slot: typeof target.slot === "string" ? target.slot : undefined,
    errorCode: typeof v.errorCode === "string" ? v.errorCode : undefined,
  };
}
export function parseUpdateStatus(input: unknown) {
  const v = record(input);
  const pending = v.pending ? record(v.pending) : null;
  return {
    configured: boolean(v.configured),
    productionAdmission: v.productionAdmission === true,
    plans: array(parseUpdatePlan)(v.plans),
    pending: pending
      ? {
          planId:
            typeof pending.planId === "string" ? pending.planId : undefined,
          transactionId:
            typeof pending.transactionId === "string"
              ? pending.transactionId
              : "",
          phase: string(pending.phase),
          errorCode:
            typeof pending.errorCode === "string"
              ? pending.errorCode
              : undefined,
        }
      : null,
  };
}

export function planReviewKey(plan: Plan) {
  return JSON.stringify([
    plan.planId,
    plan.planSha256,
    plan.sourceRelease,
    plan.release,
    plan.slot,
    plan.expiresAt,
  ]);
}
export function planBlocked(
  plan: Plan,
  status: ReturnType<typeof parseUpdateStatus>,
  now: number,
) {
  if (!status.configured) return "업데이트 저장소 미설정";
  if (status.pending?.planId === plan.planId)
    return "이미 제출한 계획입니다. 현재 업데이트 기록을 확인하세요.";
  if (
    status.pending &&
    !["BLESSED", "ROLLED_BACK", "CANCELLED"].includes(status.pending.phase)
  )
    return "진행 중인 업데이트를 먼저 확인하세요.";
  if (
    plan.phase !== "PLANNED" ||
    !plan.executionAvailable ||
    !/^plan_[a-f0-9]{32}$/.test(plan.planId) ||
    !/^[a-f0-9]{64}$/.test(plan.planSha256 ?? "") ||
    !plan.release ||
    !plan.sourceRelease ||
    !["A", "B"].includes(plan.slot ?? "")
  )
    return "실행 가능한 계획이 아닙니다.";
  if (!Number.isSafeInteger(plan.expiresAt) || (plan.expiresAt ?? 0) <= now)
    return "승인 시간이 만료되었습니다. 계획을 새로 요청하세요.";
  return "";
}

export function OperationsPage({ session }: { session: Session }) {
  if (!canManageUsers(session.user.role))
    return (
      <>
        <Header
          title="OS 업데이트"
          english="OS UPDATE"
          description="서명된 릴리스와 현재 장비 상태를 확인합니다."
        />
        <div className="notice">소유자 또는 관리자 권한이 필요합니다.</div>
      </>
    );
  return <UpdateManager session={session} />;
}

function UpdateManager({ session }: { session: Session }) {
  const status = useRemote("/operations/update", parseUpdateStatus, 3000);
  const [release, setRelease] = useState("");
  const [busy, setBusy] = useState(false);
  const [reviewed, setReviewed] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState<unknown>();
  async function send(
    operation: string,
    parameters: Record<string, string>,
    review = false,
  ) {
    if (busy || !status.data || status.error) return;
    if (operation === "apply" || operation === "cancel") {
      const current = status.data.plans.find(
        (p) => p.planId === parameters.planId,
      );
      if (
        !current ||
        current.planSha256 !== parameters.planSha256 ||
        planBlocked(current, status.data, Date.now() / 1000) ||
        (operation === "apply" &&
          (session.user.role !== "owner" ||
            reviewed !== planReviewKey(current)))
      ) {
        setReviewed("");
        setNotice("승인 대상과 만료 시각을 다시 확인하세요.");
        status.refresh();
        return;
      }
    }
    setBusy(true);
    setError(undefined);
    setNotice("");
    setReviewed("");
    try {
      await request("/operations/update", record, {
        method: "POST",
        csrf: session.csrfToken,
        body: { operation, parameters, reviewed: review },
      });
      setNotice("요청을 접수했습니다. 아래 작업 상태에서 결과를 확인하세요.");
      setReviewed("");
      status.refresh();
    } catch (reason) {
      setError(reason);
      status.refresh();
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Header
        title="OS 업데이트"
        english="OS UPDATE"
        description="인증된 릴리스의 호환성과 장비 상태를 검토한 뒤 업데이트를 승인합니다."
      >
        <Refresh busy={status.loading} onClick={status.refresh} />
      </Header>
      {!!status.error && (
        <ErrorNotice error={status.error} onRetry={status.refresh} />
      )}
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
      {status.loading && !status.data ? (
        <Loading />
      ) : (
        status.data &&
        !status.error && (
          <>
            {!status.data.configured && (
              <div className="notice">
                이 장비의 릴리스 저장소와 신뢰 설정이 준비되지 않았습니다.
              </div>
            )}
            {!status.data.productionAdmission && (
              <div className="notice">
                현재 빌드의 실제 장비·전원 차단·운영 인수는 완료되지 않았습니다.
                실행 기능과 검증 상태를 별도로 확인하세요.
              </div>
            )}
            {status.data.pending && (
              <section className="panel compose-editor-panel">
                <div className="panel-header">
                  <h2>
                    현재 업데이트{" "}
                    <StateBadge state={status.data.pending.phase} />
                  </h2>
                </div>
                <div className="compose-form">
                  <p className="mono">{status.data.pending.transactionId}</p>
                  {status.data.pending.errorCode && (
                    <p role="alert">{status.data.pending.errorCode}</p>
                  )}
                  <p>
                    연결이 끊긴 작업을 다시 제출하지 마세요. 저장된 원장과 실제
                    상태를 먼저 확인합니다.
                  </p>
                  {session.user.role === "owner" && (
                    <button
                      className="button button-ghost"
                      disabled={busy}
                      onClick={() => void send("reconcile", {}, true)}
                    >
                      현재 상태 재검사
                    </button>
                  )}
                </div>
              </section>
            )}
            <section className="panel compose-editor-panel">
              <div className="panel-header">
                <h2>업데이트 계획</h2>
              </div>
              <form
                className="compose-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  void send("plan", { release });
                }}
              >
                <Field label="배포 채널에 등록된 릴리스 ID">
                  <input
                    required
                    pattern="[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}"
                    maxLength={64}
                    value={release}
                    onChange={(e) => setRelease(e.target.value)}
                  />
                </Field>
                <div>
                  <button
                    className="button button-primary"
                    disabled={busy || !status.data.configured}
                  >
                    서명·호환성 확인 요청
                  </button>
                </div>
              </form>
            </section>
            {status.data.plans.map((plan) => {
              const blocked = planBlocked(
                plan,
                status.data!,
                Date.now() / 1000,
              );
              const key = planReviewKey(plan);
              return (
                <section
                  key={plan.planId}
                  className="panel compose-editor-panel"
                >
                  <div className="panel-header">
                    <h2>
                      {plan.release || plan.planId}{" "}
                      <StateBadge state={plan.phase} />
                    </h2>
                  </div>
                  <div className="compose-form">
                    <p>
                      {plan.sourceRelease && `${plan.sourceRelease} → `}
                      {plan.release}
                      {plan.slot && ` · 슬롯 ${plan.slot}`}
                    </p>
                    {plan.expiresAt && (
                      <p>승인 만료: {formatDate(plan.expiresAt)}</p>
                    )}
                    {plan.errorCode && <p role="alert">{plan.errorCode}</p>}
                    {plan.planSha256 && (
                      <p className="mono diagnosis-code">
                        계획 SHA-256 {plan.planSha256}
                      </p>
                    )}
                    {plan.phase === "PLANNED" &&
                      plan.planSha256 &&
                      (blocked ? (
                        <p role="status">{blocked}</p>
                      ) : (
                        <>
                          <label className="checkbox-field">
                            <input
                              type="checkbox"
                              disabled={session.user.role !== "owner"}
                              checked={reviewed === key}
                              onChange={(e) =>
                                setReviewed(e.target.checked ? key : "")
                              }
                            />
                            <span>
                              이 계획의 대상 릴리스·서비스 중단·백업과 복구
                              준비를 확인했습니다.
                            </span>
                          </label>
                          <div className="compose-actions">
                            <button
                              className="button button-primary"
                              disabled={
                                busy ||
                                session.user.role !== "owner" ||
                                reviewed !== key ||
                                (plan.expiresAt ?? 0) <= Date.now() / 1000
                              }
                              onClick={() =>
                                void send(
                                  "apply",
                                  {
                                    planId: plan.planId,
                                    planSha256: plan.planSha256 ?? "",
                                  },
                                  true,
                                )
                              }
                            >
                              이 계획으로 업데이트 승인
                            </button>
                            <button
                              className="button button-ghost"
                              disabled={busy}
                              onClick={() =>
                                void send("cancel", {
                                  planId: plan.planId,
                                  planSha256: plan.planSha256 ?? "",
                                })
                              }
                            >
                              계획 취소
                            </button>
                          </div>
                        </>
                      ))}
                  </div>
                </section>
              );
            })}
          </>
        )
      )}
    </>
  );
}
