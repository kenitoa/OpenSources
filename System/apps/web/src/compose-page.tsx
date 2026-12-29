import { useEffect, useRef, useState } from "react";
import { ApiError, array, canManageUsers, formatDate, parseProject, record, request, string, validateResourceName } from "./api";
import type { Project, Session } from "./api";
import { Empty, ErrorNotice, Field, Icon, Loading, Modal } from "./components";
import { ComposeReview, composeError, composeFormat, maxComposeBytes, parsePreview, previewText, sequenceNumber } from "./compose-review";
import type { ComposeFormat, Preview } from "./compose-review";
import { useRemote } from "./hooks";
import { Header, Refresh, StateBadge } from "./view-components";
import "./compose.css";

export function parseComposeRevision(input: unknown) {
  const v = record(input);
  const sequence = sequenceNumber(v.sequence);
  const operation = string(v.operation);
  const state = string(v.state);
  if (!sequence || !["compose.apply", "compose.stop"].includes(operation) ||
    !["queued", "running", "cancelled", "succeeded", "failed", "needs_attention"].includes(state)) {
    throw new ApiError("INVALID_RESPONSE", "구성 이력을 확인할 수 없습니다.", 502);
  }
  return {
    id: string(v.id), projectId: string(v.projectId), sequence, jobId: string(v.jobId),
    definitionHash: string(v.definitionHash), operation, state,
    errorCode: v.errorCode === undefined ? undefined : string(v.errorCode), createdAt: string(v.createdAt),
  };
}
export type ComposeRevision = ReturnType<typeof parseComposeRevision>;

const template = JSON.stringify({
  services: {
    app: { image: "alpine:3.23", command: ["sleep", "3600"], "x-dotger-memory-mib": 64, cpus: 0.25, read_only: true },
  },
}, null, 2);
const yamlTemplate = `services:
  app:
    image: alpine:3.23
    command: ["sleep", "3600"]
    mem_limit: 64m
    cpus: 0.25
    read_only: true
`;
const pageSize = 20;
const encoder = new TextEncoder();

export function ComposePage({ session, initialDraft }: { session: Session; initialDraft?: string }) {
  if (initialDraft !== undefined) return <CatalogCompose session={session} initialDraft={initialDraft} />;
  return <ProjectSelector session={session} />;
}

type EditorState = { session: Session; busy: boolean; setBusy: (value: boolean) => void };
type RevisionHistory = { data?: ComposeRevision[]; error?: unknown; loading: boolean; refresh: () => void };
const emptyHistory: RevisionHistory = { data: [], loading: false, refresh() {} };

function CatalogCompose({ session, initialDraft }: { session: Session; initialDraft: string }) {
  const [locked, setLocked] = useState(false);
  const [created, setCreated] = useState<Project>();
  const props = { session, busy: locked, setBusy: setLocked };
  return <>
    <Header title="Compose 배포" english="APPLICATION DEPLOYMENTS"
      description={created ? `${created.name} 프로젝트의 첫 배포를 접수했습니다. 이력에서 결과를 확인하세요.` :
        "카탈로그 앱은 새 프로젝트에만 배포합니다. 구성을 검사한 뒤 새 이름을 입력하고 배포하세요."} />
    {created ? <ConnectedProject {...props} project={created} /> :
      <ProjectCompose {...props} initialDraft={initialDraft} onCreated={setCreated} history={emptyHistory} />}
  </>;
}

function ProjectSelector({ session }: { session: Session }) {
  const projects = useRemote("/projects?limit=500", array(parseProject));
  const [selected, setSelected] = useState("");
  const project = projects.data?.find((item) => item.id === selected);
  const [locked, setLocked] = useState(false);
  return <>
    <Header title="Compose 배포" english="APPLICATION DEPLOYMENTS" description="서비스 변경을 검토하고 배포 결과와 이전 구성을 확인하세요.">
      <Refresh busy={projects.loading || locked} onClick={projects.refresh} />
    </Header>
    {!!projects.error && <ErrorNotice error={projects.error} onRetry={projects.refresh} />}
    {projects.loading && !projects.data ? <Loading /> : projects.data?.length === 0 ?
      <Empty icon="folder" title="프로젝트가 없습니다" description="프로젝트 메뉴에서 먼저 프로젝트를 만들어 주세요."
        action={<a className="button button-secondary" href="#projects">프로젝트 열기</a>} /> :
      <div className="panel compose-selector">
        <Field label="배포할 프로젝트">
          <select disabled={locked} value={selected} onChange={(event) => setSelected(event.target.value)}>
            <option value="">프로젝트를 선택하세요</option>
            {projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </Field>
      </div>}
    {project && <ConnectedProject key={project.id} project={project} session={session} busy={locked} setBusy={setLocked} />}
  </>;
}

function projectPath(project: Project) {
  return `/projects/${encodeURIComponent(project.id)}/compose`;
}

function ConnectedProject(props: EditorState & { project: Project }) {
  const history = useRemote(`${projectPath(props.project)}/revisions?limit=${pageSize}`, array(parseComposeRevision));
  return <ProjectCompose {...props} history={history} />;
}

function ProjectCompose({ project, initialDraft, onCreated, session, busy, setBusy, history }: EditorState & {
  project?: Project; initialDraft?: string; onCreated?: (project: Project) => void; history: RevisionHistory;
}) {
  const base = project ? projectPath(project) : "/compose";
  const [name, setName] = useState("");
  const [reserved, setReserved] = useState<Project>();
  const needsName = !project && !validateResourceName(name.trim());
  const [definition, setDefinition] = useState(initialDraft ?? "");
  const [mode, setMode] = useState<ComposeFormat>("auto");
  const format = composeFormat(definition, mode);
  const [preview, setPreview] = useState<Preview>();
  const [reviewed, setReviewed] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [stopTarget, setStopTarget] = useState<ComposeRevision>();
  const pending = useRef<{ fingerprint: string; key: string } | undefined>(undefined);
  const controller = useRef<AbortController | undefined>(undefined);
  useEffect(() => () => controller.current?.abort(), []);

  const latest = history.data?.[0];
  const sequence = latest?.sequence ?? 0;
  const running = latest?.state === "queued" || latest?.state === "running";
  const blocked = running || latest?.state === "needs_attention" || !history.data || !!history.error;
  const permit = canManageUsers(session.user.role);
  const stale = preview && preview.expectedSequence !== sequence;
  const portConflict = !!preview?.portConflicts.length;
  const { refresh, loading } = history;
  useEffect(() => {
    if (loading || !project) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) refresh();
    }, running ? 4000 : 20000);
    return () => window.clearInterval(timer);
  }, [refresh, running, loading, project]);

  function edit(value: string, nextMode: ComposeFormat = mode) {
    setDefinition(value);
    setMode(nextMode);
    setPreview(undefined);
    setReviewed(false);
    setError("");
    setNotice("");
  }
  async function run(action: (signal: AbortSignal) => Promise<void>) {
    if (controller.current) return;
    const active = new AbortController();
    controller.current = active;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action(active.signal);
    } catch (reason) {
      if (!active.signal.aborted) {
        setError(composeError(reason));
        if (reason instanceof ApiError && reason.status === 409) {
          setPreview(undefined);
          setReviewed(false);
          refresh();
        }
      }
    } finally {
      controller.current = undefined;
      if (!active.signal.aborted) setBusy(false);
    }
  }
  function source(id: string, signal: AbortSignal) {
    return request(`${base}/revisions/${encodeURIComponent(id)}`, (input) => {
      const response = record(input);
      const revision = parseComposeRevision(response.revision);
      if (revision.projectId !== project?.id || (id === "last-applied"
        ? revision.operation !== "compose.apply" || revision.state !== "succeeded"
        : revision.id !== id)) {
        throw new ApiError("INVALID_RESPONSE", "선택한 프로젝트의 이력과 일치하지 않습니다.", 502);
      }
      return { revision, definition: record(response.definition) };
    }, { signal });
  }
  function load(id: string) {
    void run(async (signal) => {
      const loaded = await source(id, signal);
      const formatted = JSON.stringify(loaded.definition, null, 2);
      edit(encoder.encode(formatted).byteLength > maxComposeBytes ? JSON.stringify(loaded.definition) : formatted, "auto");
      setNotice(`#${loaded.revision.sequence} 구성을 불러왔습니다. 검토 후 다시 배포하면 새 이력이 생성됩니다.`);
    });
  }
  function importFile(file: File) {
    void run(async () => {
      setPreview(undefined);
      setReviewed(false);
      if (!/\.(json|ya?ml)$/i.test(file.name)) {
        setError("확장자가 .json, .yaml 또는 .yml인 파일을 선택하세요.");
        return;
      }
      if (file.size > maxComposeBytes) throw new ApiError("COMPOSE_SIZE", "", 400);
      const bytes = await file.arrayBuffer();
      try { edit(new TextDecoder("utf-8", { fatal: true }).decode(bytes), /\.json$/i.test(file.name) ? "json" : "yaml"); }
      catch { setError("UTF-8로 저장된 JSON 또는 YAML 파일을 선택하세요."); }
    });
  }
  function inspect() {
    void run(async (signal) => {
      setPreview(undefined);
      setReviewed(false);
      // Keep duplicate keys intact until the policy parser accepts the document.
      const result = await request(`${base}/preview`, parsePreview, {
        method: "POST", csrf: session.csrfToken, jsonText: previewText(definition, format), signal,
      });
      setPreview(result);
      if (result.expectedSequence !== sequence) refresh();
    });
  }
  function deploy(action: "apply" | "stop") {
    if (blocked || needsName || (action === "apply" && (!preview || !reviewed || stale || portConflict)) ||
        (action === "stop" && (!stopTarget || stopTarget.id !== latest?.id))) return;
    void run(async (signal) => {
      const target = action === "stop" ? stopTarget : undefined;
      const reviewedHash = target?.definitionHash ?? preview?.definitionHash;
      const expectedSequence = target?.sequence ?? preview?.expectedSequence;
      const parsed: unknown = target ? (await source(target.id, signal)).definition :
        format === "yaml" ? definition : JSON.parse(definition);
      // Only a freshly created ID is eligible for catalog submission. Never
      // resolve a name collision by looking up or taking over an existing ID.
      let destination = project ?? reserved;
      if (!destination) {
        try {
          destination = await request("/projects", parseProject, {
            method: "POST", csrf: session.csrfToken, signal, body: { name: name.trim() },
          });
        } catch (reason) {
          if (reason instanceof ApiError && reason.status === 409) {
            setReviewed(false);
            setError("이미 사용 중인 프로젝트 이름입니다. 기존 프로젝트는 변경되지 않았습니다. 다른 이름을 입력하세요.");
            return;
          }
          throw reason;
        }
        setReserved(destination);
      }
      const fingerprint = `${destination.id}/${action}/${expectedSequence}/${reviewedHash}`;
      if (pending.current?.fingerprint !== fingerprint) {
        pending.current = { fingerprint, key: crypto.randomUUID() };
      }
      setStopTarget(undefined);
      const accepted = await request(`${projectPath(destination)}/deployments`, (input) => parseComposeRevision(record(input).revision), {
        method: "POST", csrf: session.csrfToken, idempotencyKey: pending.current.key, signal,
        body: { definition: parsed, expectedSequence, reviewedHash, action },
      });
      pending.current = undefined;
      setPreview(undefined);
      setReviewed(false);
      setNotice(`구성 #${accepted.sequence} 작업을 접수했습니다. 아래 이력에서 결과를 확인하세요.`);
      onCreated?.(destination);
    }).finally(refresh);
  }

  return <>
    {latest && <div className="panel compose-latest">
      <div><strong>최근 작업 #{sequence}</strong> · {latest.operation === "compose.apply" ? "배포" : "중지"} <StateBadge state={latest.state} /></div>
      <small>{formatDate(latest.createdAt)} · <span className="mono">{latest.jobId.slice(0, 12)}</span></small>
      {latest.operation === "compose.apply" && latest.state === "succeeded" && <a className="button button-ghost button-small" href="#access">서비스 접속 확인</a>}
      {permit && <button type="button" className="button button-ghost button-small" disabled={busy || blocked}
        onClick={() => setStopTarget(latest)}><Icon name="stop" />서비스 중지 · 볼륨 유지</button>}
    </div>}
    {latest?.errorCode && <p className="notice notice-warning">{composeError(new ApiError(latest.errorCode, "", 400))}</p>}
    {(running || latest?.state === "needs_attention") && <div role="status" className="notice">
      {running ? "현재 작업이 끝나면 다음 구성을 배포할 수 있습니다." : "작업 결과를 확인할 수 없습니다. 호스트 상태와 원장을 조정하기 전에는 추가 배포가 차단됩니다."}
    </div>}
    {permit ? <section className="panel compose-editor-panel" aria-label="Compose 구성 편집">
      <div className="panel-header">
        <div><h2>서비스 구성</h2><p>구성은 암호화해 저장합니다. 과거 구성을 배포해도 볼륨이나 DB 데이터는 복원되지 않습니다.</p></div>
        <div className="compose-actions">
          {latest && <button className="button button-ghost button-small" disabled={busy} onClick={() => load("last-applied")}>마지막 성공 구성</button>}
          <button type="button" className="button button-ghost button-small" disabled={busy} onClick={() => edit(format === "yaml" ? yamlTemplate : template)}>예제 구성 넣기</button>
          <label className="button button-ghost button-small compose-import">파일 열기
            <input type="file" aria-label="Compose JSON 파일 열기 또는 YAML 파일 열기" accept=".json,.yaml,.yml,application/json,application/yaml,text/yaml" disabled={busy}
              onChange={(event) => {
                const file = event.currentTarget.files?.[0];
                event.currentTarget.value = "";
                if (file) importFile(file);
              }} />
          </label>
        </div>
      </div>
      <form className="compose-form" onSubmit={(event) => { event.preventDefault(); inspect(); }}>
        <div className="compose-format">
          <label>입력 형식
            <select disabled={busy} value={mode} onChange={(event) => edit(definition, event.target.value as ComposeFormat)}>
              <option value="auto">자동 감지</option><option value="yaml">YAML</option><option value="json">JSON</option>
            </select>
          </label>
          <small>UTF-8 · 48 KiB 이내 · 1~16개 서비스</small>
        </div>
        <Field label={format === "yaml" ? "Compose YAML" : "Compose JSON"}
          hint={format === "yaml" ? "서비스마다 image, mem_limit(예: 128m), cpus를 지정하세요. 검토한 구성은 표준화된 JSON으로 저장됩니다."
            : "서비스마다 image, x-dotger-memory-mib, cpus를 지정하세요. YAML 파일도 불러올 수 있습니다."}>
          <textarea required className="mono compose-editor" spellCheck={false} value={definition} disabled={busy}
            placeholder="예제를 불러오거나 서비스 구성을 붙여 넣으세요." onChange={(event) => edit(event.target.value)} rows={12} />
        </Field>
        <details className="compose-help">
          <summary>지원하는 Compose 설정</summary>
          <p>포트는 기본적으로 호스트의 127.0.0.1에 연결됩니다. 다른 장비에 공개하려면 별도로 등록한 사설 IPv4 주소를 host_ip에 지정하세요.</p>
          <p>YAML에서는 포트 "18080:8080", 볼륨 "data:/data:ro", 환경 변수 "MODE=local"을 배열 항목으로 사용할 수 있습니다. 사용한 볼륨은 최상위 volumes에 선언하세요.</p>
          <p>호스트 경로, Docker 소켓, privileged, build, 외부 파일, 환경 치환, 비밀 정보 주입, 여러 문서, 앵커와 별칭은 지원하지 않습니다.</p>
        </details>
        {notice && <div role="status" className="notice notice-success">{notice}</div>}
        {error && <div role="alert" className="notice notice-error">{error}</div>}
        {reserved && <div role="status" className="notice">{reserved.name} 프로젝트를 생성했습니다. 접수 결과가 불분명하면 구성 이력을 먼저 확인하세요. 재시도는 이 프로젝트의 첫 배포에만 적용됩니다.</div>}
        {stale && <p role="alert" className="notice notice-warning">검사 이후 새 작업이 접수되었습니다. 구성을 다시 검사하세요.</p>}
        {preview && !stale && <>
          <ComposeReview preview={preview} />
          {!project && <Field label="새 프로젝트 이름" hint="영문 또는 숫자로 시작하는 1~63자입니다. 마침표, 하이픈, 밑줄을 사용할 수 있습니다.">
            <input value={name} disabled={busy || !!reserved} maxLength={63} autoComplete="off"
              onChange={(event) => { setName(event.target.value); setReviewed(false); setError(""); }} />
          </Field>}
          <label className="checkbox-field"><input type="checkbox" checked={reviewed} disabled={busy || blocked || needsName || portConflict}
            onChange={(event) => setReviewed(event.target.checked)} />
            <span>이미지·포트·볼륨 변경을 검토했습니다. {preview.hasPorts && !preview.portsChecked && "호스트 포트 사용 여부를 별도로 확인했습니다. "}{preview.published && "사설 IP에 포트를 공개하는 데 동의합니다. "}{project && "기존 서비스가 재생성되거나 제거될 수 있습니다."}</span>
          </label>
        </>}
        <div className="compose-actions">
          <button className={preview && !stale ? "button button-ghost" : "button button-primary"} type="submit"
            disabled={busy || blocked || !definition.trim()}><Icon name="check" />구성 검사</button>
          <button className="button button-primary" type="button" disabled={busy || blocked || needsName || portConflict || !preview || stale || !reviewed}
            onClick={() => deploy("apply")}><Icon name="play" />검토한 구성 배포</button>
        </div>
      </form>
    </section> : <p className="notice">배포와 원문 열람에는 소유자 또는 관리자 권한이 필요합니다.</p>}
    {project && <section className="panel resource-panel">
      <div className="panel-header">
        <div><h2>구성 이력</h2><p>작업 결과는 접수한 구성 기준입니다. 현재 서비스 상태는 컨테이너 메뉴에서 확인하세요.</p></div>
        <Refresh busy={loading} onClick={refresh} />
      </div>
      {!!history.error && <ErrorNotice error={history.error} onRetry={refresh} />}
      {loading && !history.data ? <Loading /> : history.data?.length === 0 ?
        <Empty icon="layers" title="배포 이력이 없습니다" description="구성을 검토하고 첫 배포를 실행하세요." /> :
        history.data && <History key={sequence} base={base} items={history.data} load={permit ? load : undefined} busy={busy} />}
    </section>}
    {stopTarget && project && <Modal title={`${project.name} 서비스 중지`} busy={busy} onClose={() => setStopTarget(undefined)}
      description={`최근 접수한 구성 #${stopTarget.sequence}의 서비스를 중지합니다. 볼륨은 유지되며 서비스 연결이 끊깁니다.`}>
      <div className="modal-body">
        {stopTarget.id !== latest?.id ? <p role="alert">최신 구성이 변경되었습니다. 창을 닫고 다시 확인하세요.</p> :
          <p>편집기 내용은 적용되지 않습니다. 서비스 중지를 계속하시겠습니까?</p>}
        {stopTarget.state !== "succeeded" && <p className="notice notice-warning">마지막 작업이 성공하지 않아 실제 실행 중인 서비스와 다를 수 있습니다.</p>}
        {error && <p role="alert" className="notice notice-error">{error}</p>}
      </div>
      <div className="modal-footer">
        <button className="button button-ghost" disabled={busy} onClick={() => setStopTarget(undefined)}>취소</button>
        <button className="button button-danger" disabled={busy || blocked || stopTarget.id !== latest?.id}
          onClick={() => deploy("stop")}>서비스 중지 확인</button>
      </div>
    </Modal>}
  </>;
}

type HistoryProps = { base: string; items: ComposeRevision[]; busy: boolean; load?: (id: string) => void };

function History(props: HistoryProps) {
  const [offset, setOffset] = useState(0);
  const total = props.items[0]?.sequence ?? 0;
  return <>
    {offset === 0 ? <RevisionTable {...props} /> : <OlderRevisions key={offset} {...props} offset={offset} />}
    {total > pageSize && <div className="compose-pagination">
      <button className="button button-ghost" disabled={!offset} onClick={() => setOffset(offset - pageSize)}>이전</button>
      <span>{offset / pageSize + 1} / {Math.ceil(total / pageSize)}</span>
      <button className="button button-ghost" disabled={offset + pageSize >= total} onClick={() => setOffset(offset + pageSize)}>다음</button>
    </div>}
  </>;
}

function OlderRevisions({ base, offset, ...props }: HistoryProps & { offset: number }) {
  const page = useRemote(`${base}/revisions?limit=${pageSize}&offset=${offset}`, array(parseComposeRevision));
  if (page.error) return <ErrorNotice error={page.error} onRetry={page.refresh} />;
  return page.data ? <RevisionTable {...props} items={page.data} /> : <Loading />;
}

function RevisionTable({ items, busy, load }: Omit<HistoryProps, "base">) {
  return <div className="table-scroll"><table className="deployment-table">
    <thead><tr><th>구성</th><th>작업</th><th>결과</th><th>시각</th>{load && <th>구성 불러오기</th>}</tr></thead>
    <tbody>{items.map((v) => <tr key={v.id}>
      <td>#{v.sequence}<small className="mono">{v.definitionHash.slice(0, 12)}</small></td>
      <td>{v.operation}<small className="mono">{v.jobId.slice(0, 12)}</small></td>
      <td><StateBadge state={v.state} />{v.errorCode && <small className="text-danger">{v.errorCode}</small>}</td>
      <td>{formatDate(v.createdAt)}</td>
      {load && <td><button className="button button-ghost" disabled={busy} onClick={() => load(v.id)}>편집기에 불러오기</button></td>}
    </tr>)}</tbody>
  </table></div>;
}
