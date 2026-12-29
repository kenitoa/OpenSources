import { HostSummary, inventoryObserved, Attention } from "./host-summary";
import {
  DashboardSettings,
  useDashboardPreferences,
} from "./dashboard-preferences";
import { FirstAppGuide, composeStatus } from "./dashboard-guide";
import { canOperate, parseDashboard } from "./api";
import type { Session } from "./api";
import type { Page } from "./App";
import { Badge, Empty, ErrorNotice, Icon, Loading } from "./components";
import type { IconName } from "./components";
import { useRemote } from "./hooks";
import { Header, Refresh, JobsTable } from "./view-components";
import "./dashboard.css";

export function DashboardPage({
  session,
  navigate,
}: {
  session: Session;
  navigate: (page: Page) => void;
}) {
  const { settings, save, temporary } = useDashboardPreferences(
    session.user.id,
  );
  const { visible, interval } = settings;
  const remote = useRemote("/dashboard", parseDashboard, interval * 1000);
  const data = remote.data;
  const cadence = interval === 0 ? "수동 갱신" : `${interval}초마다 갱신`;
  const owner = session.user.role === "owner";
  const manage = canOperate(session.user.role);
  const metrics: {
    label: string;
    value: number | undefined;
    subtitle: string;
    icon: IconName;
    page: "containers" | "images" | "volumes" | "networks";
  }[] = [
    {
      label: "컨테이너",
      value: data?.counts.containers,
      subtitle:
        data && inventoryObserved(data, "containers")
          ? `${data.counts.running}개 실행 중`
          : "리소스 확인 필요",
      icon: "box",
      page: "containers",
    },
    {
      label: "이미지",
      value: data?.counts.images,
      subtitle: "호스트에 저장된 이미지",
      icon: "layers",
      page: "images",
    },
    {
      label: "볼륨",
      value: data?.counts.volumes,
      subtitle: "영속 데이터 저장소",
      icon: "drive",
      page: "volumes",
    },
    {
      label: "네트워크",
      value: data?.counts.networks,
      subtitle: "호스트의 Docker 네트워크",
      icon: "network",
      page: "networks",
    },
  ];
  const unknownResources = data
    ? metrics.filter((metric) => !inventoryObserved(data, metric.page))
    : [];
  const inventoryReady =
    data?.engine.connected &&
    !data.engine.errorCode &&
    !unknownResources.length;
  return (
    <div className="dashboard-view">
      <Header
        title="운영 개요"
        english="WORKSPACE OVERVIEW"
        description={
          remote.updatedAt
            ? `마지막 확인 ${remote.updatedAt.toLocaleTimeString("ko-KR")} · ${cadence}`
            : "호스트의 현재 상태와 워크로드를 확인하세요."
        }
      >
        <DashboardSettings settings={settings} save={save} />
        <Refresh busy={remote.loading} onClick={remote.refresh} />
      </Header>
      {temporary && (
        <p role="status" className="notice notice-warning">
          브라우저에 설정을 저장하지 못했습니다. 현재 화면에만 적용합니다.
        </p>
      )}
      {remote.error !== undefined && (
        <ErrorNotice error={remote.error} onRetry={remote.refresh} />
      )}
      {remote.loading && !data ? (
        <Loading />
      ) : data ? (
        <>
          {!!remote.error && (
            <div className="notice notice-warning" role="status">
              새로 조회하지 못했습니다. 아래는 마지막으로 확인한 정보입니다.
            </div>
          )}
          <div
            className={`host-banner ${!inventoryReady ? "host-banner-offline" : ""}`}
          >
            <div className="host-banner-copy">
              <span className="eyebrow">
                {remote.error ? "마지막 조회 결과" : "호스트 연결 상태"}
              </span>
              <h2>
                {inventoryReady
                  ? "Docker Engine에 연결했습니다."
                  : data.engine.connected
                    ? "일부 리소스를 확인할 수 없습니다."
                    : "Docker 연결을 확인하세요."}
              </h2>
              <p>
                {inventoryReady
                  ? data.counts.containers
                    ? `컨테이너 ${data.counts.containers}개 중 ${data.counts.running}개 실행 중`
                    : "아직 생성된 컨테이너가 없습니다."
                  : data.engine.connected
                    ? `조회할 수 없는 항목 · ${unknownResources.map((metric) => metric.label).join(", ") || "Docker 리소스"}`
                    : "관리 콘솔은 연결되었지만 Docker 리소스는 확인할 수 없습니다."}
              </p>
              <div className="host-banner-meta">
                <span>
                  <Icon name="server" size={15} />
                  {data.host.hostname}
                </span>
                <span>
                  {data.host.os} · {data.host.arch}
                </span>
                <Badge tone={data.engine.connected ? "good" : "warn"}>
                  {data.engine.connected ? "Engine 연결됨" : "Engine 연결 불가"}
                </Badge>
              </div>
            </div>
            <div className="host-banner-art" aria-hidden="true">
              <div className="orbit orbit-one" />
              <div className="orbit orbit-two" />
              <div className="art-cube">
                <Icon name="box" size={68} />
              </div>
              <span className="art-dot dot-one" />
              <span className="art-dot dot-two" />
            </div>
          </div>
          {!inventoryReady && (
            <div className="notice notice-warning">
              <Icon name="warning" />
              <div>
                <strong>
                  {data.engine.connected
                    ? "일부 항목 조회 실패"
                    : "Docker 리소스를 조회할 수 없습니다"}
                </strong>
                <p>
                  {data.host.os === "windows" && !data.engine.connected
                    ? "Windows 개발 콘솔에서는 Docker가 실행되지 않습니다. Linux VM을 시작한 뒤 해당 장비의 관리 주소로 접속하세요."
                    : "Docker Engine과 호스트 브로커를 점검하세요. 확인하지 못한 항목은 — 로 표시합니다."}
                  {data.engine.errorCode && (
                    <small className="diagnosis-code">
                      {data.engine.errorCode}
                    </small>
                  )}
                </p>
              </div>
              <button
                className="button button-small button-ghost"
                onClick={() => navigate("system")}
              >
                시스템 보기
                <Icon name="arrow" size={15} />
              </button>
            </div>
          )}
          <Attention data={data} navigate={navigate} />
          {owner && (
            <FirstAppGuide
              data={data}
              navigate={navigate}
              preference={settings.guide}
              onChange={(guide) => save({ ...settings, guide })}
            />
          )}
          {visible.readings && data.metrics && (
            <HostSummary metrics={data.metrics} observedAt={remote.updatedAt} />
          )}
          {visible.inventory && (
            <div className="metrics-grid">
              {metrics.map((metric) => (
                <button
                  key={metric.page}
                  className="metric-card"
                  onClick={() => navigate(metric.page)}
                >
                  <div className="metric-top">
                    <span>{metric.label}</span>
                    <Icon name={metric.icon} size={21} />
                  </div>
                  <strong>
                    {inventoryObserved(data, metric.page)
                      ? metric.value?.toLocaleString("ko-KR")
                      : "—"}
                  </strong>
                  <div className="metric-bottom">
                    <span>
                      {inventoryObserved(data, metric.page)
                        ? metric.subtitle
                        : "조회 불가"}
                    </span>
                    <Icon name="arrow" size={16} />
                  </div>
                </button>
              ))}
            </div>
          )}
          {(visible.host || visible.shortcuts) && (
            <div className="dashboard-columns">
              {visible.host && (
                <section className="panel host-panel">
                  <div className="panel-header">
                    <div>
                      <h2>호스트 상태</h2>
                      <p>이 장비의 실시간 연결 정보</p>
                    </div>
                    <span className="panel-icon">
                      <Icon name="server" />
                    </span>
                  </div>
                  <div className="host-status-main">
                    <span
                      className={`host-state-icon ${data.engine.connected ? "good" : "warn"}`}
                    >
                      <Icon
                        name={data.engine.connected ? "check" : "warning"}
                        size={23}
                      />
                    </span>
                    <div>
                      <strong>{data.host.hostname}</strong>
                      <span>
                        {data.engine.connected
                          ? "Docker Engine 연결됨"
                          : "서비스 점검 필요"}
                      </span>
                    </div>
                    <Badge tone={data.engine.connected ? "good" : "warn"}>
                      {data.engine.connected ? "연결됨" : "확인 필요"}
                    </Badge>
                  </div>
                  <dl className="detail-list">
                    <div>
                      <dt>운영체제</dt>
                      <dd>{data.host.os}</dd>
                    </div>
                    <div>
                      <dt>아키텍처</dt>
                      <dd className="mono">{data.host.arch}</dd>
                    </div>
                    <div>
                      <dt>Docker Engine</dt>
                      <dd className="mono">
                        {data.engine.version ||
                          (data.engine.connected
                            ? "버전 확인 불가"
                            : "연결되지 않음")}
                      </dd>
                    </div>
                    <div>
                      <dt>Compose</dt>
                      <dd>{composeStatus(data)}</dd>
                    </div>
                    {data.metrics?.uptimeSeconds !== undefined && (
                      <div>
                        <dt>호스트 가동 시간</dt>
                        <dd>{formatUptime(data.metrics.uptimeSeconds)}</dd>
                      </div>
                    )}
                    <div>
                      <dt>관리 서비스 가동 시간</dt>
                      <dd>{formatUptime(data.host.uptimeSeconds)}</dd>
                    </div>
                  </dl>
                  <button
                    className="panel-link"
                    onClick={() => navigate("system")}
                  >
                    시스템 정보 보기
                    <Icon name="arrow" size={16} />
                  </button>
                </section>
              )}
              {visible.shortcuts && (
                <section className="panel quick-panel">
                  <div className="panel-header">
                    <div>
                      <h2>빠른 작업</h2>
                      <p>자주 사용하는 관리 화면으로 이동</p>
                    </div>
                    <span className="panel-icon">
                      <Icon name="terminal" />
                    </span>
                  </div>
                  {[
                    {
                      page: "containers" as const,
                      icon: "box" as const,
                      title: "컨테이너 관리",
                      description: "실행 상태, 자원 사용량, 재시작 정책 확인",
                    },
                    {
                      page: "images" as const,
                      icon: "download" as const,
                      title: manage ? "이미지 가져오기" : "이미지 확인",
                      description: manage
                        ? "레지스트리에서 실행할 이미지 준비"
                        : "보관된 이미지의 태그와 크기 확인",
                    },
                    {
                      page: "compose" as const,
                      icon: "folder" as const,
                      title: manage ? "Compose 배포" : "Compose 이력",
                      description: manage
                        ? "프로젝트 구성 검토 및 배포 이력 확인"
                        : "프로젝트별 배포 결과 확인",
                    },
                    {
                      page: "storage" as const,
                      icon: "drive" as const,
                      title: "저장소 확인",
                      description: "디스크 사용량과 볼륨의 영향 범위 확인",
                    },
                    ...(manage
                      ? [
                          {
                            page: "backups" as const,
                            icon: "shield" as const,
                            title: "백업 · 복원",
                            description:
                              data.configured?.backup === false
                                ? "관리 백업 미설정 · 저장소 등록 안내"
                                : "관리 데이터 정책과 복원 시점 확인",
                          },
                        ]
                      : []),
                  ].map((link) => (
                    <button
                      key={link.page}
                      className="quick-link"
                      onClick={() => navigate(link.page)}
                    >
                      <span className="quick-link-icon">
                        <Icon name={link.icon} size={21} />
                      </span>
                      <span>
                        <strong>{link.title}</strong>
                        <small>{link.description}</small>
                      </span>
                      <Icon name="chevron" size={17} />
                    </button>
                  ))}
                </section>
              )}
            </div>
          )}
          {visible.jobs && (
            <section className="panel jobs-panel">
              <div className="panel-header">
                <div>
                  <h2>
                    최근 작업
                    <span className="count-pill">
                      {Math.min(data.jobs.length, 5)}
                    </span>
                  </h2>
                  <p>관리 콘솔에서 요청한 최근 작업입니다.</p>
                </div>
                <button
                  className="text-button"
                  onClick={() => navigate("jobs")}
                >
                  전체 작업 보기
                  <Icon name="arrow" size={15} />
                </button>
              </div>
              {data.jobs.length ? (
                <JobsTable jobs={data.jobs.slice(0, 5)} />
              ) : (
                <Empty
                  title="아직 실행한 작업이 없습니다"
                  description="컨테이너 생성이나 이미지 가져오기를 시작하면 여기에 기록됩니다."
                  icon="activity"
                />
              )}
            </section>
          )}
          <div className="observed-time">
            <span className="observation-dot" />
            {remote.updatedAt
              ? `${remote.updatedAt.toLocaleTimeString("ko-KR")}에 확인 · ${cadence}`
              : "상태 조회 중"}
            <span>접속 계정 {session.user.username}</span>
          </div>
        </>
      ) : null}
    </div>
  );
}

export function SystemPage() {
  const remote = useRemote("/dashboard", parseDashboard, 15000);
  const data = remote.data;
  const services = data?.configured;
  const capabilities = [
    {
      name: "Docker 리소스 관리",
      description: "컨테이너, 이미지, 볼륨, 네트워크",
      state: data?.engine.connected
        ? data.engine.errorCode
          ? "일부 조회 실패"
          : "연결됨"
        : "연결 불가",
    },
    {
      name: "계정 · 역할 · 감사",
      description: "로컬 계정, 권한 검사, 세션, 작업 및 감사 기록",
      state: "기본 제공",
    },
    {
      name: "Compose 배포",
      description:
        "앱 템플릿과 Compose 구성 검토 · 실제 배포에는 Linux 실행기 필요",
      state: data ? composeStatus(data) : "확인 불가",
    },
    ...(
      [
        ["backup", "관리 백업", "관리 DB와 키의 백업 및 분리 복원"],
        ["recovery", "앱 백업 · 복원", "데이터베이스와 파일의 복원 세트 검증"],
        ["update", "OS 업데이트", "서명 이미지, A/B 부팅과 복구"],
        ["fleet", "다중 장비 관리", "장비 등록 및 단계별 배포"],
      ] as const
    ).map(([id, name, description]) => ({
      name,
      description,
      state: services ? (services[id] ? "설정됨" : "미설정") : "확인 불가",
    })),
    {
      name: "GPU 가속",
      description:
        "이 버전에는 드라이버와 컨테이너의 GPU 접근을 검증한 실행 프로필이 없어 GPU를 할당할 수 없습니다. 장착 여부는 확인하지 않습니다.",
      state: "비활성",
    },
    {
      name: "장치 직접 연결 · 대체 런타임 · 체크포인트",
      description:
        "각 기능에 필요한 전용 실행 프로필이 없습니다. 특권 모드로 권한을 확대하지 않습니다.",
      state: "비활성",
    },
    {
      name: "외부 서비스 확장",
      description:
        "이 버전에서는 장비별 외부 서비스 확장 프로필을 제공하지 않습니다.",
      state: "미지원",
    },
  ];
  return (
    <>
      <Header
        title="시스템"
        english="HOST & CAPABILITIES"
        description="실제 호스트 정보와 현재 버전에서 제공하는 기능 범위를 확인하세요."
      >
        <Refresh busy={remote.loading} onClick={remote.refresh} />
      </Header>
      {remote.error !== undefined && (
        <ErrorNotice error={remote.error} onRetry={remote.refresh} />
      )}
      <div className="notice notice-warning">
        <Icon name="warning" />
        <div>
          <strong>개발 프리뷰 · 운영 OS 인수 전</strong>
          <p>
            현재 화면은 관리 서비스의 구현 범위를 보여줍니다. 이 정보가 서명된
            OS 설치·실장비 부팅·업데이트·복원 시험의 통과를 뜻하지 않습니다.
          </p>
        </div>
      </div>
      {remote.loading && !data ? (
        <Loading />
      ) : (
        data &&
        !remote.error && (
          <>
            {data.metrics && (
              <HostSummary
                metrics={data.metrics}
                observedAt={remote.updatedAt}
              />
            )}
            <section className="panel system-inventory">
              <div className="panel-header">
                <div>
                  <h2>호스트 인벤토리</h2>
                  <p>현재 관리 서비스가 반환한 실제 정보</p>
                </div>
                <Icon name="server" size={24} />
              </div>
              <dl className="detail-list">
                <div>
                  <dt>호스트 이름</dt>
                  <dd>{data.host.hostname}</dd>
                </div>
                <div>
                  <dt>운영체제</dt>
                  <dd>{data.host.os}</dd>
                </div>
                <div>
                  <dt>아키텍처</dt>
                  <dd className="mono">{data.host.arch}</dd>
                </div>
                {data.metrics?.uptimeSeconds !== undefined && (
                  <div>
                    <dt>호스트 가동 시간</dt>
                    <dd>{formatUptime(data.metrics.uptimeSeconds)}</dd>
                  </div>
                )}
                {data.metrics?.inodes && (
                  <div>
                    <dt>데이터 디스크 가용 inode</dt>
                    <dd>
                      {data.metrics.inodes.available.toLocaleString("ko-KR")} /{" "}
                      {data.metrics.inodes.total.toLocaleString("ko-KR")}
                    </dd>
                  </div>
                )}
                <div>
                  <dt>관리 서비스 가동 시간</dt>
                  <dd>{formatUptime(data.host.uptimeSeconds)}</dd>
                </div>
                <div className="system-reading">
                  <dt>스왑</dt>
                  <dd>
                    {data.metrics?.swap
                      ? "RAM과 별도로 메모리 페이지를 옮겨 두는 공간입니다. 사용량만으로 메모리 부족을 판단하지 않습니다."
                      : "이 호스트에서 스왑 정보가 제공되지 않습니다."}
                  </dd>
                </div>
                <div className="system-reading">
                  <dt>메모리 압력 (PSI)</dt>
                  <dd>
                    {data.metrics?.memoryPressure
                      ? "최근 10초 평균으로 메모리 때문에 한 개 이상의 작업이 대기한 시간과 모든 활성 작업이 대기한 시간의 비율입니다."
                      : "Linux 커널의 메모리 압력 정보가 제공되지 않습니다."}
                  </dd>
                </div>
                <div>
                  <dt>Docker Engine 연결</dt>
                  <dd>
                    <Badge tone={data.engine.connected ? "good" : "warn"}>
                      {data.engine.connected ? "연결됨" : "연결 불가"}
                    </Badge>
                  </dd>
                </div>
                <div>
                  <dt>Docker Engine 버전</dt>
                  <dd className="mono">{data.engine.version || "확인 불가"}</dd>
                </div>
                <div>
                  <dt>Engine API 버전</dt>
                  <dd className="mono">
                    {data.engine.apiVersion || "확인 불가"}
                  </dd>
                </div>
                {data.engine.errorCode && (
                  <div>
                    <dt>연결 진단 코드</dt>
                    <dd className="mono">{data.engine.errorCode}</dd>
                  </div>
                )}
              </dl>
            </section>
          </>
        )
      )}
      {data && !remote.error && (
        <section className="panel capabilities-panel">
          <div className="panel-header">
            <div>
              <h2>기능 제공 범위</h2>
              <p>
                설정 여부는 관리 서버 기준입니다. 서비스의 실제 작동 상태는 각
                메뉴에서 확인하세요.
              </p>
            </div>
            <Icon name="layers" size={23} />
          </div>
          {capabilities.map((capability) => {
            const available = [
              "기본 제공",
              "연결됨",
              "설정됨",
              "실행기 활성화",
            ].includes(capability.state);
            return (
              <div className="capability-row" key={capability.name}>
                <span
                  className={`capability-icon ${available ? "available" : ""}`}
                >
                  <Icon name={available ? "check" : "clock"} size={19} />
                </span>
                <div>
                  <strong>{capability.name}</strong>
                  <p>{capability.description}</p>
                </div>
                <Badge tone={available ? "good" : "neutral"}>
                  {capability.state}
                </Badge>
              </div>
            );
          })}
        </section>
      )}
    </>
  );
}
function formatUptime(seconds: number): string {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return days
    ? `${days}일 ${hours}시간`
    : hours
      ? `${hours}시간 ${minutes}분`
      : `${minutes}분`;
}
