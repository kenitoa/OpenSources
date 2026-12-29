import { useEffect, useRef, useState } from "react";
import { ApiError, boolean, errorMessage, formatDate, record, request, string } from "./api";
import type { Session } from "./api";

type Target =
  | { kind: "management"; id: string }
  | { kind: "source"; id: string; offsite: boolean }
  | { kind: "restore"; id: string; profileId: string };

const labels = {
  management: "관리 백업 · 복원 사전 점검",
  source: "앱 백업 사전 점검",
  restore: "격리 복원 사전 점검",
};
const hints = {
  management: "관리 DB와 키, 저장소, 분리 복원 경로를 조회합니다. 사본의 무결성은 사본 검증으로 확인하세요.",
  source: "서비스 중단 없이 Docker 구성을 조회합니다. DB 응답과 쓰기 차단은 백업 실행 시 확인합니다.",
  restore: "원본 앱 없이도 세트 정보와 파일 크기를 확인합니다. 전체 내용은 백업 인증 검사로 검증하세요.",
};
const sourceAdvice = new Map([
  ["externalWriter", "앱 외부에서 같은 네트워크나 볼륨에 연결한 컨테이너를 확인하세요."],
  ["volume", "등록된 볼륨의 소유 프로젝트와 로컬 저장 경로를 확인하세요."],
  ["image", "서비스 이미지와 프로필에 고정한 이미지 버전이 일치하는지 확인하세요."],
  ["container", "컨테이너의 실행 상태와 재시작 정책, DB 포트 공개 설정을 확인하세요."],
  ["profile", "배포한 서비스의 환경 변수, 실행 명령, 마운트와 네트워크를 프로필과 대조하세요."],
]);

export function parseReadiness(input: unknown, target: Target) {
  const v = record(input);
  const checks = record(v.checks);
  const checkedAt = string(v.checkedAt);
  if (v.targetId !== target.id || !Number.isFinite(Date.parse(checkedAt)))
    throw new ApiError("INVALID_RESPONSE", "점검 대상이나 시각이 올바르지 않습니다.", 502);
  const item = (name: string, label: string, advice: string) => ({
    label,
    ok: boolean(checks[name]),
    advice,
  });
  const rows = [
    item("repository", "저장소", "등록한 저장소의 경로와 접근 권한을 확인하세요."),
    item(
      "unlocked",
      "저장소 잠금 해제",
      "저장소 접근과 실행 중인 작업을 확인하세요. 잠금을 임의로 삭제하지 마세요.",
    ),
    item("key", "백업 키", "등록한 키 파일의 접근 권한과 형식을 확인하세요."),
  ];
  if (target.kind !== "management" && checks.secretFiles !== undefined)
    rows.push(
      item(
        "secretFiles",
        "앱 비밀 파일",
        "앱 비밀 파일은 백업에 포함되지 않습니다. 별도로 보관한 파일이 등록 경로에 있는지 확인하세요.",
      ),
    );
  switch (target.kind) {
    case "management":
      rows.push(
        item("database", "관리 DB", "관리 DB에 접근할 수 있는지, 백업 크기 제한을 넘었는지 확인하세요."),
        item("vault", "작업 키 분리", "작업 암호화 키를 읽을 수 있고 백업 키와 다른지 확인하세요."),
        item(
          "restoreRoot",
          "분리 복원 경로",
          "등록한 복원 폴더가 존재하는지, 접근 권한이 올바른지 확인하세요.",
        ),
      );
      break;
    case "source":
      rows.push(
        item(
          "source",
          "원본 서비스 구성",
          sourceAdvice.get(typeof v.issue === "string" ? v.issue : "") ??
            "Docker 연결과 원본 컨테이너의 상태를 확인하세요.",
        ),
      );
      if (target.offsite || checks.offsite !== undefined)
        rows.push(item("offsite", "외부 사본 경로", "등록한 외부 사본 폴더와 마운트 상태를 확인하세요."));
      break;
    case "restore":
      rows.push(
        item(
          "restorable",
          "복원 허용 상태",
          "새로고침하여 이미 복원했거나 확인이 필요한 세트인지 살펴보세요.",
        ),
        item(
          "manifest",
          "세트 인증 · 프로필 일치",
          "백업 키와 복구 프로필, Compose 버전, 데이터 세대를 확인하세요.",
        ),
        item(
          "components",
          "구성 파일 크기",
          "세트 인증 후 DB와 파일 사본이 모두 있는지, 일부만 복사됐는지 확인하세요.",
        ),
      );
  }
  return { checkedAt, rows };
}

type ReadinessState = {
  target: Target;
  pending: boolean;
  result?: ReturnType<typeof parseReadiness>;
  error?: string;
};

export function useReadiness(session: Session) {
  const [state, setState] = useState<ReadinessState>();
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);
  function clear() {
    active.current?.abort();
    active.current = null;
    setState(undefined);
  }
  async function run(target: Target) {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    const { signal } = controller;
    setState({ target, pending: true });
    try {
      const parse = (input: unknown) => parseReadiness(input, target);
      const result =
        target.kind === "management"
          ? await request(`/backup-repositories/${encodeURIComponent(target.id)}/readiness`, parse, {
              signal,
            })
          : await request("/operations/recovery", parse, {
              method: "POST",
              signal,
              csrf: session.csrfToken,
              body: {
                operation: "readiness",
                parameters:
                  target.kind === "source"
                    ? { profileId: target.id }
                    : { profileId: target.profileId, setId: target.id },
              },
            });
      if (!signal.aborted) setState({ target, pending: false, result });
    } catch (reason) {
      if (signal.aborted) return;
      const error =
        reason instanceof ApiError && reason.code === "APPLICATION_PROFILE_BUSY"
          ? "같은 앱에서 다른 작업이 진행 중입니다. 완료 후 다시 점검하세요."
          : errorMessage(reason);
      setState({ target, pending: false, error });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }
  return { state, busy: !!state?.pending, run, clear };
}

export function ReadinessPanel({
  target,
  readiness,
  disabled,
}: {
  target: Target;
  readiness: ReturnType<typeof useReadiness>;
  disabled: boolean;
}) {
  const { state } = readiness;
  const current =
    state?.target.kind === target.kind &&
    state.target.id === target.id &&
    (target.kind !== "restore" ||
      (state.target.kind === "restore" && target.profileId === state.target.profileId))
      ? state
      : undefined;
  const result = current?.result;
  const failures = result?.rows.filter((row) => !row.ok) ?? [];
  return (
    <div className="recovery-readiness">
      <div className="recovery-action">
        <button
          type="button"
          className="button button-ghost"
          disabled={disabled || readiness.busy}
          onClick={() => void readiness.run(target)}
        >
          {current?.pending ? "점검 중…" : labels[target.kind]}
        </button>
        <p className="recovery-hint">{hints[target.kind]}</p>
      </div>
      {current?.error && (
        <p role="alert" className="readiness-issue">
          {current.error}
        </p>
      )}
      {result && (
        <>
          <div role="status" className="readiness-summary">
            <strong className={failures.length ? "readiness-issue" : undefined}>
              {failures.length ? `${failures.length}개 항목 확인 필요` : `${result.rows.length}개 항목 확인`}
            </strong>
            <time dateTime={result.checkedAt}>{formatDate(result.checkedAt)} 기준</time>
          </div>
          <ul className="readiness-results">
            {result.rows.map((row) => (
              <li key={row.label} className={`badge ${row.ok ? "badge-good" : "badge-warn"}`}>
                {row.label} · {row.ok ? "확인" : "확인 필요"}
              </li>
            ))}
          </ul>
          {failures.map((row) => (
            <p key={row.label}>
              <strong>{row.label}</strong> · {row.advice}
            </p>
          ))}
        </>
      )}
    </div>
  );
}
