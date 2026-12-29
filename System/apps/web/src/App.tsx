import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import {
  ApiError,
  canManageUsers,
  parseBootstrap,
  parseSession,
  request,
  errorMessage,
} from "./api";
import type { Bootstrap, Session } from "./api";
import { ErrorNotice, Field, Icon, Loading, Logo } from "./components";
import type { IconName } from "./components";
import { ResourcePage } from "./pages";
import { DashboardPage, SystemPage } from "./monitor-pages";
import { ComposePage } from "./compose-page";
import { FleetPage } from "./fleet-page";
import { BackupPage } from "./backup-page";
import { OperationsPage } from "./operations-page";
import { ApplicationRecoveryPage } from "./application-recovery-page";
import { CatalogPage } from "./catalog-page";
import { AccessPage, StoragePage } from "./infrastructure";

export type Page =
  | "catalog"
  | "access"
  | "storage"
  | "overview"
  | "containers"
  | "images"
  | "volumes"
  | "networks"
  | "projects"
  | "compose"
  | "fleet"
  | "backups"
  | "updates"
  | "application-recovery"
  | "jobs"
  | "audit-events"
  | "users"
  | "system";
const navigation: { id: Page; name: string; icon: IconName; group: string }[] =
  [
    { id: "overview", name: "운영 개요", icon: "grid", group: "워크스페이스" },
    { id: "projects", name: "프로젝트", icon: "folder", group: "워크스페이스" },
    { id: "catalog", name: "앱 카탈로그", icon: "grid", group: "워크스페이스" },
    {
      id: "compose",
      name: "Compose 배포",
      icon: "layers",
      group: "워크스페이스",
    },
    { id: "fleet", name: "다중 장비", icon: "server", group: "워크스페이스" },
    { id: "backups", name: "백업 · 복원", icon: "drive", group: "관리" },
    { id: "updates", name: "OS 업데이트", icon: "layers", group: "관리" },
    {
      id: "application-recovery",
      name: "앱 백업 · 복원",
      icon: "drive",
      group: "관리",
    },
    { id: "containers", name: "컨테이너", icon: "box", group: "리소스" },
    { id: "images", name: "이미지", icon: "layers", group: "리소스" },
    { id: "volumes", name: "볼륨", icon: "drive", group: "리소스" },
    { id: "networks", name: "네트워크", icon: "network", group: "리소스" },
    { id: "access", name: "서비스 접속", icon: "server", group: "리소스" },
    { id: "storage", name: "저장소 분석", icon: "drive", group: "리소스" },
    { id: "jobs", name: "작업 기록", icon: "activity", group: "관리" },
    { id: "audit-events", name: "감사 로그", icon: "shield", group: "관리" },
    { id: "users", name: "사용자 · 권한", icon: "users", group: "관리" },
    { id: "system", name: "시스템", icon: "settings", group: "관리" },
  ];
function getPage(): Page {
  const hash = window.location.hash.slice(1);
  return navigation.some((item) => item.id === hash)
    ? (hash as Page)
    : "overview";
}

export function App() {
  const [bootstrap, setBootstrap] = useState<Bootstrap>();
  const [session, setSession] = useState<Session>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>();
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const abort = new AbortController();
    setLoading(true);
    setError(undefined);
    request("/bootstrap", parseBootstrap, { signal: abort.signal })
      .then(async (value) => {
        if (abort.signal.aborted) return;
        setBootstrap(value);
        if (value.initialized) {
          try {
            const current = await request("/session", parseSession, {
              signal: abort.signal,
            });
            if (!abort.signal.aborted) setSession(current);
          } catch (reason) {
            if (!(reason instanceof ApiError && reason.status === 401))
              throw reason;
          }
        }
      })
      .catch((reason: unknown) => {
        if (!abort.signal.aborted) setError(reason);
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false);
      });
    return () => abort.abort();
  }, [revision]);
  useEffect(() => {
    const expired = () => setSession(undefined);
    window.addEventListener("dotger:session-expired", expired);
    return () => window.removeEventListener("dotger:session-expired", expired);
  }, []);
  if (loading)
    return (
      <div className="initial-loading">
        <Logo large />
        <Loading label="운영 콘솔에 연결하고 있습니다" />
      </div>
    );
  if (error || !bootstrap)
    return (
      <div className="auth-layout">
        <div className="auth-card">
          <Logo large />
          <ErrorNotice
            error={error}
            onRetry={() => setRevision((value) => value + 1)}
          />
        </div>
      </div>
    );
  if (!session)
    return (
      <Auth
        bootstrap={bootstrap}
        onAuthenticated={(value) => {
          window.location.hash = "overview";
          setSession(value);
          setBootstrap({ ...bootstrap, initialized: true });
        }}
      />
    );
  return (
    <Shell
      session={session}
      version={bootstrap.version}
      onLogout={() => setSession(undefined)}
    />
  );
}

function Auth({
  bootstrap,
  onAuthenticated,
}: {
  bootstrap: Bootstrap;
  onAuthenticated: (session: Session) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [pairingToken, setPairingToken] = useState("");
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const setup = !bootstrap.initialized;
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(undefined);
    try {
      const session = await request(
        setup ? "/bootstrap" : "/sessions",
        parseSession,
        {
          method: "POST",
          body: { username, password, ...(setup ? { pairingToken } : {}) },
        },
      );
      setPassword("");
      setPairingToken("");
      onAuthenticated(session);
    } catch (reason) {
      setError(reason);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="auth-layout">
      <div className="auth-story">
        <Logo large />
        <div>
          <span className="eyebrow">YOUR INFRASTRUCTURE. YOUR CONTROL.</span>
          <h1>
            컨테이너 운영의
            <br />
            새로운 시작.
          </h1>
          <p>
            워크로드부터 호스트까지.
            <br />
            당신의 인프라를 하나의 공간에서 관리하세요.
          </p>
          <div className="auth-graphic" aria-hidden="true">
            <span />
            <span />
            <span />
            <Icon name="box" size={68} />
          </div>
        </div>
        <span className="auth-story-footer">
          DOTGER OS <span>LOCAL CONTROL PLANE</span>
        </span>
      </div>
      <main className="auth-main">
        <div className="auth-card">
          <span className="eyebrow">
            {setup ? "WELCOME ABOARD" : "WELCOME BACK"}
          </span>
          <h2>{setup ? "이 장비의 소유자 등록" : "워크스페이스 로그인"}</h2>
          <p className="auth-description">
            {setup
              ? "로컬 콘솔에서 발급한 등록 코드로 첫 관리자 계정을 만드세요."
              : "관리자에게 발급받은 계정으로 안전하게 연결합니다."}
          </p>
          {error !== undefined && <ErrorNotice error={error} />}
          <form onSubmit={submit}>
            <Field
              label="사용자 이름"
              hint={
                setup
                  ? "영문자로 시작하는 3~64자입니다. 숫자, 점, 밑줄, 하이픈도 사용할 수 있습니다."
                  : undefined
              }
            >
              <input
                required
                autoComplete="username"
                name="username"
                pattern={setup ? "[a-zA-Z][a-zA-Z0-9_.\\-]{2,63}" : undefined}
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                minLength={3}
                maxLength={64}
                autoFocus
              />
            </Field>
            <Field
              label="비밀번호"
              hint={setup ? "12자 이상의 비밀번호를 사용하세요." : undefined}
            >
              <input
                required
                type="password"
                autoComplete={setup ? "new-password" : "current-password"}
                name="password"
                value={password}
                minLength={setup ? 12 : 1}
                maxLength={256}
                onChange={(event) => setPassword(event.target.value)}
              />
            </Field>
            {setup && (
              <Field
                label="장비 등록 코드"
                hint="코드는 15분간 유효합니다. 만료되면 설치 장비의 로컬 콘솔에서 R을 누르세요. Windows 개발용은 관리 서비스를 다시 시작하세요."
              >
                <input
                  required
                  type="password"
                  autoComplete="off"
                  name="pairingToken"
                  maxLength={256}
                  value={pairingToken}
                  onChange={(event) => setPairingToken(event.target.value)}
                />
              </Field>
            )}
            <button
              type="submit"
              className="button button-primary auth-submit"
              disabled={busy}
            >
              {busy ? (
                <span className="spinner" />
              ) : (
                <Icon name={setup ? "shield" : "arrow"} />
              )}
              {busy
                ? "연결 중…"
                : setup
                  ? "소유자 등록하고 시작하기"
                  : "워크스페이스 연결"}
            </button>
          </form>
          <div className="auth-security">
            <Icon name="shield" size={16} />
            <span>자격 증명은 이 장비의 관리 서비스에서 확인합니다.</span>
          </div>
        </div>
        <footer className="auth-footer">
          Dotger OS <span>{bootstrap.version}</span>
        </footer>
      </main>
    </div>
  );
}

function Shell({
  session,
  version,
  onLogout,
}: {
  session: Session;
  version: string;
  onLogout: () => void;
}) {
  const [page, setPage] = useState<Page>(getPage);
  const [draft, setDraft] = useState<string>();
  const [mobileNav, setMobileNav] = useState(false);
  const [query, setQuery] = useState("");
  const [logoutBusy, setLogoutBusy] = useState(false);
  const [logoutError, setLogoutError] = useState("");
  useEffect(() => {
    const changed = () => {
      const next = getPage();
      if (next !== "compose") setDraft(undefined);
      setPage(next);
      setQuery("");
      setMobileNav(false);
    };
    window.addEventListener("hashchange", changed);
    return () => window.removeEventListener("hashchange", changed);
  }, []);
  const navigate = (next: Page) => {
    window.location.hash = next;
    setPage(next);
    setQuery("");
    setMobileNav(false);
  };
  async function logout() {
    setLogoutBusy(true);
    setLogoutError("");
    try {
      await request("/session", () => null, {
        method: "DELETE",
        csrf: session.csrfToken,
      });
      onLogout();
    } catch (reason) {
      setLogoutError(errorMessage(reason));
    } finally {
      setLogoutBusy(false);
    }
  }
  const permittedNav = navigation.filter(
    (item) =>
      !["users", "audit-events"].includes(item.id) ||
      canManageUsers(session.user.role),
  );
  return (
    <div className="app-shell">
      <a
        className="skip-link"
        href="#main-content"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("main-content")?.focus();
        }}
      >
        본문으로 건너뛰기
      </a>
      {mobileNav && (
        <button
          className="nav-backdrop"
          aria-label="메뉴 닫기"
          onClick={() => setMobileNav(false)}
        />
      )}
      <aside className={`sidebar ${mobileNav ? "sidebar-open" : ""}`}>
        <a
          className="brand-link"
          href="#overview"
          aria-label="Dotger OS 운영 개요"
        >
          <Logo />
        </a>
        <div className="workspace-label">
          <span className="workspace-avatar">
            <Icon name="server" size={17} />
          </span>
          <span>
            로컬 워크스페이스<small>이 장비의 운영 콘솔</small>
          </span>
          <Icon name="chevron" size={14} />
        </div>
        <nav aria-label="주 메뉴">
          {["워크스페이스", "리소스", "관리"].map((group) => (
            <div className="nav-group" key={group}>
              <span className="nav-group-label">{group}</span>
              {permittedNav
                .filter((item) => item.group === group)
                .map((item) => (
                  <a
                    key={item.id}
                    href={`#${item.id}`}
                    onClick={() => setMobileNav(false)}
                    className={`nav-item ${page === item.id ? "active" : ""}`}
                    aria-current={page === item.id ? "page" : undefined}
                  >
                    <Icon name={item.icon} />
                    <span>{item.name}</span>
                    {page === item.id && <span className="nav-active-dot" />}
                  </a>
                ))}
            </div>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="release-label">
            <span className="release-icon">
              <Icon name="layers" size={18} />
            </span>
            <span>
              Dotger OS<small>{version} · 개발 프리뷰</small>
            </span>
          </div>
          <div className="user-card">
            <span className="user-avatar">
              {session.user.username.slice(0, 1).toUpperCase()}
            </span>
            <div>
              <strong>{session.user.username}</strong>
              <small>{roleLabel(session.user.role)}</small>
            </div>
            <button
              className="icon-button"
              aria-label="로그아웃"
              title="로그아웃"
              disabled={logoutBusy}
              onClick={() => void logout()}
            >
              <Icon name="logout" size={17} />
            </button>
          </div>
        </div>
      </aside>
      <div className="main-shell">
        <header className="topbar">
          <div className="breadcrumb">
            <button
              className="icon-button mobile-menu"
              aria-label="메뉴 열기"
              aria-expanded={mobileNav}
              onClick={() => setMobileNav(!mobileNav)}
            >
              <Icon name="menu" />
            </button>
            <span className="breadcrumb-root">워크스페이스</span>
            <Icon name="chevron" size={13} />
            <span>{navigation.find((item) => item.id === page)?.name}</span>
          </div>
          <div className="topbar-right">
            <span className="local-label">
              <span />
              LOCAL HOST
            </span>
            <div className="topbar-divider" />
            <span className="topbar-user">
              <Icon name="shield" size={15} />
              {roleLabel(session.user.role)}
            </span>
          </div>
        </header>
        <main id="main-content" className="main-content" tabIndex={-1}>
          {logoutError && (
            <div role="alert" className="notice notice-error">
              {logoutError}
            </div>
          )}
          {page === "overview" ? (
            <DashboardPage session={session} navigate={navigate} />
          ) : page === "system" ? (
            <SystemPage />
          ) : page === "catalog" ? (
            <CatalogPage
              session={session}
              onPrepare={(definition) => {
                setDraft(definition);
                navigate("compose");
              }}
            />
          ) : page === "access" ? (
            <AccessPage session={session} />
          ) : page === "storage" ? (
            <StoragePage />
          ) : page === "compose" ? (
            <ComposePage session={session} initialDraft={draft} />
          ) : page === "fleet" ? (
            <FleetPage session={session} />
          ) : page === "backups" ? (
            <BackupPage session={session} />
          ) : page === "updates" ? (
            <OperationsPage session={session} />
          ) : page === "application-recovery" ? (
            <ApplicationRecoveryPage session={session} />
          ) : (
            <ResourcePage
              key={page}
              page={page}
              session={session}
              query={query}
              setQuery={setQuery}
              navigate={navigate}
            />
          )}
        </main>
        <footer className="shell-footer">
          <span>Dotger OS · 내 인프라를 위한 운영 공간</span>
          <span>관리 플랫폼 · 개발 프리뷰</span>
        </footer>
      </div>
    </div>
  );
}
export function roleLabel(role: string): string {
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
