import { useEffect, useRef, useState } from "react";
import {
  canOperate,
  formatBytes,
  parseEngine,
  parseImage,
  parseList,
  request,
  type Session,
} from "./api";
import {
  templates,
  localDraft,
  templateDraft,
  templatePublishIP,
  type Template,
} from "./catalog";
import {
  Badge,
  Empty,
  ErrorNotice,
  Field,
  Icon,
  Loading,
  Modal,
} from "./components";
import { useRemote } from "./hooks";
import { Header, Refresh } from "./view-components";
import "./infrastructure.css";
import "./catalog.css";

type DraftHandler = (draft: string) => void;

export function TemplateDetails({
  template,
  selected,
  onClose,
}: {
  template: Template;
  selected?: string;
  onClose: () => void;
}) {
  const app = template.definition.services.app;
  const [reference, digest] = app.image.split("@");
  const repository = reference.split(":")[0];
  return (
    <Modal
      title={template.name + " 상세 정보"}
      wide
      onClose={onClose}
      description="Dotger가 작성한 기본 구성의 검토 기록입니다. 편집한 내용은 배포 전에 다시 확인하세요."
    >
      <div className="modal-body catalog-details">
        <h3>출처와 검토 기록</h3>
        <dl>
          <dt>소프트웨어</dt>
          <dd>{template.version}</dd>
          <dt>원저작자</dt>
          <dd>{template.authors}</dd>
          <dt>라이선스</dt>
          <dd>
            {template.license} · 원본 프로젝트 기준입니다. 이미지에 포함된 다른
            패키지에는 별도 조건이 적용될 수 있습니다.
          </dd>
          <dt>이미지</dt>
          <dd>
            <code>docker.io/library/{reference}</code>
          </dd>
          <dt>대상 환경</dt>
          <dd>linux/amd64 · 이미지 목록과 기본 구성을 확인했습니다.</dd>
          <dt>검토일</dt>
          <dd>
            <time dateTime={template.reviewedAt}>{template.reviewedAt}</time> ·
            출처, 메타데이터, 템플릿 설정 검토
          </dd>
          <dt>검증 범위</dt>
          <dd>
            이미지 서명, 취약점과 실제 실행 결과는 이 검토에 포함되지 않습니다.
          </dd>
        </dl>
        <details>
          <summary>전체 다이제스트와 공식 출처</summary>
          <dl>
            <dt>고정 인덱스</dt>
            <dd>
              <code>{digest}</code>
            </dd>
            <dt>amd64</dt>
            <dd>
              <code>{template.amd64Digest}</code>
            </dd>
          </dl>
          <div className="catalog-sources">
            {[
              ["소스 저장소", template.upstream],
              ["라이선스 원문", template.licenseURL],
              ["이미지 빌드 정의", template.buildURL],
              ["Docker Hub", `https://hub.docker.com/_/${repository}`],
            ].map(([title, href]) => (
              <a
                key={href}
                href={href}
                target="_blank"
                rel="noreferrer noopener"
              >
                {title} <span aria-hidden="true">↗</span>
              </a>
            ))}
          </div>
          <small>선택한 외부 사이트를 새 탭으로 엽니다.</small>
        </details>
        <h3>자원과 접근 범위</h3>
        <dl>
          <dt>실행 한도</dt>
          <dd>
            {app["x-dotger-memory-mib"]} MiB · {app.cpus} CPU
          </dd>
          <dt>필요 용량</dt>
          <dd>
            최소 RAM과 설치 디스크는 실측 전입니다. amd64 압축 레이어 합계는{" "}
            {formatBytes(template.compressedBytes)}입니다. 압축 해제, 로그와 앱
            데이터 공간을 추가로 확보하세요. {template.capacity}
          </dd>
          <dt>포트</dt>
          <dd>
            {selected ? `${selected}:8080` : template.endpoint} ·{" "}
            {template.network}
          </dd>
          <dt>외부 통신</dt>
          <dd>
            이미지가 없을 때 Docker Hub에 연결합니다. 실행에 외부
            계정·결제·도메인은 필수가 아닙니다. 이 구성은 외부로 나가는 통신을
            차단하지 않습니다.
          </dd>
          <dt>권한</dt>
          <dd>
            {template.user} · 루트 파일 시스템 읽기 전용 · Linux capability 전체
            제거 · 권한 상승 차단
          </dd>
          <dt>마운트</dt>
          <dd>
            {template.storage}
            {app.volumes && " · 읽기 및 쓰기"}. 호스트 경로와 Docker 소켓은
            연결하지 않습니다.
          </dd>
        </dl>
        <h3>데이터 관리</h3>
        <dl>
          <dt>백업</dt>
          <dd>{template.backup}</dd>
          <dt>업데이트</dt>
          <dd>
            {template.upgrade} 새 다이제스트는 재검토 후 직접 적용하세요. 이미
            설치된 앱은 자동으로 교체되지 않습니다.
          </dd>
        </dl>
      </div>
      <div className="modal-footer">
        <button className="button button-ghost" onClick={onClose}>
          닫기
        </button>
      </div>
    </Modal>
  );
}

function LocalImages({
  onPrepare,
  allowed,
}: {
  onPrepare: DraftHandler;
  allowed: boolean;
}) {
  const [offset, setOffset] = useState(0);
  const { data, error, refresh, loading } = useRemote(
    "/images?limit=12&offset=" + offset,
    parseList(parseImage),
  );
  return (
    <section className="panel inventory-panel">
      <div className="inventory-head">
        <h2>
          <Icon name="layers" />이 호스트의 이미지
        </h2>
        <Refresh busy={loading} onClick={refresh} />
      </div>
      <p className="inventory-caption">
        태그가 있는 이미지를 읽기 전용 루트, 메모리 128 MiB, CPU 0.5개, 포트
        미게시로 시작하는 초안입니다. 실행 명령과 필요한 쓰기 경로를 먼저
        확인하세요.
      </p>
      {!!error && <ErrorNotice error={error} onRetry={refresh} />}
      {loading && !data && <Loading />}
      {data && (
        <>
          {data.items.length ? (
            <ul className="inventory-list">
              {data.items.map((item) => {
                const image = item.tags.find((t) => !!localDraft(t));
                return (
                  <li key={item.id}>
                    <strong>{image || "사용할 태그 없음"}</strong>
                    <span>{formatBytes(item.size)}</span>
                    {image && allowed && (
                      <button
                        className="button button-small"
                        onClick={() =>
                          onPrepare(JSON.stringify(localDraft(image), null, 2))
                        }
                      >
                        초안 만들기
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : (
            <Empty
              title="로컬 이미지 없음"
              description="이미지 메뉴에서 이미지를 가져온 뒤 새로고침하세요."
              icon="layers"
            />
          )}
          {(data.hasMore || offset > 0) && (
            <div className="inventory-pagination">
              <button
                className="button button-small"
                disabled={!offset}
                onClick={() => setOffset(offset - 12)}
              >
                이전
              </button>
              <button
                className="button button-small"
                disabled={!data.hasMore}
                onClick={() => setOffset(offset + 12)}
              >
                다음
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
}

export function CatalogPage({
  session,
  onPrepare,
}: {
  session: Session;
  onPrepare: DraftHandler;
}) {
  const [local, setLocal] = useState(false);
  const [details, setDetails] = useState<Template>();
  const [selected, setSelected] = useState("");
  const [warning, setWarning] = useState("");
  const [checking, setChecking] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const { data, error, refresh, loading } = useRemote(
    "/engine/status",
    parseEngine,
  );
  const allowed = canOperate(session.user.role);
  const engine = allowed && !error && !loading ? data : undefined;
  function resetChoice() {
    pending.current?.abort();
    setSelected("");
    setWarning("");
  }
  function reload() {
    resetChoice();
    refresh();
  }
  async function prepare(template: Template, ip?: string) {
    if (!allowed || pending.current) return;
    if (!ip) {
      const draft = templateDraft(template);
      if (draft) onPrepare(draft);
      return;
    }
    const controller = new AbortController();
    pending.current = controller;
    setChecking(true);
    let draft: string | undefined;
    try {
      const current = await request("/engine/status", parseEngine, {
        signal: controller.signal,
      });
      draft = templateDraft(template, ip, current);
    } catch {
      // A failed live check cannot authorize an old address.
      draft = undefined;
    } finally {
      pending.current = null;
      setChecking(false);
    }
    if (controller.signal.aborted) return;
    if (draft) onPrepare(draft);
    else {
      reload();
      setWarning(
        "연결 상태나 게시 주소를 확인할 수 없습니다. 호스트 내부 전용으로 초기화했습니다. 장비 설정을 확인하고 게시 범위를 다시 선택하세요.",
      );
    }
  }
  return (
    <>
      <Header
        title="앱 카탈로그"
        english="APPLICATIONS"
        description="템플릿을 선택하고 Compose에서 설정을 검토합니다. 새 프로젝트로 배포를 승인할 때까지 서버에 변경 사항이 없습니다."
      >
        <Refresh busy={loading || checking} onClick={reload} />
      </Header>
      <div className="catalog-toolbar">
        <div role="group" aria-label="앱 원본">
          <button
            className="button button-small"
            aria-pressed={!local}
            onClick={() => {
              resetChoice();
              setLocal(false);
            }}
          >
            내장 템플릿
          </button>
          <button
            className="button button-small"
            aria-pressed={local}
            onClick={() => {
              resetChoice();
              setLocal(true);
            }}
          >
            로컬 이미지
          </button>
        </div>
        {data && (
          <Badge tone={data.connected && data.composeEnabled ? "good" : "warn"}>
            {!data.connected
              ? "엔진 연결 필요"
              : data.composeEnabled
                ? "Compose 사용 가능"
                : data.composeEnabled === false
                  ? "Compose 비활성"
                  : "Compose 상태 미확인"}
          </Badge>
        )}
      </div>
      {!!error && <ErrorNotice error={error} onRetry={reload} />}
      {warning && (
        <p className="notice notice-warning" role="alert">
          {warning}
        </p>
      )}
      {!allowed && (
        <p className="inventory-caption">
          초안 작성과 배포는 소유자 및 관리자만 할 수 있습니다.
        </p>
      )}
      {local ? (
        <LocalImages allowed={allowed} onPrepare={onPrepare} />
      ) : (
        <>
          <div className="catalog-grid">
            {templates.map((t) => {
              const app = t.definition.services.app;
              const [image, digest] = app.image.split("@sha256:");
              const available = templatePublishIP(t, engine);
              const active = selected === available ? available : undefined;
              return (
                <article className="panel catalog-entry" key={t.name}>
                  <div className="catalog-entry-heading">
                    <div className="catalog-symbol">
                      <Icon name={t.icon} size={24} />
                    </div>
                    <button
                      className="text-button"
                      aria-haspopup="dialog"
                      aria-label={t.name + " 상세 정보"}
                      onClick={() => setDetails(t)}
                    >
                      상세 정보
                    </button>
                  </div>
                  <h2>{t.name}</h2>
                  <code title={app.image}>
                    {image} · {digest.slice(0, 12)}
                  </code>
                  <p>{t.description}</p>
                  {available && (
                    <div className="catalog-publish">
                      <Field label="정적 웹 서버 게시 범위">
                        <select
                          value={active || ""}
                          disabled={checking}
                          onChange={(e) => {
                            setSelected(e.target.value);
                            setWarning("");
                          }}
                        >
                          <option value="">호스트 내부 · 127.0.0.1</option>
                          <option value={available}>
                            사설 IP · {available}
                          </option>
                        </select>
                      </Field>
                      {active && (
                        <p role="status">
                          해당 주소에 연결할 수 있는 다른 장비도 인증 없이
                          파일을 볼 수 있습니다. 방화벽과 공개할 내용을
                          확인하세요.
                        </p>
                      )}
                    </div>
                  )}
                  <dl>
                    <div>
                      <dt>한도</dt>
                      <dd>
                        {app["x-dotger-memory-mib"]} MiB · {app.cpus} CPU
                      </dd>
                    </div>
                    <div>
                      <dt>접속</dt>
                      <dd>{active ? `${active}:8080` : t.endpoint}</dd>
                    </div>
                    <div>
                      <dt>볼륨</dt>
                      <dd>{t.storage}</dd>
                    </div>
                  </dl>
                  {allowed && (
                    <button
                      className="button button-primary"
                      disabled={checking}
                      onClick={() => void prepare(t, active)}
                    >
                      {t.name} 검토
                      <Icon name="arrow" size={14} />
                    </button>
                  )}
                </article>
              );
            })}
          </div>
          <p className="inventory-caption">
            내장 템플릿은 이미지 다이제스트를 고정합니다. 이미지가 없으면 배포
            시 레지스트리에 연결해야 합니다. 업데이트는 새 다이제스트와 변경
            내용을 검토한 후 적용하세요.
          </p>
        </>
      )}
      {details && (
        <TemplateDetails
          template={details}
          selected={
            templatePublishIP(details, engine) === selected
              ? selected
              : undefined
          }
          onClose={() => setDetails(undefined)}
        />
      )}
    </>
  );
}
