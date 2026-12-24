export { createMicProfile } from './rehearsal-profile.js';

const sessionLimit = 30000;
const tick = 100;
const maxOffset = 80;
const faceLifetime = 250;
const signalLifetime = 60;
// Compare in the same precision as the stored normalized coordinates.
const leftEdge = Math.fround(.22);
const rightEdge = Math.fround(.78);

// A live preview overwrites its oldest entries. During a timed run keep every
// observation up to a hard limit, including the first miss after a good face.
function stream(capacity, fields, overwrite) {
  const times = new Float64Array(capacity);
  const data = {};
  for (const name of fields) data[name] = new Float32Array(capacity);
  let first = 0;
  let count = 0;
  let dropped = 0;

  function append(time) {
    if (count && time <= times[(first + count - 1) % capacity]) return -1;
    const index = (first + count) % capacity;
    if (count < capacity) count++;
    else if (overwrite) first = (first + 1) % capacity;
    else {
      dropped++;
      return -1;
    }
    times[index] = time;
    return index;
  }

  function visit(start, end, visitSample) {
    for (let i = 0; i < count; i++) {
      const index = (first + i) % capacity;
      const time = times[index];
      if (time < start) continue;
      if (time >= end) break;
      const next = i + 1 < count ? times[(index + 1) % capacity] : end;
      visitSample(index, time, Math.min(next, end));
    }
  }

  return { ...data, times, append, visit, get count() { return count; }, get dropped() { return dropped; } };
}

function capture(live) {
  return {
    faces: stream(live ? 320 : 2048, ['jaw', 'yaw', 'center'], live),
    signals: stream(live ? 160 : 1024, ['db', 'peak', 'clipping', 'speech', 'zcr'], live),
  };
}

function timeline({ faces, signals, motion }, start, end, samples = []) {
  const count = Math.ceil((end - start) / tick);
  for (let i = 0; i < count; i++) {
    const point = samples[i] ??= {};
    point.time = Math.min(end, start + (i + 1) * tick);
    point.jaw = point.yaw = point.center = null;
    point.db = point.peak = point.clipping = point.speech = null;
    point.movement = null;
  }
  samples.length = count;
  // Hold a valid pose only up to the next inference or explicit loss.
  faces.visit(start - faceLifetime, end, (i, time, next) => {
    if (!Number.isFinite(faces.jaw[i])) return;
    const until = Math.min(next, time + faceLifetime);
    for (let j = Math.max(0, Math.floor((time - start) / tick)); j < count; j++) {
      const point = samples[j];
      if (point.time > until) break;
      point.jaw = faces.jaw[i];
      point.yaw = Number.isFinite(faces.yaw[i]) ? faces.yaw[i] : null;
      point.center = Number.isFinite(faces.center[i]) ? faces.center[i] : null;
    }
  });
  signals.visit(start, end, (i, time) => {
    const point = samples[Math.floor((time - start) / tick)];
    point.db = Math.max(point.db ?? -120, signals.db[i]);
    point.peak = Math.max(point.peak, signals.peak[i]);
    point.clipping = Math.max(point.clipping, signals.clipping[i]);
    point.speech = Boolean(point.speech || signals.speech[i]);
  });
  motion?.visit(start, end, (i, time) => {
    const point = samples[Math.floor((time - start) / tick)];
    point.movement = Math.max(point.movement ?? 0, motion.ratio[i]);
  });
  return samples;
}

function advice(summary, duration) {
  if (summary.clips) return '소리가 잘린 구간이 있어요. 마이크에서 조금 멀어져 보세요.';
  if (summary.audioMs && summary.quietMs > summary.audioMs * .85) return '조용한 구간이 길어요. 마이크 입력 레벨을 확인해 보세요.';
  if (summary.trackedMs < duration * .65) return '얼굴이 잘 보이도록 정면 조명과 카메라 위치를 확인해 보세요.';
  if (summary.offCenterMs > duration * .2) return '얼굴이 화면 가장자리로 자주 벗어났어요. 카메라를 정면으로 옮겨 보세요.';
  if (summary.turnedMs > duration * .2) return '옆을 오래 바라봤어요. 메모를 카메라 가까이에 두고 다시 연습해 보세요.';
  if (!summary.audioMs) return '마이크를 켜면 입 움직임과 음량을 함께 비교할 수 있어요.';
  return '그래프에서 입 움직임과 소리가 함께 변한 구간을 확인해 보세요.';
}

function summarize({ faces, signals, motion }, start, end) {
  const summary = {
    trackedMs: 0, turnedMs: 0, offCenterMs: 0, audioMs: 0, quietMs: 0, speechMs: 0,
    clips: 0, peakDb: null, audioSamples: 0, speechCandidates: 0, paired: 0,
    unpaired: 0, reused: 0, meanOffsetMs: null, dropped: faces.dropped + signals.dropped + (motion?.dropped || 0),
    peakMotion: null, peakMotionMs: null, recoveries: 0, longestReacquisitionMs: 0,
  };
  let turn = 0;
  let nearest = 0;
  let previous = -1;
  let offsets = 0;
  let lastSeenUntil;
  function endTurn() {
    if (turn >= 700) summary.turnedMs += turn;
    turn = 0;
  }
  // Timed captures start with empty, non-wrapping streams. Both sources
  // advance monotonically; a single cursor finds all nearest neighbours.
  let audioCount = signals.count;
  while (audioCount && signals.times[audioCount - 1] >= end) audioCount--;
  faces.visit(start, end, (i, time, next) => {
    if (!Number.isFinite(faces.jaw[i])) return endTurn();
    if (lastSeenUntil != null && time > lastSeenUntil) {
      summary.recoveries++;
      summary.longestReacquisitionMs = Math.max(summary.longestReacquisitionMs, time - lastSeenUntil);
    }
    lastSeenUntil = Math.min(next, time + faceLifetime);
    const elapsed = Math.min(faceLifetime, next - time);
    summary.trackedMs += elapsed;
    if (faces.center[i] < leftEdge || faces.center[i] > rightEdge) summary.offCenterMs += elapsed;
    if (Math.abs(faces.yaw[i]) > 25) turn += elapsed;
    else endTurn();
    if (next - time > faceLifetime) endTurn();
    while (nearest + 1 < audioCount &&
      Math.abs(signals.times[nearest + 1] - time) < Math.abs(signals.times[nearest] - time)) nearest++;
    const offset = Math.abs(signals.times[nearest] - time);
    if (!audioCount || offset > maxOffset) {
      summary.unpaired++;
      return;
    }
    if (previous === nearest) summary.reused++;
    previous = nearest;
    summary.paired++;
    offsets += offset;
  });
  endTurn();
  motion?.visit(start, end, (i, time) => {
    if (summary.peakMotion == null || motion.ratio[i] > summary.peakMotion) {
      summary.peakMotion = motion.ratio[i];
      summary.peakMotionMs = time - start;
    }
  });
  if (summary.paired) summary.meanOffsetMs = offsets / summary.paired;
  let clipped = false;
  signals.visit(start, end, (i, time, next) => {
    const elapsed = Math.min(signalLifetime, next - time);
    summary.audioMs += elapsed;
    summary.audioSamples++;
    if (signals.db[i] < -45) summary.quietMs += elapsed;
    if (signals.speech[i]) {
      summary.speechMs += elapsed;
      summary.speechCandidates++;
    }
    if (signals.clipping[i] && !clipped) summary.clips++;
    clipped = signals.clipping[i] > 0 && next - time <= signalLifetime;
    const db = 20 * Math.log10(Math.max(1e-6, signals.peak[i]));
    summary.peakDb = Math.max(summary.peakDb ?? -120, db);
  });
  summary.advice = advice(summary, end - start);
  return summary;
}

export function createRehearsal() {
  const preview = [];
  let current = capture(true);
  let start = 0;
  let id = null;

  function reset() {
    current = capture(true);
    start = 0;
    id = null;
  }

  function begin(time) {
    if (!Number.isFinite(time) || time < 0) throw new RangeError('시작 시각을 확인해 주세요.');
    current = capture(false);
    start = time;
    id = crypto.randomUUID();
    return id;
  }

  function accepts(time, sessionId) {
    return Number.isFinite(time) && time >= start && (!id || time < start + sessionLimit) &&
      (sessionId == null || id === sessionId);
  }

  function face({ time, jaw, yaw, center, sessionId }) {
    if (!accepts(time, sessionId)) return;
    const { faces } = current;
    const i = faces.append(time);
    if (i < 0) return;
    faces.jaw[i] = Number.isFinite(jaw) ? Math.min(1, Math.max(0, jaw)) : NaN;
    faces.yaw[i] = Number.isFinite(yaw) ? yaw : NaN;
    faces.center[i] = Number.isFinite(center) ? Math.min(1, Math.max(0, center)) : NaN;
  }

  function audio({ time, db, peak, clipping, speech, zcr, sessionId }) {
    if (!accepts(time, sessionId) || !Number.isFinite(db) || !Number.isFinite(peak)) return;
    const { signals } = current;
    const i = signals.append(time);
    if (i < 0) return;
    signals.db[i] = Math.min(0, Math.max(-120, db));
    signals.peak[i] = peak;
    signals.clipping[i] = clipping || 0;
    signals.speech[i] = Number(Boolean(speech));
    signals.zcr[i] = zcr || 0;
  }

  function movement({ time, ratio, sessionId }) {
    if (!id || !accepts(time, sessionId) || !between(ratio, 0, 1)) return;
    const motion = current.motion ??= stream(360, ['ratio'], false);
    const index = motion.append(time);
    if (index >= 0) motion.ratio[index] = ratio;
  }

  function finish(time) {
    if (!id || !Number.isFinite(time) || time <= start) return null;
    const end = Math.min(time, start + sessionLimit);
    const result = {
      id, start, duration: end - start,
      samples: timeline(current, start, end),
      summary: summarize(current, start, end),
    };
    // Keep raw scalar observations available for explicit JSONL export only.
    Object.defineProperty(result, 'events', { value: current });
    reset();
    return result;
  }

  return {
    begin, face, audio, movement, finish, reset,
    missing: (time) => face({ time }),
    timeline: (now) => timeline(current, now - 5000, now, preview),
  };
}

const schema = 'motion-camera-rehearsal-v1';
const invalid = '리허설 기록의 형식이나 버전을 확인해 주세요.';

export function exportSession({ id, start, duration, events, summary, legacy = false }) {
  const { faces, signals, motion } = events;
  const parts = [JSON.stringify({ schema, id, duration, legacy, dropped: summary.dropped }) + '\n'];
  faces.visit(start, start + duration, (i, time) => {
    parts.push(JSON.stringify({
      id, type: 'face', time: time - start,
      jaw: faces.jaw[i], yaw: faces.yaw[i], center: faces.center[i],
    }) + '\n');
  });
  signals.visit(start, start + duration, (i, time) => {
    parts.push(JSON.stringify({
      id, type: 'audio', time: time - start, db: signals.db[i], peak: signals.peak[i],
      clipping: signals.clipping[i], speech: Boolean(signals.speech[i]), zcr: signals.zcr[i],
    }) + '\n');
  });
  motion?.visit(start, start + duration, (i, time) => {
    parts.push(JSON.stringify({ id, type: 'motion', time: time - start, ratio: motion.ratio[i] }) + '\n');
  });
  return new Blob(parts, { type: 'application/x-ndjson' });
}

async function* records(file, signal) {
  if (file.size > 16 * 1024 * 1024) throw new Error('16MB 이하의 기록 파일을 선택해 주세요.');
  const decoder = new TextDecoder('utf-8', { fatal: true });
  const chunk = 65536;
  let pending = '';
  for (let i = 0; i < file.size; i += chunk) {
    signal?.throwIfAborted();
    const bytes = await file.slice(i, i + chunk).arrayBuffer();
    signal?.throwIfAborted();
    const lines = (pending + decoder.decode(bytes, { stream: i + chunk < file.size })).split('\n');
    pending = i + chunk < file.size ? lines.pop() : '';
    if (pending.length > 131072) throw new Error(invalid);
    for (const line of lines) {
      if (!line.trim()) continue;
      if (line.length > 131072) throw new Error(invalid);
      const entry = JSON.parse(line);
      if (!entry || typeof entry !== 'object') throw new Error(invalid);
      yield entry;
    }
  }
}

function between(value, low, high) {
  return Number.isFinite(value) && value >= low && value <= high;
}

function validAudio(row) {
  return between(row.peak, 0, 1) && between(row.db, -120, 0) && between(row.clipping, 0, 1) &&
    between(row.zcr, 0, 1) && typeof row.speech === 'boolean';
}

function validFace(row) {
  return (row.jaw === null || between(row.jaw, 0, 1)) &&
    (row.center === null || between(row.center, 0, 1)) && (row.yaw === null || between(row.yaw, -180, 180));
}

export async function importSession(file, signal) {
  const reader = createRehearsal();
  reader.begin(0);
  let header;
  let audioTime = -1;
  let faceTime = -1;
  let motionTime = -1;
  let legacyId;
  let origin;
  let legacy = false;
  try {
    for await (const row of records(file, signal)) {
      if (!header && !legacy && row.schema === schema) {
        if (typeof row.id !== 'string' || !/^[\w-]{1,80}$/.test(row.id) ||
          !between(row.duration, .001, sessionLimit) || !Number.isSafeInteger(row.dropped) || row.dropped < 0 ||
          typeof row.legacy !== 'boolean') throw new Error(invalid);
        header = row;
        continue;
      }
      if (header) {
        if (row.id !== header.id || row.sessionId != null || !between(row.time, 0, header.duration) ||
          row.time === header.duration) throw new Error(invalid);
        if (row.type === 'face' && !header.legacy && validFace(row) && row.time > faceTime) {
          faceTime = row.time;
          reader.face(row);
        } else if (row.type === 'audio' && validAudio(row) && row.time > audioTime) {
          audioTime = row.time;
          reader.audio(row);
        } else if (row.type === 'motion' && !header.legacy && between(row.ratio, 0, 1) && row.time > motionTime) {
          motionTime = row.time;
          reader.movement(row);
        } else throw new Error(invalid);
        continue;
      }
      // Legacy movement boxes cannot supply jaw/yaw measurements. Import
      // the first microphone session in isolation and discard duplicate pairs.
      legacy = true;
      if (row.type === 'session_start' && row.schema === 'camera_audio_pair_lines_v1') continue;
      if (row.type !== 'camera_audio_pair_line' || row.schema !== 'camera_audio_pair_line_v1') throw new Error(invalid);
      if (row.role === 'track data') continue;
      const record = row.record;
      if (row.role !== 'audio data' || record?.schema !== 'audio_vector_v1' ||
        typeof record.session_id !== 'string' || !record.session_id || !Number.isFinite(record.timestamp_monotonic_ns) ||
        record.timestamp_monotonic_ns <= 0) throw new Error(invalid);
      legacyId ??= record.session_id;
      if (record.session_id !== legacyId) continue;
      origin ??= record.timestamp_monotonic_ns;
      const time = (record.timestamp_monotonic_ns - origin) / 1e6;
      if (time >= sessionLimit) break;
      if (time <= audioTime) continue;
      const sample = {
        time, db: record.dbfs, peak: record.peak, clipping: record.clipping_ratio,
        zcr: record.zero_crossing_rate, speech: record.confirmed === true && record.speech_detected === true,
      };
      if (!validAudio(sample)) throw new Error(invalid);
      reader.audio(sample);
      audioTime = time;
    }
  } catch (error) {
    if (error instanceof SyntaxError || error instanceof TypeError) throw new Error(invalid);
    throw error;
  }
  if (!header && audioTime < 0) throw new Error('지원하는 리허설 또는 이전 버전의 마이크 기록을 찾을 수 없어요.');
  const result = reader.finish(header?.duration ?? audioTime + 40);
  if (result.summary.dropped) throw new Error('한 번에 읽을 수 있는 표본 수를 초과했어요.');
  if (header) {
    result.id = header.id;
    result.summary.dropped = header.dropped;
  }
  result.legacy = legacy || header.legacy;
  if (result.legacy) result.summary.advice = '이전 버전의 첫 마이크 세션에서 최대 30초의 음량만 불러왔어요.';
  return result;
}
