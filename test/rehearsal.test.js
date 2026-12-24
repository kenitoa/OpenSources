import assert from 'node:assert/strict';
import test from 'node:test';
import { createRehearsal, createMicProfile, exportSession, importSession } from '../web/rehearsal.js';

function level(time, db = -20) {
  return { time, db, peak: 10 ** (db / 20), speech: db >= -30, zcr: .1, clipping: 0 };
}

function face(time) {
  return { time, jaw: .5, yaw: 32, center: .5 };
}

test('preview wraps and expires observations, recording only pairs samples from this session', () => {
  const r = createRehearsal();
  for (let i = 0; i < 9000; i += 20) r.face(face(i));
  for (let i = 0; i < 9000; i += 40) r.audio(level(i));
  const preview = r.timeline(9000);
  assert.equal(preview.length, 50);
  assert.equal(preview[0].time, 4100);
  assert.equal(preview[0].db, -20);
  assert.equal(preview[49].jaw, .5);
  r.missing(9005);
  assert.equal(r.timeline(9100)[49].jaw, null);
  assert.equal(r.timeline(9100)[49].db, null);
  const id = r.begin(10000);
  r.face(face(9999));
  r.face({ ...face(10020), sessionId: id });
  r.audio({ ...level(10020), sessionId: 'stale' });
  r.face(face(10060));
  r.face(face(10040));
  r.audio(level(10040));
  r.face(face(10121));
  r.audio(level(10210));
  const { summary } = r.finish(10200);
  assert.equal(summary.paired, 2);
  assert.equal(summary.unpaired, 1);
  assert.equal(summary.reused, 1);
  assert.equal(summary.meanOffsetMs, 20);
  assert.equal(summary.audioSamples, 1);
  assert.equal(r.finish(10300), null);
});

test('time measurements preserve gaps, split clipping runs and ignore brief turns', () => {
  const r = createRehearsal();
  r.begin(0);
  for (let time = 0; time < 900; time += 100) r.face(face(time));
  r.missing(900);
  r.face({ ...face(1200), center: .17 });
  r.face({ ...face(1800), center: .22 });
  r.audio(level(0, -62));
  for (const time of [40, 80, 300]) r.audio({ ...level(time, 0), clipping: .5 });
  const { summary, samples } = r.finish(2000);
  assert.equal(summary.turnedMs, 900);
  assert.equal(summary.offCenterMs, 250);
  assert.equal(summary.trackedMs, 1350);
  assert.equal(summary.recoveries, 2);
  assert.equal(summary.longestReacquisitionMs, 350);
  assert.equal(summary.audioMs, 200);
  assert.equal(summary.quietMs, 40);
  assert.equal(summary.speechMs, 160);
  assert.equal(summary.clips, 2);
  assert.equal(summary.peakDb, 0);
  assert.equal(samples[9].jaw, null);
  assert.equal(samples[2].db, null);
});

test('JSONL roundtrip is bounded, session-safe and stores no raw waveforms or coordinates', async () => {
  const r = createRehearsal();
  r.begin(800);
  r.movement({ time: 880, ratio: .125 });
  r.movement({ time: 900, ratio: .25 });
  r.movement({ time: 1230, ratio: 1.1 });
  for (let time = 800; time < 35000; time += 40) {
    r.audio({ ...level(time), wave: [5, 6] });
    if (time === 2000) r.missing(time);
    else r.face({ ...face(time), landmarks: [3, 4] });
  }
  const result = r.finish(90000);
  assert.equal(result.duration, 30000);
  assert.equal(result.samples.length, 300);
  assert.equal(result.summary.peakMotion, .25);
  assert.equal(result.summary.peakMotionMs, 100);
  assert.equal(result.samples[0].movement, .125);
  assert.equal(result.samples[1].movement, .25);
  assert.equal(result.samples[2].movement, null);
  assert.equal(result.summary.audioSamples, 750);
  const file = exportSession(result);
  const text = await file.text();
  assert.doesNotMatch(text, /wave|landmarks/);
  const restored = await importSession(file);
  assert.equal(restored.id, result.id);
  assert.deepEqual(restored.summary, result.summary);
  assert.deepEqual(restored.samples.map(p => p.jaw), result.samples.map(p => p.jaw));
  await assert.rejects(importSession(new Blob([text.replace(result.id, 'other')])));
  await assert.rejects(importSession(new Blob([text.replace('rehearsal-v1', 'rehearsal-v4')])));
  await assert.rejects(importSession({ size: 17 * 1024 * 1024 }));
  await assert.rejects(importSession(file, AbortSignal.abort()), { name: 'AbortError' });
});

test('legacy input reads one microphone session, counts reused rows once and skips body boxes', async () => {
  function row(time, session, role = 'audio data') {
    return JSON.stringify({
      type: 'camera_audio_pair_line', schema: 'camera_audio_pair_line_v1', role,
      record: {
        schema: 'audio_vector_v1', session_id: session, timestamp_monotonic_ns: time * 1e6,
        dbfs: -20, peak: .25, clipping_ratio: 0, zero_crossing_rate: .1,
        confirmed: false, speech_detected: true,
      },
    });
  }
  const lines = [row(10, 'camera', 'track data'), row(20, 'mic'), row(20, 'mic'), row(60, 'other'), row(100, 'mic')];
  const result = await importSession(new Blob([lines.join('\n')]));
  assert.equal(result.legacy, true);
  assert.equal(result.summary.audioSamples, 2);
  assert.equal(result.summary.speechCandidates, 0);
  assert.equal(result.summary.trackedMs, 0);
  assert.equal(result.summary.paired, 0);
});

test('only validated sensitivity changes apply, with opt-in per-device persistence', (t) => {
  const storage = new Map();
  const old = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', {
    value: { getItem: key => storage.get(key), setItem: (key, v) => storage.set(key, v), removeItem: key => storage.delete(key) },
    configurable: true,
  });
  t.after(() => {
    if (old) Object.defineProperty(globalThis, 'localStorage', old);
    else delete globalThis.localStorage;
  });
  const profile = createMicProfile();
  profile.select('usb');
  let clock = 0;
  function collect(name, db) {
    assert.equal(profile.begin(name, clock), true);
    for (let i = 0; i <= 3000; i += 40) profile.observe(level(clock + i, db));
    clock += 3040;
  }
  collect('quiet', -49);
  collect('voice', -21);
  assert.equal(profile.state.thresholdDb, null);
  collect('voice', -24);
  collect('quiet', -25);
  assert.equal(profile.state.thresholdDb, null);
  collect('quiet', -49);
  collect('voice', -21);
  collect('quiet', -47);
  collect('voice', -23);
  assert.equal(profile.state.thresholdDb, -35);
  assert.equal(storage.size, 0);
  profile.save(true);
  profile.select('another');
  assert.equal(profile.state.thresholdDb, null);
  profile.select('usb');
  assert.equal(profile.state.thresholdDb, -35);
  profile.clear();
  assert.equal(storage.size, 0);
});
