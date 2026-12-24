import { byId, text } from './ui.js';
import { createMicProfile } from './rehearsal.js';

const cameraList = byId('camera-device');
const micList = byId('mic-device');
const quality = byId('quality');

function fillList(element, inputs, name) {
  const selected = element.value;
  element.options.length = 1;
  let index = 1;
  for (const { label, deviceId } of inputs) {
    if (!deviceId || deviceId === 'default' || deviceId === 'communications') continue;
    element.add(new Option(label || name + ' ' + index++, deviceId));
  }
  if (Array.from(element.options).some(option => option.value === selected)) element.value = selected;
}

const stateNames = {
  pending: '사용 권한 확인 중', live: '입력 확인 중', off: '마이크 꺼짐',
  muted: '입력 일시 중단', error: '마이크 연결 실패',
};
const level = db => Math.max(0, Math.min(1, (db + 60) / 60));

export function createDevices(mic, hooks) {
  const dialog = byId('devices');
  const profile = createMicProfile();
  const wave = byId('wave').getContext('2d');
  const micLabels = document.querySelectorAll('[data-mic-status]');
  const controls = document.querySelectorAll('[data-mic]');
  const meters = document.querySelectorAll('.level-track');
  const smallMeter = byId('live-mic').querySelector('meter');
  const color = getComputedStyle(dialog).getPropertyValue('--mint').trim();
  let status = 'off';
  let lastRender = -Infinity;
  let loadId = 0;
  let searching = false;
  let probeTimer;
  let probeId = 0;
  let signal = 0;
  let pendingProbe;
  let cameraOptions = { deviceId: '', economy: false };
  let activeCamera = false;
  let cameraLabel = '';
  let micLabel = '';

  function selectProfile() {
    const id = mic.deviceId;
    profile.select(id === 'default' ? 'default:' + micLabel : id);
    applyThreshold();
  }

  async function refreshList() {
    if (!dialog.open) return;
    const id = ++loadId;
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      if (loadId !== id) return;
      fillList(cameraList, devices.filter(d => d.kind === 'videoinput'), '카메라');
      fillList(micList, devices.filter(d => d.kind === 'audioinput' &&
        !/stereo mix|loopback|스테레오 믹스|what u hear/i.test(d.label)), '마이크');
      text('devices-error', '');
    } catch {
      text('devices-error', '장치 목록을 불러올 수 없어요. 권한과 연결을 확인하세요.');
    }
  }

  function showProfile() {
    const { collecting, message, saved, progress } = profile.state;
    text('mic-profile', message);
    byId('mic-progress').value = progress;
    byId('mic-save').checked = saved;
    byId('mic-save').disabled = !mic.deviceId || searching;
    byId('quiet').disabled = byId('voice').disabled = status !== 'live' || !!collecting || searching || hooks.locked();
  }

  function applyThreshold() {
    const db = profile.state.thresholdDb;
    mic.setThreshold(db == null ? .015 : 10 ** (db / 20));
    showProfile();
  }

  function refresh() {
    const locked = searching || hooks.locked();
    micList.disabled = locked || mic.recording || status === 'pending';
    cameraList.disabled = quality.disabled = byId('apply-camera').disabled = locked || mic.recording;
    byId('probe').disabled = hooks.locked() || mic.recording;
    text('probe', searching ? '탐색 취소' : '활성 마이크 찾기');
    text('apply-camera', activeCamera ? '카메라 적용' : '카메라 켜기');
    text('camera-note', cameraLabel || '장치를 켜면 선택 가능한 목록이 표시돼요.');
    showProfile();
    for (const button of controls) {
      const off = status === 'off' || status === 'error';
      button.disabled = searching;
      const caption = off ? (dialog.contains(button) ? '마이크 테스트' : '마이크 켜기')
        : status === 'pending' ? '요청 취소' : '마이크 끄기';
      if (button.textContent !== caption) button.textContent = caption;
    }
  }

  function onState(state, detail) {
    status = state;
    signal = 0;
    lastRender = -Infinity;
    if (state === 'live') {
      micLabel = detail;
      if (!searching) {
        selectProfile();
        refreshList();
      }
    } else {
      profile.cancel();
      wave.clearRect(0, 0, wave.canvas.width, wave.canvas.height);
      setMeter(-60, 0);
    }
    for (const node of micLabels) node.textContent = stateNames[state];
    byId('live-mic').hidden = state === 'off' || state === 'error';
    text('mic-values', detail || (state === 'off' ? '마이크 테스트를 켜고 평소 목소리로 말해 보세요.' : stateNames[state]));
    refresh();
    hooks.state(state, detail || stateNames[state]);
  }

  function setMeter(db, peak) {
    smallMeter.value = Math.max(-60, db);
    for (const bar of meters) {
      bar.firstElementChild.style.transform = 'scaleX(' + level(db) + ')';
      bar.lastElementChild.style.left = (100 * level(20 * Math.log10(peak || 1e-6))) + '%';
    }
  }

  function onSample(sample) {
    if (searching) {
      if (sample.rms > .003 && ++signal >= 3) pendingProbe?.(true);
    } else {
      const measuring = !!profile.state.collecting;
      profile.observe(sample);
      if (measuring && !profile.state.collecting) applyThreshold();
    }
    if (sample.time - lastRender < 85) return;
    lastRender = sample.time;
    const { db, peak, wave: values } = sample;
    const message = sample.clipping ? '소리 잘림' : db < -65 ? '입력 없음' : sample.speech ? '말소리 후보' : '마이크 입력';
    for (const node of micLabels) node.textContent = message + ' · ' + db.toFixed(0) + ' dBFS';
    setMeter(db, peak);
    if (!dialog.open) return;
    if (profile.state.collecting) byId('mic-progress').value = profile.state.progress;
    const peakDb = Math.max(-120, 20 * Math.log10(peak || 1e-6));
    text('mic-values', '피크 ' + peakDb.toFixed(1) + ' dBFS · 부호 전환율 ' + (100 * sample.zcr).toFixed(1) +
      '% · 클리핑 ' + (100 * sample.clipping).toFixed(1) + '%');
    const { width, height } = wave.canvas;
    wave.clearRect(0, 0, width, height);
    wave.strokeStyle = color;
    wave.lineWidth = 2;
    wave.beginPath();
    for (let i = 0; i < values.length; i++) {
      wave.lineTo(i * width / (values.length - 1), height * (.5 - values[i] * .48));
    }
    wave.stroke();
  }

  function cancelSearch() {
    if (!searching) return;
    probeId++;
    searching = false;
    clearTimeout(probeTimer);
    pendingProbe?.(false);
    pendingProbe = null;
    mic.stop();
    text('probe-result', '탐색을 취소했어요.');
    refresh();
    hooks.refresh();
  }

  async function probe() {
    if (searching) return cancelSearch();
    const id = ++probeId;
    const previous = micList.value;
    const wasActive = status === 'live';
    searching = true;
    refresh();
    hooks.refresh();
    profile.cancel();
    text('probe-result', '소리를 내 주세요. 장치별로 약 1초씩 입력을 확인해요.');
    // Probe one stream at a time. After permission the device list may expand.
    const candidates = new Set([previous]);
    for (const candidate of candidates) {
      const opened = await mic.start(candidate);
      if (probeId !== id) return;
      if (!opened && candidate === previous && !micList.options[1]) break;
      if (candidate === previous) {
        await refreshList();
        if (probeId !== id) return;
        for (const option of micList.options) {
          if (option.value && option.value !== mic.deviceId) candidates.add(option.value);
        }
      }
      if (!opened) continue;
      const found = await new Promise(resolve => {
        pendingProbe = resolve;
        probeTimer = setTimeout(() => resolve(false), 1200);
      });
      clearTimeout(probeTimer);
      pendingProbe = null;
      if (id !== probeId) return;
      if (found && status === 'live') {
        searching = false;
        micList.value = mic.deviceId === 'default' ? '' : mic.deviceId || candidate;
        if (micList.selectedIndex < 0) micList.value = '';
        selectProfile();
        text('probe-result', '입력을 확인했어요. ' + (micList.selectedOptions[0]?.text || '기본 마이크'));
        refresh();
        hooks.refresh();
        return;
      }
    }
    searching = false;
    if (wasActive) mic.start(previous);
    else mic.stop();
    text('probe-result', '활성 입력을 찾지 못했어요. 연결과 음소거를 확인해 주세요.');
    refresh();
    hooks.refresh();
  }

  byId('settings').addEventListener('click', () => {
    dialog.showModal();
    navigator.mediaDevices?.addEventListener('devicechange', refreshList);
    cameraList.value = cameraOptions.deviceId;
    quality.value = cameraOptions.economy ? 'eco' : 'normal';
    refreshList();
    refresh();
  });
  dialog.addEventListener('close', () => {
    navigator.mediaDevices?.removeEventListener('devicechange', refreshList);
    loadId++;
    cancelSearch();
    profile.cancel();
  });
  byId('apply-camera').addEventListener('click', () => {
    cameraOptions = { deviceId: cameraList.value, economy: quality.value === 'eco' };
    dialog.close();
    hooks.switchCamera();
  });
  for (const button of controls) button.addEventListener('click', () => {
    if (status === 'off' || status === 'error') mic.start(micList.value);
    else mic.stop();
  });
  micList.addEventListener('change', () => {
    text('probe-result', '');
    if (status === 'live' || status === 'muted') mic.start(micList.value);
  });
  byId('probe').addEventListener('click', probe);
  for (const label of ['quiet', 'voice']) byId(label).addEventListener('click', () => {
    profile.begin(label, performance.now());
    showProfile();
  });
  byId('mic-save').addEventListener('change', event => {
    profile.save(event.target.checked);
    showProfile();
  });
  byId('mic-reset').addEventListener('click', () => {
    profile.clear();
    applyThreshold();
  });

  return {
    onState, onSample, refresh, cancelSearch,
    get options() { return cameraOptions; },
    get live() { return status === 'live'; },
    get searching() { return searching; },
    setCamera(active, description = '') {
      activeCamera = active;
      cameraLabel = description;
      if (active) refreshList();
      refresh();
    },
  };
}
