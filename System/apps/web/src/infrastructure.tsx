import { useState } from "react";
import { canOperate, formatBytes, formatDate, type Session } from "./api";
import { Badge, Empty, ErrorNotice, Icon, Loading } from "./components";
import { useRemote } from "./hooks";
import { describeAddress, parsePublications, parseStorage } from "./inventory";
import { Header, Refresh, StateBadge } from "./view-components";
import "./infrastructure.css";

const pageSize = 25;
function useInventorySearch() {
  const [term, setTerm] = useState("");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  return {
    params:
      "?limit=" +
      pageSize +
      "&offset=" +
      offset +
      "&q=" +
      encodeURIComponent(query),
    query,
    search: (label: string, refresh: () => void) => (
      <form
        className="inventory-filter"
        onSubmit={(e) => {
          e.preventDefault();
          if (term.trim() === query && !offset) refresh();
          setQuery(term.trim());
          setOffset(0);
        }}
      >
        <label className="search-field">
          <Icon name="search" size={16} />
          <input
            type="search"
            aria-label={label}
            placeholder={label}
            value={term}
            maxLength={64}
            onChange={(e) => setTerm(e.target.value)}
          />
        </label>
        <button className="button button-small">검색</button>
        {query && (
          <button
            className="button button-small button-ghost"
            type="button"
            onClick={() => {
              setTerm("");
              setQuery("");
              setOffset(0);
            }}
          >
            초기화
          </button>
        )}
      </form>
    ),
    paging: (total: number) => (
      <div className="inventory-pagination">
        <span aria-live="polite">
          {query && "‘" + query + "’ · "}총 {total}개
          {total > offset &&
            " · " + (offset + 1) + "–" + Math.min(offset + pageSize, total)}
        </span>
        {(offset > 0 || total > pageSize) && (
          <div>
            <button
              className="button button-small"
              disabled={!offset}
              onClick={() => setOffset(Math.max(offset - pageSize, 0))}
            >
              이전
            </button>
            <button
              className="button button-small"
              disabled={offset + pageSize >= total}
              onClick={() => setOffset(offset + pageSize)}
            >
              다음
            </button>
          </div>
        )}
      </div>
    ),
  };
}

const byteLabel = (size: number | null) =>
  size === null ? "측정 불가" : formatBytes(size);
export function StoragePage() {
  const page = useInventorySearch();
  const { data, error, refresh, loading } = useRemote(
    "/storage" + page.params,
    parseStorage,
  );
  return (
    <>
      <Header
        title="저장소 분석"
        english="STORAGE"
        description="Docker가 사용하는 공간을 확인합니다. 분석은 화면을 열거나 조회할 때만 실행됩니다."
      >
        <Refresh busy={loading} onClick={refresh} />
      </Header>
      {!!error && <ErrorNotice error={error} onRetry={refresh} />}
      {loading && !data && (
        <Loading label="이미지, 컨테이너, 캐시와 볼륨을 분석하고 있습니다" />
      )}
      {data && (
        <>
          <dl className="inventory-metrics panel">
            <div>
              <dt>이미지 레이어</dt>
              <dd>{byteLabel(data.layers)}</dd>
            </div>
            <div>
              <dt>컨테이너 쓰기 공간</dt>
              <dd>{byteLabel(data.writable)}</dd>
            </div>
            <div>
              <dt>빌드 캐시</dt>
              <dd>{byteLabel(data.cache)}</dd>
            </div>
            <div>
              <dt>미사용 비공유 캐시</dt>
              <dd>{byteLabel(data.unusedCache)}</dd>
            </div>
          </dl>
          <p className="inventory-caption">
            {formatDate(data.observedAt)} 기준 · 미사용 캐시는 전체 캐시에
            포함된 추정치입니다. 실제로 확보할 수 있는 공간은 다를 수 있습니다.
          </p>
        </>
      )}
      <section className="panel inventory-panel">
        <div className="inventory-head">
          <h2>
            <Icon name="drive" />
            볼륨별 사용량
          </h2>
          {page.search("볼륨 이름", refresh)}
        </div>
        {data &&
          (data.volumes === null ? (
            <Empty
              title="볼륨 측정값 없음"
              description="엔진에서 볼륨 정보를 보내지 않았습니다."
              icon="drive"
            />
          ) : (
            <>
              <p className="inventory-caption">
                전체 볼륨 중 참조 없음 {data.unreferenced}개 · 참조 수 미확인{" "}
                {data.unknownReferences}개. 참조가 없어도 보관 중인 데이터가
                있을 수 있습니다. 자동으로 삭제하지 않습니다.
              </p>
              {data.volumes.length ? (
                <ul className="inventory-list">
                  {data.volumes.map((v) => (
                    <li key={v.name}>
                      <strong>{v.name}</strong>
                      <span>{byteLabel(v.size)}</span>
                      <Badge tone={v.references === 0 ? "warn" : "neutral"}>
                        {v.references === null
                          ? "참조 수 미확인"
                          : v.references === 0
                            ? "참조 없음"
                            : "참조 " + v.references + "개"}
                      </Badge>
                    </li>
                  ))}
                </ul>
              ) : (
                <Empty
                  title={page.query ? "검색 결과 없음" : "표시할 볼륨 없음"}
                  description="다른 이름으로 검색하거나 볼륨을 만든 뒤 다시 조회하세요."
                  icon="drive"
                />
              )}
              {page.paging(data.matched)}
            </>
          ))}
      </section>
    </>
  );
}

function AddressCopy({ endpoint }: { endpoint: string }) {
  const [result, setResult] = useState("주소 복사");
  return (
    <button
      className="button button-small button-ghost"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(endpoint);
          setResult("복사됨");
        } catch {
          setResult("주소를 직접 선택해 주세요");
        }
      }}
    >
      {result}
    </button>
  );
}

export function AccessPage({ session }: { session: Session }) {
  const page = useInventorySearch();
  const { data, error, refresh, loading } = useRemote(
    "/publications" + page.params,
    parsePublications,
  );
  return (
    <>
      <Header
        title="서비스 접속"
        english="SERVICE ACCESS"
        description="컨테이너별 호스트 주소와 포트 연결을 확인합니다. 앱의 응답과 네트워크 연결 여부는 별도로 확인하세요."
      >
        <Refresh busy={loading} onClick={refresh} />
      </Header>
      {!!error && <ErrorNotice error={error} onRetry={refresh} />}
      <section className="panel inventory-panel">
        <div className="inventory-head">
          <h2>
            <Icon name="network" />
            게시된 포트
          </h2>
          {page.search("이름, 주소 또는 포트", refresh)}
        </div>
        <p className="inventory-caption">
          호스트 내부 주소는 서버에서만 사용할 수 있습니다. 사설 주소에 게시한
          앱은 방화벽과 앱 인증을 확인하세요. 관리 콘솔과 앱에는 서로 다른
          호스트 이름을 권장합니다.
        </p>
        {loading && !data && <Loading />}
        {data && (
          <>
            {data.items.length ? (
              <ul className="inventory-list inventory-ports">
                {data.items.map((p, index) => {
                  const address = describeAddress(p.ip, p.hostPort);
                  return (
                    <li
                      key={[
                        p.id,
                        p.ip,
                        p.hostPort,
                        p.target,
                        p.protocol,
                        index,
                      ].join("/")}
                    >
                      <div>
                        <strong>{p.name}</strong>
                        <StateBadge state={p.state} />
                      </div>
                      <div>
                        <code>
                          {p.ip.includes(":")
                            ? "[" + p.ip + "]"
                            : p.ip || "미확인"}
                          :{p.hostPort}
                        </code>
                        <small>
                          → {p.target} / {p.protocol.toUpperCase()}
                        </small>
                      </div>
                      <Badge tone={address.warn ? "warn" : "neutral"}>
                        {address.scope}
                      </Badge>
                      {address.endpoint && p.state === "running" && (
                        <AddressCopy endpoint={address.endpoint} />
                      )}
                    </li>
                  );
                })}
              </ul>
            ) : (
              <Empty
                title={page.query ? "검색 결과 없음" : "게시된 포트 없음"}
                description={
                  page.query
                    ? "포트나 컨테이너 이름을 확인하세요."
                    : "앱을 만들 때 포트를 지정하면 여기에 표시됩니다."
                }
                icon="network"
                action={
                  canOperate(session.user.role) &&
                  !page.query && (
                    <a className="button button-primary" href="#catalog">
                      앱 카탈로그
                    </a>
                  )
                }
              />
            )}
            {page.paging(data.matched)}
          </>
        )}
      </section>
    </>
  );
}
