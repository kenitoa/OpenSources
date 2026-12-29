import { useRef, useState } from "react";
import { array, boolean, canManageUsers, errorMessage, formatDate, number, parseUser, record, request, string } from "./api";
import type { Session } from "./api";
import { Empty, ErrorNotice, Field, Loading } from "./components";
import { useRemote } from "./hooks";
import { Header, Refresh, StateBadge } from "./view-components";
import { FleetRollouts } from "./fleet-rollouts";

type FleetContainer = { id: string; name: string; image: string; state: string; managed: boolean };
export type Device = { id: string; name: string; generation: number; status: string; online: boolean; lastSeenAt: string | null; agentVersion: string; inventory: { engineConnected: boolean; engineVersion: string; containers: FleetContainer[] } };
type Command = { id: string; operation: string; targetId?: string; state: string; createdAt: string; errorCode?: string };
export function parseDevice(input: unknown): Device {
  const v = record(input), inv = record(v.inventory);
  return { id: string(v.id), name: string(v.name), generation: number(v.generation), status: string(v.status), online: boolean(v.online), lastSeenAt: v.lastSeenAt === null ? null : string(v.lastSeenAt), agentVersion: string(v.agentVersion), inventory: { engineConnected: boolean(inv.engineConnected), engineVersion: string(inv.engineVersion), containers: array((row) => { const c = record(row); return { id: string(c.id), name: string(c.name), image: string(c.image), state: string(c.state), managed: boolean(c.managed) }; })(inv.containers) } };
}
export function parseFleetCommand(input: unknown): Command { const v = record(input); return { id: string(v.id), operation: string(v.operation), targetId: typeof v.targetId === "string" ? v.targetId : undefined, state: string(v.state), createdAt: string(v.createdAt), errorCode: typeof v.errorCode === "string" ? v.errorCode : undefined }; }

export function FleetPage({ session }: { session: Session }) {
  const [cursor, setCursor] = useState("");
  const devices = useRemote(`/fleet/device-pages?limit=50${cursor ? `&cursor=${cursor}` : ""}`, (input) => { const v = record(input); return { items: array(parseDevice)(v.items), nextCursor: string(v.nextCursor) }; }, 10000);
  const [selected, setSelected] = useState("");
  const admin = canManageUsers(session.user.role);
  const device = devices.data?.items.find((v) => v.id === selected);
  return <>
    <Header title="다중 장비" english="DEVICE MANAGEMENT" description="등록한 장비의 연결 상태와 워크로드를 확인하고, 장비별 권한으로 작업을 실행하세요."><Refresh busy={devices.loading} onClick={devices.refresh} /></Header>
    {!!devices.error && <ErrorNotice error={devices.error} onRetry={devices.refresh} />}
    <div className="notice">장비는 관리 서버로 나가는 mTLS 연결을 사용합니다. 마지막 수신 시각과 온라인 표시는 원격 증명이 아닙니다. 인증서 키와 등록 토큰은 장비 소유자가 별도로 확인해야 합니다.</div>
    {admin && <PairingPanel session={session} refresh={devices.refresh} />}
    {devices.loading && !devices.data ? <Loading /> : devices.data?.items.length === 0 ? <Empty icon="server" title="등록한 장비가 없습니다" description="장비에서 생성한 공개키 지문으로 일회용 등록 코드를 발급하세요." /> : <div className="panel resource-panel"><div className="table-scroll"><table className="deployment-table"><thead><tr><th>장비</th><th>연결</th><th>마지막 수신</th><th>Docker Engine</th><th>상세</th></tr></thead><tbody>{devices.data?.items.map((v) => <tr key={v.id}><td><strong>{v.name}</strong><small className="mono">{v.id} · 세대 {v.generation}</small></td><td><StateBadge state={v.status === "active" ? v.online ? "running" : "offline" : v.status} /></td><td>{v.lastSeenAt ? formatDate(v.lastSeenAt) : "수신 전"}</td><td>{v.inventory.engineConnected ? v.inventory.engineVersion : "연결 안 됨"}</td><td><button className="button button-ghost" onClick={() => setSelected(v.id)}>장비 선택</button></td></tr>)}</tbody></table></div></div>}
    <div className="compose-actions"><button className="button button-ghost" disabled={!cursor} onClick={() => setCursor("")}>처음 목록</button><button className="button button-ghost" disabled={!devices.data?.nextCursor} onClick={() => setCursor(devices.data?.nextCursor ?? "")}>다음 장비</button></div>
    {admin && <FleetRollouts key={cursor} unavailable={!!devices.error} session={session} devices={devices.data?.items ?? []} />}
    {device && !devices.error && <DevicePanel key={device.id+"-"+device.generation} session={session} device={device} refresh={devices.refresh} />}
  </>;
}

function PairingPanel({ session, refresh }: { session: Session; refresh: () => void }) {
  const [name, setName] = useState("");
  const [fingerprint, setFingerprint] = useState("");
  const [deviceId, setDeviceId] = useState("");
  const [pairing, setPairing] = useState<{ deviceId: string; token: string; expiresAt: string }>();
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  async function issue() {
    setBusy(true); setError(undefined); setPairing(undefined);
    try {
      const result = await request("/fleet/pairings", (input) => { const v = record(input); return { deviceId: string(v.deviceId), token: string(v.token), expiresAt: string(v.expiresAt) }; }, { method: "POST", csrf: session.csrfToken, body: { name, publicKeySha256: fingerprint, ...(deviceId ? { deviceId } : {}) } });
      setPairing(result); refresh();
    } catch (reason) { setError(reason); }
    finally { setBusy(false); }
  }
  return <section className="panel compose-editor-panel"><div className="panel-header"><div><h2>장비 등록 코드 발급</h2><p>장비에서 준비한 공개키 SPKI SHA-256 지문을 확인하세요. 코드는 한 번만 표시되며 10분 후 만료됩니다.</p></div></div><form className="compose-form" onSubmit={(e) => { e.preventDefault(); void issue(); }}>
    <div className="three-columns"><Field label="장비 이름"><input required value={name} onChange={(e) => setName(e.target.value)} maxLength={80} /></Field><Field label="공개키 SHA-256 지문"><input required className="mono" pattern="[a-f0-9]{64}" value={fingerprint} onChange={(e) => setFingerprint(e.target.value.trim())} /></Field><Field label="기존 장비 ID · 재등록 시" hint="새 장비는 비워 두세요. 폐기된 기존 장비만 다음 세대로 재등록할 수 있습니다."><input className="mono" pattern="[a-f0-9]{32}" value={deviceId} onChange={(e) => setDeviceId(e.target.value.trim())} /></Field></div>
    {!!error && <div role="alert" className="notice notice-error">{errorMessage(error)}</div>}
    <div><button className="button button-primary" disabled={busy} type="submit">{busy ? "발급 중" : "일회용 등록 코드 발급"}</button></div>
    {pairing && <div role="status" className="notice"><p>장비 ID: <code>{pairing.deviceId}</code> · 만료: {formatDate(pairing.expiresAt)}</p><Field label="일회용 등록 코드 · 안전한 장비 콘솔에만 전달"><input className="mono" readOnly autoComplete="off" value={pairing.token} /></Field><button className="button button-ghost" type="button" onClick={() => setPairing(undefined)}>화면에서 코드 지우기</button></div>}
  </form></section>;
}

function DevicePanel({ session, device, refresh }: { session: Session; device: Device; refresh: () => void }) {
  const [commandCursor, setCommandCursor] = useState("");
  const commandPage = useRemote(`/fleet/command-pages?deviceId=${encodeURIComponent(device.id)}&limit=50${commandCursor ? `&cursor=${commandCursor}` : ""}`, (input) => { const v = record(input); return { items: array(parseFleetCommand)(v.items), nextCursor: string(v.nextCursor) }; }, 5000);
  const commands = { ...commandPage, data: commandPage.data?.items };
  const [error, setError] = useState<unknown>();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [revokeReviewed, setRevokeReviewed] = useState(false);
  const pendingCommand = useRef<{ intent: string; key: string } | undefined>(undefined);
  const admin = canManageUsers(session.user.role);
  const operate = session.user.role !== "viewer";
  const quarantined = commands.data?.some((v) => v.state === "needs_attention");
  async function command(operation: string, targetId = "") {
    setBusy(true); setError(undefined); setNotice("");
    try {
      const intent = `${device.id}:${operation}:${targetId}`;
      if (!pendingCommand.current || pendingCommand.current.intent !== intent) pendingCommand.current = { intent, key: crypto.randomUUID() };
      const c = await request(`/fleet/devices/${device.id}/commands`, parseFleetCommand, { method: "POST", csrf: session.csrfToken, body: { operation, ...(targetId ? { targetId } : {}), idempotencyKey: pendingCommand.current.key } });
      pendingCommand.current = undefined;
      setNotice(`장비 작업이 접수되었습니다: ${c.id}`); commands.refresh();
    } catch (reason) { setError(reason); commands.refresh(); }
    finally { setBusy(false); }
  }
  async function revoke() {
    setBusy(true); setError(undefined); setNotice("");
    try { await request(`/fleet/devices/${device.id}/revoke`, () => null, { method: "POST", csrf: session.csrfToken, body: {} }); setNotice("장비 인증서와 대기 명령을 폐기했습니다. 이미 실행된 로컬 작업 결과는 별도로 확인하세요."); refresh(); commands.refresh(); }
    catch (reason) { setError(reason); }
    finally { setBusy(false); }
  }
  return <>
    <section className="panel compose-editor-panel"><div className="panel-header"><div><h2>{device.name} · 워크로드</h2><p>{device.agentVersion || "에이전트 등록 전"} · Compose 서비스는 개별 컨테이너 변경에서 제외됩니다.</p></div>{operate && <button className="button button-ghost" disabled={busy || !device.online || quarantined} onClick={() => void command("inventory.refresh")}>장비 목록 갱신 요청</button>}</div>
      {!!error && <div role="alert" className="notice notice-error">{errorMessage(error)}</div>}{notice && <div role="status" className="notice">{notice}</div>}
      {quarantined && <div className="notice">결과가 확인되지 않은 장비 작업이 있어 새 명령이 차단됩니다. 증거 확인 후 관리자가 조정해야 합니다.</div>}
      <div className="table-scroll"><table className="deployment-table"><thead><tr><th>컨테이너</th><th>이미지</th><th>상태</th><th>작업</th></tr></thead><tbody>{device.inventory.containers.map((c) => <tr key={c.id}><td>{c.name}<small className="mono">{c.id.slice(0, 12)}</small></td><td>{c.image}</td><td><StateBadge state={c.state} /></td><td>{operate && c.managed ? <div className="compose-actions">{["start", "stop", "restart"].map((action) => <button key={action} className="button button-ghost" disabled={busy || !device.online || quarantined} onClick={() => void command(`container.${action}`, c.id)}>{({ start: "시작", stop: "중지", restart: "재시작" })[action]}</button>)}</div> : "읽기 전용"}</td></tr>)}</tbody></table></div>
      {admin && device.status !== "revoked" && <div className="compose-form"><label className="checkbox-field"><input type="checkbox" checked={revokeReviewed} onChange={(e) => setRevokeReviewed(e.target.checked)} /><span>이 장비의 원격 인증과 대기 명령을 폐기합니다. 재등록에는 장비 소유자의 새 공개키 확인이 필요합니다.</span></label><div><button className="button button-secondary" disabled={busy || !revokeReviewed} onClick={() => void revoke()}>장비 등록 폐기</button></div></div>}
    </section>
    {admin && <GrantPanel session={session} deviceId={device.id} />}
    <section className="panel resource-panel"><div className="panel-header"><div><h2>장비 명령 이력</h2><p>네트워크가 끊긴 명령을 자동으로 다시 실행하지 않습니다.</p></div><Refresh busy={commands.loading} onClick={commands.refresh} /></div>{!!commands.error && <ErrorNotice error={commands.error} onRetry={commands.refresh} />}
      {commands.loading && !commands.data ? <Loading /> : <div className="table-scroll"><table className="deployment-table"><thead><tr><th>명령</th><th>상태</th><th>접수 시각</th><th>작업 ID</th></tr></thead><tbody>{commands.data?.map((c) => <tr key={c.id}><td>{c.operation}<small className="mono">{c.targetId?.slice(0, 12)}</small></td><td><StateBadge state={c.state} />{c.errorCode && <small>{c.errorCode}</small>}{admin && c.state === "needs_attention" && <Resolution session={session} id={c.id} refresh={commands.refresh} />}</td><td>{formatDate(c.createdAt)}</td><td className="mono">{c.id.slice(0, 12)}</td></tr>)}</tbody></table></div>}
    </section>
    <div className="compose-actions"><button className="button button-ghost" disabled={!commandCursor} onClick={() => setCommandCursor("")}>최근 명령</button><button className="button button-ghost" disabled={!commandPage.data?.nextCursor} onClick={() => setCommandCursor(commandPage.data?.nextCursor ?? "")}>이전 명령</button></div>
  </>;
}

function GrantPanel({ session, deviceId }: { session: Session; deviceId: string }) {
  const users = useRemote("/users", array(parseUser));
  const grants = useRemote("/fleet/grants", array((input) => { const v = record(input); return { deviceId: string(v.deviceId), userId: string(v.userId), role: string(v.role) }; }));
  const [userId, setUserId] = useState(""); const [role, setRole] = useState("viewer"); const [busy, setBusy] = useState(false); const [error, setError] = useState<unknown>();
  async function save() { setBusy(true); setError(undefined); try { await request("/fleet/grants", () => null, { method: "POST", csrf: session.csrfToken, body: { deviceId, userId, role } }); grants.refresh(); } catch (reason) { setError(reason); } finally { setBusy(false); } }
  return <section className="panel compose-editor-panel"><div className="panel-header"><div><h2>장비 접근 권한</h2><p>일반 사용자는 명시적으로 등록된 장비만 볼 수 있습니다. 전역 소유자와 관리자는 모든 장비를 관리합니다.</p></div></div><form className="compose-form" onSubmit={(e) => { e.preventDefault(); void save(); }}><div className="three-columns"><Field label="사용자"><select required value={userId} onChange={(e) => setUserId(e.target.value)}><option value="">사용자 선택</option>{users.data?.map((u) => <option key={u.id} value={u.id}>{u.username} · {u.role}</option>)}</select></Field><Field label="장비 역할"><select value={role} onChange={(e) => setRole(e.target.value)}><option value="viewer">조회</option><option value="operator">운영 · 전역 운영자 이상</option><option value="none">접근 폐기</option></select></Field></div>{!!(error || users.error || grants.error) && <ErrorNotice error={error || users.error || grants.error} />}<div><button className="button button-primary" disabled={busy || !users.data} type="submit">장비 권한 저장</button></div><p>{grants.data?.filter((g) => g.deviceId === deviceId).map((g) => `${users.data?.find((u) => u.id === g.userId)?.username ?? g.userId}: ${g.role}`).join(" · ") || "개별 권한 없음"}</p></form></section>;
}

function Resolution({ session, id, refresh }: { session: Session; id: string; refresh: () => void }) {
  const [evidence, setEvidence] = useState(""); const [state, setState] = useState("failed"); const [error, setError] = useState<unknown>(); const [busy, setBusy] = useState(false);
  async function reconcile() { setBusy(true); setError(undefined); try { await request(`/fleet/commands/${id}/resolution`, () => null, { method: "POST", csrf: session.csrfToken, body: { state, evidence } }); refresh(); } catch (reason) { setError(reason); } finally { setBusy(false); } }
  return <form className="compose-form" onSubmit={(e) => { e.preventDefault(); void reconcile(); }}><Field label="확인한 결과"><select value={state} onChange={(e) => setState(e.target.value)}><option value="failed">실패 확인</option><option value="succeeded">성공 확인</option></select></Field><Field label="장비에서 확인한 증거 · 비밀값 제외"><input required minLength={16} maxLength={512} value={evidence} onChange={(e) => setEvidence(e.target.value)} /></Field>{!!error && <small role="alert">{errorMessage(error)}</small>}<button className="button button-secondary" disabled={busy} type="submit">확인한 결과로 원장 조정</button></form>;
}
