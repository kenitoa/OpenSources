import { makeWav } from './audio-wave.js';

const micErrors = {
  NotAllowedError: '마이크 권한을 허용한 뒤 다시 시도해 주세요.',
  NotFoundError: '마이크 연결을 확인하고 입력 장치를 선택해 주세요.',
  OverconstrainedError: '선택한 마이크를 찾지 못했어요. 다른 장치를 선택해 주세요.',
  NotReadableError: '마이크를 사용 중인 다른 앱을 확인해 주세요.',
};

function release(stream) {
  for (const track of stream?.getTracks() || []) track.stop();
}

export function createMicrophone({ onState, onSample, onRecording }) {
  let current;
  let recording;
  let raw;
  let processing;
  let threshold = .015;
  let stats = {};

  function setThreshold(value) {
    threshold = Number.isFinite(value) ? Math.max(.003, Math.min(.1, value)) : .015;
    current?.node?.port.postMessage({ type: 'threshold', value: threshold });
  }

  function clearRecording() {
    processing?.cancel();
    raw = null;
  }

  function startRecording() {
    if (!current?.live || recording) return false;
    clearRecording();
    stats = {
      sampleRate: current.context.sampleRate, frames: 0, expectedFrames: 0, duration: 0,
      queued: 0, dropped: 0, skipped: current.skipped, flushComplete: false,
    };
    let complete;
    const finished = new Promise(resolve => { complete = resolve; });
    recording = { session: current, parts: [], complete, finished, start: performance.now() };
    current.node.port.postMessage({ type: 'record' });
    // This is also a wall-clock bound for an interrupted device.
    recording.limit = setTimeout(stopRecording, 60000);
    return true;
  }

  function finalize(summary) {
    const take = recording;
    recording = null;
    clearTimeout(take.timeout);
    clearTimeout(take.limit);
    stats.expectedFrames = summary?.frames ?? stats.frames;
    stats.dropped = summary?.dropped ?? stats.dropped;
    stats.duration = stats.frames / stats.sampleRate;
    stats.queued = 0;
    stats.flushComplete = !!summary && !stats.dropped && stats.frames === stats.expectedFrames;
    raw = stats.frames ? makeWav(take.parts, stats.frames, stats.sampleRate) : null;
    take.complete();
    onRecording(raw, stats);
  }

  function stopRecording() {
    if (!recording) return Promise.resolve();
    if (!recording.timeout) {
      const { session } = recording;
      session.node.port.postMessage({ type: 'stop' });
      // Recover the blocks received so far if the processor stopped responding.
      recording.timeout = setTimeout(() => {
        finalize(null);
        if (current === session) stop('녹음이 중단됐어요. 마이크를 다시 켜 주세요.');
      }, 800);
    }
    return recording.finished;
  }

  function receive(session, data) {
    const { node, context } = session;
    if (data.type === 'meter') {
      node.port.postMessage({ type: 'read' });
      if (current !== session || !session.live) return;
      session.last = performance.now();
      session.skipped = data.skipped;
      // Convert the midpoint on the audio clock to the camera's time base.
      data.time = session.last - Math.max(0, context.currentTime - data.time) * 1000;
      if (recording?.session === session) {
        stats.duration = Math.min(60, (session.last - recording.start) / 1000);
        stats.queued = data.queued;
        stats.dropped = data.dropped;
        stats.skipped = data.skipped;
      }
      onSample(data);
    } else if (recording?.session === session) {
      if (data.type === 'pcm') {
        recording.parts.push(new Blob([data.pcm]));
        stats.frames += data.pcm.length;
        node.port.postMessage({ type: 'written' });
      } else if (data.type === 'done') finalize(data);
    }
  }

  async function stop(error) {
    const session = current;
    current = null;
    if (session) {
      clearInterval(session.timer);
      if (session.track) {
        session.track.onended = null;
        session.track.onmute = null;
        session.track.onunmute = null;
      }
      const draining = recording?.session === session ? stopRecording() : null;
      release(session.stream);
      onState(typeof error === 'string' ? 'error' : 'off', typeof error === 'string' ? error : '');
      if (draining) await draining;
      session.source?.disconnect();
      session.node?.port.close();
      session.node?.disconnect();
      await session.context?.close().catch(() => {});
    }
  }

  async function start(deviceId = '', { rmsThreshold = threshold } = {}) {
    if (current) stop();
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
      onState('error', '이 환경에서 마이크를 사용할 수 없어요. 최신 Edge 또는 Chrome에서 열어 주세요.');
      return false;
    }
    const session = { skipped: 0 };
    current = session;
    onState('pending', '');
    const fail = message => {
      if (current === session) stop(message);
    };
    try {
      const context = new AudioContext({ sampleRate: 16000 });
      session.context = context;
      const setup = Promise.all([
        context.resume(), context.audioWorklet.addModule('./audio-worklet.js'),
      ]);
      const capture = navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1, sampleRate: { ideal: context.sampleRate },
          echoCancellation: false, autoGainControl: false, noiseSuppression: false,
          ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
        },
        video: false,
      }).then(stream => {
        if (current === session) session.stream = stream;
        else release(stream);
      });
      await Promise.all([setup, capture]);
      if (current !== session) return false;
      const track = session.stream.getAudioTracks()[0];
      session.track = track;
      if (!track || track.readyState === 'ended') {
        fail(micErrors.NotFoundError);
        return false;
      }
      const node = new AudioWorkletNode(context, 'microphone-meter', {
        numberOfOutputs: 0, channelCount: 1, channelCountMode: 'explicit',
      });
      session.node = node;
      node.port.onmessage = ({ data }) => receive(session, data);
      node.onprocessorerror = () => fail('마이크 분석이 중단됐어요. 마이크를 다시 켜 주세요.');
      setThreshold(rmsThreshold);
      session.source = context.createMediaStreamSource(session.stream);
      session.source.connect(node);
      track.onended = () => fail(micErrors.NotFoundError);
      function updateInput() {
        session.live = !track.muted;
        session.last = performance.now();
        onState(session.live ? 'live' : 'muted', track.label);
      }
      track.onmute = track.onunmute = updateInput;
      session.timer = setInterval(() => {
        if (session.live && performance.now() - session.last > 3000) {
          fail('마이크 입력이 중단됐어요. 연결을 확인하고 다시 켜 주세요.');
        }
      }, 1000);
      updateInput();
      return true;
    } catch (error) {
      fail(micErrors[error.name] || '마이크를 시작하지 못했어요. 장치 또는 브라우저를 확인해 주세요.');
      return false;
    }
  }

  function filter(preset = 'normal') {
    processing?.cancel();
    return new Promise((resolve, reject) => {
      if (!raw) throw new Error('먼저 녹음해 주세요.');
      const worker = new Worker('./audio-filter.js', { type: 'module' });
      function close() {
        worker.terminate();
        processing = null;
      }
      processing = {
        cancel() {
          close();
          reject(new DOMException('보정이 취소됐어요.', 'AbortError'));
        },
      };
      worker.onerror = () => {
        close();
        reject(new Error('녹음 보정에 실패했어요.'));
      };
      worker.onmessage = ({ data }) => {
        if (data.error) return worker.onerror();
        close();
        stats.suggestedPreset = data.suggestedPreset;
        resolve(data.blob);
      };
      worker.postMessage({ wav: raw, rate: stats.sampleRate, preset });
    });
  }

  return {
    start, stop, startRecording, stopRecording, clearRecording, filter, setThreshold,
    get recording() { return !!recording; },
    get elapsed() { return recording ? stats.duration : 0; },
    get deviceId() { return current?.track?.getSettings().deviceId || ''; },
    get stats() { return stats; },
  };
}
