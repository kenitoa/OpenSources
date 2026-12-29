import type { ReactNode } from "react";
import { useState } from "react";
import {
  canManageUsers,
  formatDate,
  shortId,
  request,
  record,
  boolean,
} from "./api";
import type { Job, Session } from "./api";
import { Badge, Icon, Modal, ErrorNotice } from "./components";

export function Header({
  title,
  english,
  description,
  children,
}: {
  title: string;
  english: string;
  description: string;
  children?: ReactNode;
}) {
  return (
    <div className="page-header">
      <div>
        <span className="eyebrow">{english}</span>
        <h1>{title}</h1>
        <p>{description}</p>
      </div>
      <div className="page-header-actions">{children}</div>
    </div>
  );
}
export function Refresh({
  busy,
  onClick,
}: {
  busy: boolean;
  onClick: () => void;
}) {
  return (
    <button
      aria-label="새로고침"
      className="button button-ghost"
      onClick={onClick}
      disabled={busy}
    >
      <Icon name="refresh" className={busy ? "spinning" : ""} />
      <span>새로고침</span>
    </button>
  );
}
export function StateBadge({ state }: { state: string }) {
  const good = [
    "healthy",
    "running",
    "succeeded",
    "success",
    "completed",
    "accepted",
  ].includes(state);
  const bad = [
    "failed",
    "unhealthy",
    "needs_attention",
    "NEEDS_ATTENTION",
    "SUBMIT_UNKNOWN",
    "denied",
    "rejected",
    "error",
  ].includes(state);
  const active = [
    "queued",
    "pending",
    "running",
    "leased",
    "retrying",
  ].includes(state);
  const labels: Record<string, string> = {
    starting: "검사 대기",
    healthy: "검사 통과",
    unhealthy: "검사 실패",
    needs_attention: "결과 확인 필요",
    offline: "연결 끊김",
    cancelled: "취소됨",
    PLANNED: "승인 대기",
    PLAN_QUEUED: "계획 검토 중",
    CANCELLED: "취소됨",
    SUBMIT_UNKNOWN: "제출 여부 확인 필요",
    NEEDS_ATTENTION: "상태 점검 필요",
    running: "실행 중",
    succeeded: "완료",
    success: "성공",
    completed: "완료",
    accepted: "승인",
    failed: "실패",
    denied: "거부",
    rejected: "거부",
    error: "오류",
    queued: "대기 중",
    pending: "대기 중",
    leased: "처리 중",
    retrying: "재시도",
    exited: "중지됨",
    created: "생성됨",
    paused: "일시 중지",
    dead: "종료됨",
    restarting: "재시작 중",
    unknown: "확인 필요",
    outcome_unknown: "결과 확인 필요",
    uncertain: "결과 불명",
  };
  return (
    <Badge
      tone={
        bad
          ? "bad"
          : good
            ? "good"
            : active
              ? "info"
              : state.includes("unknown")
                ? "warn"
                : "neutral"
      }
    >
      {labels[state] ?? state}
    </Badge>
  );
}
export function JobsTable({
  jobs,
  session,
  refresh,
}: {
  jobs: Job[];
  session?: Session;
  refresh?: () => void;
}) {
  const [selected, setSelected] = useState<Job>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const canCancel = session && canManageUsers(session.user.role);
  const queued =
    selected &&
    jobs.some((job) => job.id === selected.id && job.state === "queued");
  async function cancel() {
    if (!session || !canCancel || !selected || !queued || busy) return;
    setBusy(true);
    setError(undefined);
    try {
      const done = await request(
        `/jobs/${encodeURIComponent(selected.id)}/cancel`,
        (input) => boolean(record(input).cancelled),
        { method: "POST", csrf: session.csrfToken, body: {} },
      );
      if (!done) throw new Error("취소 여부 확인 필요");
      setSelected(undefined);
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
      refresh?.();
    }
  }
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            <th scope="col">작업</th>
            <th scope="col">대상</th>
            <th scope="col">상태</th>
            <th scope="col">요청 시각</th>
            <th scope="col">작업 ID</th>
            {canCancel && <th scope="col">관리</th>}
          </tr>
        </thead>
        <tbody>
          {jobs.map((job) => (
            <tr key={job.id}>
              <td>
                <div className="resource-name">
                  <span className="resource-icon">
                    <Icon name="activity" size={17} />
                  </span>
                  <strong>{job.operation}</strong>
                </div>
                {job.errorCode && (
                  <small className="text-danger">{job.errorCode}</small>
                )}
              </td>
              <td className="mono">
                {job.targetId ? shortId(job.targetId) : "—"}
              </td>
              <td>
                <StateBadge state={job.state} />
              </td>
              <td className="text-muted nowrap">{formatDate(job.createdAt)}</td>
              <td className="mono text-muted">
                <details>
                  <summary>{shortId(job.id)}</summary>
                  <p className="diagnosis-code">{job.id}</p>
                  <p>변경 {formatDate(job.updatedAt)}</p>
                  <p>{job.targetId}</p>
                </details>
              </td>
              {canCancel && (
                <td>
                  {job.state === "queued" &&
                    /^(container|image|network|volume)\./.test(
                      job.operation,
                    ) && (
                      <button
                        className="button button-small button-ghost"
                        onClick={() => {
                          setSelected(job);
                          setError(undefined);
                        }}
                      >
                        대기 취소
                      </button>
                    )}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {selected && (
        <Modal
          title="대기 작업 취소"
          onClose={() => setSelected(undefined)}
          busy={busy}
        >
          <div className="modal-body">
            <strong>{selected.operation}</strong>
            <p className="diagnosis-code">{selected.targetId}</p>
            <p className="diagnosis-code">작업 ID {selected.id}</p>
            <p>
              {queued
                ? "실행 전인 요청만 취소됩니다. 이미 시작된 작업은 중단되지 않습니다."
                : "대기 목록이 변경되었습니다. 작업 상태를 다시 확인하세요."}
            </p>
            {!!error && <ErrorNotice error={error} />}
          </div>
          <div className="modal-footer">
            <button
              className="button button-ghost"
              disabled={busy}
              onClick={() => setSelected(undefined)}
            >
              닫기
            </button>
            <button
              className="button button-primary"
              disabled={busy || !queued || !!error}
              onClick={() => void cancel()}
            >
              이 요청 취소
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}
