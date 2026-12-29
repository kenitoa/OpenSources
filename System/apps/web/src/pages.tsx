import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import {
  parseList,
  canManageUsers,
  canOperate,
  formatBytes,
  formatDate,
  parseAudit,
  parseContainer,
  parseImage,
  parseJob,
  parseNetwork,
  parseProject,
  parseUser,
  parseVolume,
  shortId,
} from "./api";
import type { Audit, Container, Parser, Session } from "./api";
import type { Page } from "./App";
import { Badge, Empty, ErrorNotice, Icon, Loading } from "./components";
import type { IconName } from "./components";
import { useRemote } from "./hooks";
import { ContainerDetails } from "./container-details";
import { Header, Refresh, StateBadge, JobsTable } from "./view-components";
import {
  ContainerActionDialog,
  CreateDialog,
  LogsDialog,
  containerName,
} from "./resource-dialogs";
import type { ContainerAction, CreateKind } from "./resource-dialogs";

const pageMeta: Record<
  ResourceKind,
  {
    title: string;
    english: string;
    description: string;
    icon: IconName;
    action?: string;
  }
> = {
  containers: {
    title: "컨테이너",
    english: "CONTAINERS",
    description: "실행 중인 워크로드와 컨테이너의 상태를 관리하세요.",
    icon: "box",
    action: "컨테이너 만들기",
  },
  images: {
    title: "이미지",
    english: "IMAGES",
    description: "이 호스트에 저장된 컨테이너 이미지와 태그입니다.",
    icon: "layers",
    action: "이미지 가져오기",
  },
  volumes: {
    title: "볼륨",
    english: "PERSISTENT DATA",
    description: "컨테이너의 수명과 별도로 영속 데이터를 보관합니다.",
    icon: "drive",
    action: "볼륨 만들기",
  },
  networks: {
    title: "네트워크",
    english: "NETWORKS",
    description: "워크로드 간 통신을 위한 Docker 네트워크입니다.",
    icon: "network",
    action: "네트워크 만들기",
  },
  projects: {
    title: "프로젝트",
    english: "PROJECTS",
    description: "워크로드를 정리할 프로젝트 이름과 설명을 등록하세요.",
    icon: "folder",
    action: "프로젝트 만들기",
  },
  jobs: {
    title: "작업 기록",
    english: "OPERATIONS",
    description: "비동기 작업의 진행 상태와 실행 결과를 확인하세요.",
    icon: "activity",
  },
  "audit-events": {
    title: "감사 로그",
    english: "AUDIT TRAIL",
    description: "누가, 언제, 어떤 작업을 요청했는지 추적합니다.",
    icon: "shield",
  },
  users: {
    title: "사용자 · 권한",
    english: "ACCESS MANAGEMENT",
    description: "사용자별 역할을 통해 운영 권한을 관리합니다.",
    icon: "users",
    action: "사용자 추가",
  },
};
type ResourceKind = Exclude<
  Page,
  | "access"
  | "storage"
  | "catalog"
  | "overview"
  | "system"
  | "compose"
  | "fleet"
  | "backups"
  | "updates"
  | "application-recovery"
>;
function Collection<T>({
  page,
  session,
  parser,
  children,
  query,
  setQuery,
  extra,
  canCreate,
}: {
  page: ResourceKind;
  session: Session;
  parser: Parser<T>;
  children: (items: T[], refresh: () => void) => ReactNode;
  query: string;
  setQuery: (value: string) => void;
  extra?: ReactNode;
  canCreate?: boolean;
}) {
  const meta = pageMeta[page];
  const limit = 25;
  const [filter, setFilter] = useState({ q: "", offset: 0 });
  const pending = query.trim() !== filter.q;
  useEffect(() => {
    const timer = window.setTimeout(
      () =>
        setFilter((current) =>
          current.q === query.trim() ? current : { q: query.trim(), offset: 0 },
        ),
      250,
    );
    return () => window.clearTimeout(timer);
  }, [query]);
  const remote = useRemote(
    `/${page}?limit=${limit}&offset=${filter.offset}${filter.q ? "&q=" + encodeURIComponent(filter.q) : ""}`,
    parseList(parser),
    page === "jobs" ? 5000 : page === "containers" ? 15000 : 0,
  );
  const [createOpen, setCreateOpen] = useState(false);
  const data = remote.data?.items;
  const canAdd =
    canCreate ??
    (page === "users"
      ? canManageUsers(session.user.role)
      : page === "projects"
        ? session.user.role !== "viewer"
        : canOperate(session.user.role));
  return (
    <>
      <Header
        title={meta.title}
        english={meta.english}
        description={meta.description}
      >
        <Refresh busy={remote.loading} onClick={remote.refresh} />
        {meta.action && canAdd && (
          <button
            className="button button-primary"
            onClick={() => setCreateOpen(true)}
          >
            <Icon name={page === "images" ? "download" : "plus"} />
            {meta.action}
          </button>
        )}
      </Header>
      {extra}
      {remote.error !== undefined && (
        <ErrorNotice error={remote.error} onRetry={remote.refresh} />
      )}
      <section className="panel resource-panel">
        <div className="resource-toolbar">
          <div className="resource-toolbar-title">
            <Icon name={meta.icon} size={19} />
            <strong>{filter.q ? "검색 결과" : meta.title}</strong>
            <span className="count-pill">
              {data ? (remote.data?.total ?? data.length) : "—"}
            </span>
          </div>
          <label className="search-field">
            <Icon name="search" size={17} />
            <input
              aria-label={`${meta.title} 검색`}
              type="search"
              maxLength={64}
              placeholder={
                page === "jobs"
                  ? "작업, 대상, 상태, 오류 검색"
                  : page === "containers"
                    ? "이름, 이미지, 상태 검색"
                    : "이름 또는 ID로 검색"
              }
              value={query}
              onChange={(event) => setQuery(event.target.value)}
            />
          </label>
        </div>
        {pending || (remote.loading && !data) ? (
          <Loading />
        ) : data && !remote.error ? (
          children(data, remote.refresh)
        ) : (
          <Empty
            title="데이터를 불러오지 못했습니다"
            description="상단 오류 안내를 확인하고 다시 조회해 주세요."
            icon={meta.icon}
          />
        )}
        {remote.updatedAt && (
          <div className="table-footer">
            {data && (
              <div className="pagination">
                <button
                  className="button button-small button-ghost"
                  disabled={pending || !filter.offset || remote.loading}
                  onClick={() =>
                    setFilter({
                      ...filter,
                      offset: Math.max(0, filter.offset - limit),
                    })
                  }
                >
                  이전
                </button>
                <span aria-live="polite">
                  {data.length
                    ? `${filter.offset + 1}–${filter.offset + data.length}번`
                    : "결과 없음"}
                  {remote.data?.total !== undefined &&
                    ` / ${remote.data.total}개`}
                </span>
                <button
                  className="button button-small button-ghost"
                  disabled={
                    pending ||
                    !remote.data?.hasMore ||
                    remote.loading ||
                    filter.offset + limit > 1000000
                  }
                  onClick={() =>
                    setFilter({ ...filter, offset: filter.offset + limit })
                  }
                >
                  다음
                </button>
              </div>
            )}
            <span>
              {remote.updatedAt.toLocaleTimeString("ko-KR")}에 확인
              {remote.loading ? " · 갱신 중" : ""}
            </span>
          </div>
        )}
      </section>
      {createOpen && (
        <CreateDialog
          kind={page as CreateKind}
          session={session}
          onClose={() => setCreateOpen(false)}
          onCreated={() => {
            setCreateOpen(false);
            remote.refresh();
          }}
        />
      )}
    </>
  );
}
function NoResources({ page, query }: { page: ResourceKind; query: string }) {
  return (
    <Empty
      title={
        query
          ? "검색 결과가 없습니다"
          : `아직 ${pageMeta[page].title}${page === "images" ? "가" : "이"} 없습니다`
      }
      description={
        query
          ? "검색어를 바꾸거나 검색 필드를 비워 전체 목록을 확인하세요."
          : page === "jobs"
            ? "워크로드 작업을 요청하면 진행 상태와 결과가 표시됩니다."
            : page === "audit-events"
              ? "서버에 기록된 감사 이벤트가 없습니다."
              : "이 호스트의 리소스가 여기에 표시됩니다."
      }
      icon={pageMeta[page].icon}
    />
  );
}

export function ResourcePage({
  page,
  session,
  query,
  setQuery,
  navigate,
}: {
  page: ResourceKind;
  session: Session;
  query: string;
  setQuery: (value: string) => void;
  navigate: (page: Page) => void;
}) {
  const props = { page, session, query, setQuery };
  if (page === "containers") return <ContainersPage {...props} />;
  if (page === "images")
    return (
      <Collection {...props} parser={parseImage}>
        {(rows) => {
          return rows.length ? (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th scope="col">이미지 · 태그</th>
                    <th scope="col">이미지 ID</th>
                    <th scope="col">크기</th>
                    <th scope="col">생성일</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <ResourceName
                          icon="layers"
                          name={item.tags[0] || "태그 없음"}
                          subtitle={item.tags.slice(1).join(", ")}
                        />
                      </td>
                      <td className="mono text-muted">{shortId(item.id)}</td>
                      <td>{formatBytes(item.size)}</td>
                      <td className="text-muted">{formatDate(item.created)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <NoResources page={page} query={query} />
          );
        }}
      </Collection>
    );
  if (page === "volumes")
    return (
      <Collection
        {...props}
        parser={parseVolume}
        extra={
          <div className="info-line">
            <Icon name="drive" size={17} />
            볼륨의 실제 데이터는 호스트에 저장됩니다. 백업·복원 기능은 후속
            단계에서 제공됩니다.
          </div>
        }
      >
        {(rows) => {
          return rows.length ? (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th scope="col">볼륨 이름</th>
                    <th scope="col">드라이버</th>
                    <th scope="col">범위</th>
                    <th scope="col">마운트 경로</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((item) => (
                    <tr key={item.name}>
                      <td>
                        <ResourceName icon="drive" name={item.name} />
                      </td>
                      <td>
                        <span className="code-tag">{item.driver}</span>
                      </td>
                      <td>{item.scope}</td>
                      <td className="mono text-muted path-cell">
                        {item.mountpoint || "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <NoResources page={page} query={query} />
          );
        }}
      </Collection>
    );
  if (page === "networks")
    return (
      <Collection {...props} parser={parseNetwork}>
        {(rows) => {
          return rows.length ? (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th scope="col">네트워크 이름</th>
                    <th scope="col">드라이버</th>
                    <th scope="col">범위</th>
                    <th scope="col">외부 통신</th>
                    <th scope="col">네트워크 ID</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <ResourceName icon="network" name={item.name} />
                      </td>
                      <td>
                        <span className="code-tag">{item.driver}</span>
                      </td>
                      <td>{item.scope}</td>
                      <td>
                        <Badge tone={item.internal ? "info" : "neutral"}>
                          {item.internal ? "내부 전용" : "허용"}
                        </Badge>
                      </td>
                      <td className="mono text-muted">{shortId(item.id)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <NoResources page={page} query={query} />
          );
        }}
      </Collection>
    );
  if (page === "projects")
    return (
      <Collection
        {...props}
        parser={parseProject}
        extra={
          <div className="info-line">
            <Icon name="folder" size={17} />
            프로젝트를 등록한 뒤{" "}
            <a className="text-button" href="#compose">
              Compose 배포
            </a>
            에서 구성을 검토하고 배포하세요.
          </div>
        }
      >
        {(rows) => {
          return rows.length ? (
            <div className="project-grid">
              {rows.map((item) => (
                <article className="project-card" key={item.id}>
                  <div>
                    <span className="project-icon">
                      <Icon name="folder" size={23} />
                    </span>
                    <Badge>관리 기록</Badge>
                  </div>
                  <h2>{item.name}</h2>
                  <p>{item.description || "등록된 설명이 없습니다."}</p>
                  <footer>
                    <span>{formatDate(item.createdAt)}</span>
                    <span className="mono">{shortId(item.id)}</span>
                  </footer>
                </article>
              ))}
            </div>
          ) : (
            <NoResources page={page} query={query} />
          );
        }}
      </Collection>
    );
  if (page === "jobs")
    return (
      <Collection
        {...props}
        parser={parseJob}
        extra={
          <div className="info-line">
            <Icon name="clock" size={17} />
            진행 상태는 5초마다 갱신됩니다. 결과가 불명확한 작업은 중복 요청
            전에 실제 상태를 확인하세요.
          </div>
        }
      >
        {(rows, refresh) => {
          return rows.length ? (
            <JobsTable jobs={rows} session={session} refresh={refresh} />
          ) : (
            <NoResources page={page} query={query} />
          );
        }}
      </Collection>
    );
  if (page === "audit-events")
    return canManageUsers(session.user.role) ? (
      <Collection {...props} parser={parseAudit}>
        {(rows) => {
          return rows.length ? (
            <AuditTable rows={rows} />
          ) : (
            <NoResources page={page} query={query} />
          );
        }}
      </Collection>
    ) : (
      <Empty
        title="관리자 권한이 필요합니다"
        description="감사 로그는 소유자와 관리자만 조회할 수 있습니다."
        icon="shield"
      />
    );
  if (!canManageUsers(session.user.role))
    return (
      <Empty
        title="관리자 권한이 필요합니다"
        description="사용자 관리는 소유자와 관리자만 사용할 수 있습니다."
        icon="shield"
        action={
          <button
            className="button button-ghost"
            onClick={() => navigate("overview")}
          >
            운영 개요로 이동
          </button>
        }
      />
    );
  return (
    <Collection {...props} parser={parseUser}>
      {(rows) => {
        return rows.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th scope="col">사용자</th>
                  <th scope="col">역할</th>
                  <th scope="col">사용자 ID</th>
                  <th scope="col">권한 범위</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <ResourceName
                        icon="users"
                        name={item.username}
                        subtitle={
                          item.id === session.user.id
                            ? "현재 로그인한 계정"
                            : undefined
                        }
                      />
                    </td>
                    <td>
                      <Badge tone={item.role === "owner" ? "good" : "neutral"}>
                        {roleName(item.role)}
                      </Badge>
                    </td>
                    <td className="mono text-muted">{shortId(item.id)}</td>
                    <td className="text-muted">
                      {item.role === "owner"
                        ? "장비 소유 및 전체 관리"
                        : item.role === "admin"
                          ? "리소스 및 사용자 관리"
                          : item.role === "operator"
                            ? "프로젝트 기록 관리 · Docker 조회"
                            : "조회"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <NoResources page={page} query={query} />
        );
      }}
    </Collection>
  );
}

function ResourceName({
  name,
  subtitle,
  icon,
}: {
  name: string;
  subtitle?: string;
  icon: IconName;
}) {
  return (
    <div className="resource-name">
      <span className="resource-icon">
        <Icon name={icon} size={18} />
      </span>
      <div>
        <strong title={name}>{name}</strong>
        {subtitle && <small title={subtitle}>{subtitle}</small>}
      </div>
    </div>
  );
}
function AuditTable({ rows }: { rows: Audit[] }) {
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            <th scope="col">이벤트</th>
            <th scope="col">실행 계정 ID</th>
            <th scope="col">대상</th>
            <th scope="col">결과</th>
            <th scope="col">기록 시각</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((item) => (
            <tr key={item.id}>
              <td>
                <ResourceName
                  icon="shield"
                  name={item.operation}
                  subtitle={shortId(item.id)}
                />
              </td>
              <td className="mono">{shortId(item.actorId)}</td>
              <td className="mono text-muted">
                {item.targetId ? shortId(item.targetId) : "—"}
              </td>
              <td>
                <StateBadge state={item.outcome} />
              </td>
              <td className="text-muted nowrap">
                {formatDate(item.createdAt)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ContainersPage(props: {
  page: ResourceKind;
  session: Session;
  query: string;
  setQuery: (value: string) => void;
}) {
  const [selectedAction, setSelectedAction] = useState<ContainerAction>();
  const [logs, setLogs] = useState<Container>();
  const [details, setDetails] = useState<Container>();
  return (
    <>
      <Collection
        {...props}
        parser={parseContainer}
        extra={
          <div className="info-line">
            <Icon name="shield" size={17} />
            Dotger에서 만든 관리 대상 컨테이너만 상태를 변경할 수 있습니다. 외부
            컨테이너는 조회 전용입니다.
          </div>
        }
      >
        {(rows, refresh) => {
          return rows.length ? (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th scope="col">컨테이너</th>
                    <th scope="col">상태</th>
                    <th scope="col">이미지</th>
                    <th scope="col">포트</th>
                    <th scope="col">작업</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <ResourceName
                          icon="box"
                          name={containerName(item)}
                          subtitle={`${shortId(item.id)} · ${item.managed ? "Dotger 관리" : "외부 생성"}`}
                        />
                      </td>
                      <td>
                        <StateBadge state={item.state} />
                        <small className="cell-subtitle">{item.status}</small>
                      </td>
                      <td className="mono image-cell" title={item.image}>
                        {item.image}
                      </td>
                      <td className="mono text-muted">
                        {item.ports.length
                          ? item.ports
                              .map(
                                (port) =>
                                  `${port.publicPort ? `${port.publicPort} → ` : ""}${port.privatePort}/${port.type}`,
                              )
                              .join(", ")
                          : "—"}
                      </td>
                      <td>
                        <div className="row-actions">
                          {/^[a-f0-9]{64}$/.test(item.id) && (
                            <button
                              className="icon-button"
                              aria-label={`${containerName(item)} 상세 정보`}
                              title="상태 및 자원 확인"
                              onClick={() => setDetails(item)}
                            >
                              <Icon name="activity" size={17} />
                            </button>
                          )}
                          {canManageUsers(props.session.user.role) && (
                            <button
                              className="icon-button"
                              aria-label={`${containerName(item)} 로그 보기`}
                              title="로그 보기"
                              onClick={() => setLogs(item)}
                            >
                              <Icon name="terminal" size={17} />
                            </button>
                          )}
                          {canOperate(props.session.user.role) &&
                            item.managed && (
                              <>
                                {item.state === "running" ? (
                                  <>
                                    <button
                                      className="icon-button"
                                      aria-label={`${containerName(item)} 재시작`}
                                      title="재시작"
                                      onClick={() =>
                                        setSelectedAction({
                                          container: item,
                                          action: "restart",
                                          refresh,
                                        })
                                      }
                                    >
                                      <Icon name="refresh" size={16} />
                                    </button>
                                    <button
                                      className="icon-button"
                                      aria-label={`${containerName(item)} 중지`}
                                      title="중지"
                                      onClick={() =>
                                        setSelectedAction({
                                          container: item,
                                          action: "stop",
                                          refresh,
                                        })
                                      }
                                    >
                                      <Icon name="stop" size={16} />
                                    </button>
                                  </>
                                ) : (
                                  <button
                                    className="icon-button"
                                    aria-label={`${containerName(item)} 시작`}
                                    title="시작"
                                    onClick={() =>
                                      setSelectedAction({
                                        container: item,
                                        action: "start",
                                        refresh,
                                      })
                                    }
                                  >
                                    <Icon name="play" size={16} />
                                  </button>
                                )}
                                <button
                                  className="icon-button icon-danger"
                                  aria-label={`${containerName(item)} 삭제`}
                                  title="삭제"
                                  onClick={() =>
                                    setSelectedAction({
                                      container: item,
                                      action: "remove",
                                      refresh,
                                    })
                                  }
                                >
                                  <Icon name="trash" size={16} />
                                </button>
                              </>
                            )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <NoResources page="containers" query={props.query} />
          );
        }}
      </Collection>
      {details && (
        <ContainerDetails
          container={details}
          onClose={() => setDetails(undefined)}
        />
      )}
      {logs && (
        <LogsDialog container={logs} onClose={() => setLogs(undefined)} />
      )}
      {selectedAction && (
        <ContainerActionDialog
          selected={selectedAction}
          session={props.session}
          onClose={() => setSelectedAction(undefined)}
        />
      )}
    </>
  );
}
function roleName(role: string): string {
  return (
    (
      {
        owner: "소유자",
        admin: "관리자",
        operator: "운영자",
        viewer: "조회자",
      } as Record<string, string>
    )[role] ?? role
  );
}
