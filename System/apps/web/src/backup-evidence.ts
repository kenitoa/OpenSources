import { array, boolean, number, record, string } from "./api";

export type BackupRepository = {
  id: string;
  name: string;
  scope: string;
  remoteEnabled: boolean;
};
export type BackupPolicy = {
  repositoryId: string;
  enabled: boolean;
  intervalSeconds: number;
  keep: number;
  version: number;
  nextDue: string;
};
export type BackupArchive = { name: string; bytes: number; modifiedAt: string };
export type BackupRun = {
  jobId: string;
  repositoryId: string;
  action: string;
  archive?: string;
  state: string;
  errorCode?: string;
  createdAt: string;
  result?: {
    archive?: string;
    snapshotTime?: string;
    state: string;
    restoreId?: string;
    completedAt: string;
    removed: number;
    quarantinedJobs: number;
  };
};

const optional = (value: unknown) => (value === undefined ? undefined : string(value));

export function parseBackupRepository(input: unknown): BackupRepository {
  const v = record(input);
  return {
    id: string(v.id),
    name: string(v.name),
    scope: string(v.scope),
    remoteEnabled: boolean(v.remoteEnabled),
  };
}

export function parseBackupPolicy(input: unknown): BackupPolicy {
  const v = record(input);
  return {
    repositoryId: string(v.repositoryId),
    enabled: boolean(v.enabled),
    intervalSeconds: number(v.intervalSeconds),
    keep: number(v.keep),
    version: number(v.version),
    nextDue: string(v.nextDue),
  };
}

export function parseBackupArchive(input: unknown): BackupArchive {
  const v = record(input);
  const bytes = number(v.bytes);
  const modifiedAt = string(v.modifiedAt);
  if (!Number.isSafeInteger(bytes) || bytes < 0 || !Number.isFinite(Date.parse(modifiedAt))) {
    throw new Error("사본의 크기 또는 수정 시각을 확인할 수 없습니다.");
  }
  return { name: string(v.name), bytes, modifiedAt };
}

export function parseBackupRun(input: unknown): BackupRun {
  const v = record(input);
  const result = v.result === undefined ? undefined : record(v.result);
  return {
    jobId: string(v.jobId),
    repositoryId: string(v.repositoryId),
    action: string(v.action),
    state: string(v.state),
    archive: optional(v.archive),
    errorCode: optional(v.errorCode),
    createdAt: string(v.createdAt),
    result: result && {
      archive: optional(result.archive),
      state: string(result.state),
      snapshotTime: result.manifest === undefined ? undefined : string(record(result.manifest).createdAt),
      completedAt: string(result.completedAt),
      restoreId: optional(result.restoreId),
      removed: result.removed === undefined ? 0 : array(string)(result.removed).length,
      quarantinedJobs: result.quarantinedJobs === undefined ? 0 : number(result.quarantinedJobs),
    },
  };
}

const remoteSuccess = new Set([
  "local_and_remote_readback_verified",
  "remote_readback_verified",
  "remote_readback_reconciled",
]);
const localSuccess = new Set(["verified", "local_verified", "local_verified_reconciled", ...remoteSuccess]);

// Archive mtime is not the database snapshot time. Return historical evidence
// separately from the current inventory, and never infer a successful restore.
export function backupSummary(archives: BackupArchive[], runs: BackupRun[]) {
  const listed = new Set<string>();
  let bytes = 0;
  for (const file of archives) {
    listed.add(file.name);
    bytes += file.bytes;
  }
  let snapshot: string | undefined;
  let remote: string | undefined;
  let detached: string | undefined;
  const newer = (value: string, previous?: string) =>
    Date.parse(value) > (previous ? Date.parse(previous) : -Infinity);
  for (const { state, result } of runs) {
    if (state !== "succeeded" || !result) continue;
    if (
      result.archive &&
      listed.has(result.archive) &&
      localSuccess.has(result.state) &&
      result.snapshotTime &&
      newer(result.snapshotTime, snapshot)
    )
      snapshot = result.snapshotTime;
    if (remoteSuccess.has(result.state) && newer(result.completedAt, remote)) remote = result.completedAt;
    if (result.state === "detached_review_required" && result.restoreId && newer(result.completedAt, detached)) {
      detached = result.completedAt;
    }
  }
  return { snapshot, remote, detached, bytes };
}
