import { formatBytes } from "./api";
import type { Dashboard, HostMetrics } from "./api";
import type { Page } from "./App";
import { Badge, Icon } from "./components";
import { HostTrends } from "./host-trends";

type Capacity = NonNullable<HostMetrics["memory"]>;
function usage(value?: Capacity) {
  return value && (100 * (value.total - value.available)) / value.total;
}

// Proposed DATA thresholds in planning/09. These are observations, not write permissions.
function spaceWarning(value?: Capacity) {
  if (!value) return;
  const free = value.available / value.total;
  if (free <= 0.1) return "위험";
  if (free <= 0.15) return "주의";
}

// These are presentation thresholds. They never change workload limits or admission.
function memoryWarning(metrics: HostMetrics) {
  const { memory, memoryPressure } = metrics;
  const free = memory && memory.available / memory.total;
  const some = memoryPressure?.someAvg10;
  const full = memoryPressure?.fullAvg10;
  if ((free !== undefined && free <= 0.05) || (full !== undefined && full >= 5))
    return "위험";
  if (
    (free !== undefined && free <= 0.1) ||
    (some !== undefined && some >= 10) ||
    (full !== undefined && full >= 1)
  )
    return "주의";
}

function pressureText(metrics: HostMetrics) {
  const some = metrics.memoryPressure?.someAvg10;
  const full = metrics.memoryPressure?.fullAvg10;
  return (
    [
      some !== undefined && `일부 대기 ${some.toFixed(2)}%`,
      full !== undefined && `전체 대기 ${full.toFixed(2)}%`,
    ]
      .filter(Boolean)
      .join(" · ") || "미측정"
  );
}

function Metric({
  label,
  value,
  detail,
  level,
}: {
  label: string;
  value?: number;
  detail: string;
  level?: "위험" | "주의";
}) {
  return (
    <div className="host-reading" data-level={level}>
      <span>{label}</span>
      <strong>{value === undefined ? "—" : `${value.toFixed(1)}%`}</strong>
      {value !== undefined ? (
        <progress
          aria-label={label}
          aria-valuetext={`${value.toFixed(1)}% 사용${level ? " · " + level : ""}`}
          value={value}
          max="100"
        />
      ) : (
        <div className="reading-gap" />
      )}
      <small>{detail}</small>
    </div>
  );
}

function space(value?: Capacity) {
  return value
    ? `${formatBytes(value.total - value.available)} / ${formatBytes(value.total)}`
    : "측정할 수 없음";
}

export function HostSummary({
  metrics: m,
  observedAt,
}: {
  metrics: HostMetrics;
  observedAt?: Date;
}) {
  const network = m.networkBytesPerSecond ?? m.networkBytes;
  const unit = m.networkBytesPerSecond ? "/s" : "";
  return (
    <section className="host-readings panel" aria-label="호스트 자원">
      <Metric
        label="CPU"
        value={m.cpuPercent}
        detail={`${m.cores}개 논리 코어${m.cpuPercent === undefined ? " · 다음 측정 대기" : ""}`}
      />
      <Metric
        label="메모리"
        value={usage(m.memory)}
        detail={space(m.memory)}
        level={memoryWarning(m)}
      />
      <Metric
        label="데이터 디스크"
        value={usage(m.dataDisk)}
        detail={
          space(m.dataDisk) +
          (m.inodes ? ` · inode ${usage(m.inodes)?.toFixed(1)}%` : "")
        }
        level={spaceWarning(m.dataDisk)}
      />
      <div className="host-reading">
        <span>네트워크 · {unit ? "초당 평균" : "누적"}</span>
        {network ? (
          <div className="traffic">
            <span>
              ↓ 수신{" "}
              <b>
                {formatBytes(network.received)}
                {unit}
              </b>
            </span>
            <span>
              ↑ 송신{" "}
              <b>
                {formatBytes(network.sent)}
                {unit}
              </b>
            </span>
          </div>
        ) : (
          <small>측정할 수 없음</small>
        )}
      </div>
      <div className="memory-observations">
        <span>
          가용 메모리{" "}
          <strong>
            {m.memory ? formatBytes(m.memory.available) : "미측정"}
          </strong>
        </span>
        <span>
          스왑 사용{" "}
          <strong>
            {!m.swap ? "미측정" : m.swap.total ? space(m.swap) : "사용 안 함"}
          </strong>
        </span>
        <span>
          메모리 압력 · 10초 평균 <strong>{pressureText(m)}</strong>
        </span>
      </div>
      {observedAt && (
        <HostTrends
          at={observedAt.getTime()}
          cpu={m.cpuPercent}
          memory={usage(m.memory)}
        />
      )}
    </section>
  );
}

export function inventoryObserved(
  data: Dashboard,
  resource: keyof NonNullable<Dashboard["observed"]>,
) {
  if (!data.engine.connected) return false;
  if (!data.engine.errorCode) return data.observed?.[resource] ?? true;
  return (
    data.engine.errorCode === "ENGINE_PARTIAL_READ" &&
    data.observed?.[resource] === true
  );
}

type Issue = {
  id: string;
  page: "storage" | "containers" | "jobs" | "system";
  text: string;
  detail: string;
  level: "위험" | "주의";
};
const destinations = {
  storage: "저장소",
  containers: "컨테이너",
  jobs: "작업 기록",
  system: "시스템",
};

export function dashboardIssues(data: Dashboard) {
  const issues: Issue[] = [];
  const metrics = data.metrics;
  const memoryLevel = metrics && memoryWarning(metrics);
  if (metrics && memoryLevel) {
    const memory = metrics.memory;
    const free = memory && (100 * memory.available) / memory.total;
    const observations = [
      free !== undefined && `가용 메모리 ${free.toFixed(1)}%`,
      metrics.memoryPressure && `10초 평균 · ${pressureText(metrics)}`,
    ]
      .filter(Boolean)
      .join(" · ");
    const containers = inventoryObserved(data, "containers");
    issues.push({
      id: "memory",
      page: containers ? "containers" : "system",
      level: memoryLevel,
      text: `메모리 부족 징후 · ${observations}`,
      detail: containers
        ? "컨테이너별 메모리 사용량과 메모리 부족 종료 기록을 확인하세요. 실행 중인 앱의 한도를 낮추면 앱이 종료될 수 있습니다."
        : "호스트에서 메모리를 많이 쓰는 프로세스와 스왑 상태를 확인하세요.",
    });
  }
  const disk = data.metrics?.dataDisk;
  const diskLevel = spaceWarning(disk);
  if (disk && diskLevel)
    issues.push({
      id: "data-disk",
      page: "storage",
      level: diskLevel,
      text: `데이터 디스크 여유 공간 ${formatBytes(disk.available)}`,
      detail: `여유 공간이 ${diskLevel === "위험" ? 10 : 15}% 이하입니다. 이미지와 볼륨의 사용량을 확인하고 정리 전 백업을 점검하세요.`,
    });
  const inodeLevel = spaceWarning(data.metrics?.inodes);
  if (inodeLevel)
    issues.push({
      id: "inodes",
      page: "storage",
      level: inodeLevel,
      text: `남은 inode가 ${inodeLevel === "위험" ? 10 : 15}% 이하입니다.`,
      detail:
        "디스크 공간이 남아도 파일을 만들지 못할 수 있습니다. 작은 파일이 쌓이는 로그와 캐시를 확인하세요.",
    });
  if (inventoryObserved(data, "containers")) {
    if (data.counts.unhealthy)
      issues.push({
        id: "unhealthy",
        page: "containers",
        level: "위험",
        text: `상태 검사에 실패한 컨테이너 ${data.counts.unhealthy}개`,
        detail:
          "상세 정보에서 상태 검사 결과와 메모리 부족 종료 여부를 확인하세요.",
      });
    if (data.counts.restarting)
      issues.push({
        id: "restarting",
        page: "containers",
        level: "주의",
        text: `재시작 중인 컨테이너 ${data.counts.restarting}개`,
        detail:
          "재시작이 반복되면 마지막 종료 코드와 재시작 정책을 확인하세요.",
      });
  }
  let failed = 0;
  let unknown = 0;
  for (const job of data.jobs) {
    if (job.state === "failed") failed++;
    if (
      ["needs_attention", "outcome_unknown", "uncertain", "unknown"].includes(
        job.state,
      )
    )
      unknown++;
  }
  if (unknown)
    issues.push({
      id: "unknown",
      page: "jobs",
      level: "위험",
      text: `최근 작업 중 결과 확인 필요 ${unknown}건`,
      detail:
        "같은 작업을 다시 요청하기 전에 작업 ID와 실제 리소스 상태를 대조하세요.",
    });
  if (failed)
    issues.push({
      id: "failed",
      page: "jobs",
      level: "주의",
      text: `최근 작업 중 실패 ${failed}건`,
      detail: "실패한 작업의 대상과 오류 코드를 확인하세요.",
    });
  return issues.sort(
    (a, b) => Number(a.level === "주의") - Number(b.level === "주의"),
  );
}

export function Attention({
  data,
  navigate,
}: {
  data: Dashboard;
  navigate: (page: Page) => void;
}) {
  const issues = dashboardIssues(data);
  if (!issues.length) return null;
  return (
    <section className="dashboard-issues panel" aria-label="확인할 항목">
      <h2 aria-live="polite" aria-atomic="true">
        확인할 항목 <span className="count-pill">{issues.length}</span>
      </h2>
      {issues.map((i) => (
        <button key={i.id} onClick={() => navigate(i.page)}>
          <Badge tone={i.level === "위험" ? "bad" : "warn"}>{i.level}</Badge>
          <span>
            <strong>{i.text}</strong>
            <small>{i.detail}</small>
          </span>
          <span className="issue-action">
            {destinations[i.page]} <Icon name="arrow" size={15} />
          </span>
        </button>
      ))}
    </section>
  );
}
