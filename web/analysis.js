import { createCalibration } from './calibration.js';
import { createExpressions } from './expressions.js';
import { createPatterns, labels } from './patterns.js';
import { createPoseTracker } from './pose.js';

const byId = id => document.getElementById(id);

function text(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

// Same-page skin adapters can read these borrowed buffers until the next camera sample.
// xyz/local are indexed by MediaPipe vertex, scores by the Face Landmarker blendshape enum.
let currentFrame = null;
export function getAvatarFrame() {
  return currentFrame;
}

export function createAnalysis(contour) {
  const calibration = createCalibration();
  const reference = calibration.state;
  const patterns = createPatterns();
  const observations = patterns.state;
  const expressions = createExpressions(byId('analysis'));
  const tracker = createPoseTracker();
  const tools = byId('tools');
  const dialog = byId('mood');
  const label = byId('label');
  const point = byId('vertex');
  const space = byId('space');
  const skin = byId('skin');
  let openedAvatar = false;
  const coordinates = byId('coordinates').querySelectorAll('strong');
  const angles = byId('angles').querySelectorAll('strong');
  let tracking = false;
  let rehearsing = false;
  let canRecord = false;
  let lastRender = -Infinity;

  function showCalibration() {
    const { capturing, automatic, ready, remember, adapting, progress, reason } = reference;
    let title = '내 표정에 맞춰 보정하기';
    let hint = '카메라를 켜고 정면을 보면 평소 얼굴의 움직임을 자동으로 학습해요.';
    let phase = '학습 대기';
    if (rehearsing) {
      title = '발표 연습 중';
      hint = '연습이 끝나면 기준값을 다시 조정할 수 있어요.';
      phase = ready ? '기존 보정값 적용 중' : '자동 학습 일시 중단';
    } else if (capturing) {
      title = '무표정을 유지해 주세요';
      hint = reason || '정면에서 편하게 눈을 뜨고 입을 가볍게 다물어 주세요.';
      phase = automatic ? '자동 학습 중' : '직접 보정 중';
    } else if (ready) {
      title = '개인 보정 완료';
      hint = '얼굴이 안정된 동안 기준값을 조금씩 조정해요. 다른 사람이 사용할 때는 다시 보정하세요.';
      phase = adapting ? '기준값 조정 중' : '보정값 적용 준비 완료';
      if (tracking && !adapting) phase = '보정값 적용 중';
    } else if (tracking) {
      phase = '학습 중지';
      hint = '직접 보정을 누르면 기준값을 다시 학습해요.';
    }
    text(byId('learning-title'), title);
    text(byId('learning-hint'), hint);
    text(byId('phase'), phase);
    const ratio = ready && !capturing ? 1 : progress;
    text(byId('progress'), Math.round(ratio * 100) + '%');
    if (byId('training').value !== ratio) byId('training').value = ratio;
    text(byId('before'), ready ? reference.before.toFixed(2) + '%' : '—');
    text(byId('after'), ready ? reference.after.toFixed(2) + '%' : '—');
    text(byId('storage-error'), reference.storageError);
    byId('remember').checked = remember;
    byId('calibrate').disabled = rehearsing || (!tracking && !capturing);
    text(byId('calibrate'), capturing && !automatic ? '보정 취소' : '직접 보정');
    byId('reset').disabled = rehearsing || !(ready || automatic || remember || reference.storageError);
    text(byId('reset'), automatic ? '학습 중지' : '초기화');
  }

  function showPatterns() {
    const { counts, expression, match, capturing, progress, message } = observations;
    const any = counts.some(n => n > 0);
    text(byId('expression'), expression);
    let summary = any ? '비슷한 기록 없음' : '내 상태 기록 없음';
    if (any && counts.filter(n => n >= 2).length < 2) summary = '학습 기록 부족';
    if (any && !canRecord) summary = '비교 대기';
    if (match && canRecord) summary = '비슷한 기록 · ' + match;
    text(byId('match'), summary);
    if (!dialog.open) return;
    for (let i = 0; i < labels.length; i++) {
      text(label.options[i], labels[i] + ' · ' + counts[i] + '회');
    }
    label.disabled = capturing;
    byId('record').disabled = !canRecord && !capturing;
    byId('forget').disabled = !any || capturing;
    text(byId('record'), capturing ? '학습 취소' : '표정 학습');
    text(byId('observed'), expression || '—');
    byId('recording').value = progress;
    let guidance = message;
    if (!reference.ready || reference.capturing) guidance = '자가 보정을 먼저 마쳐 주세요.';
    else if (!canRecord) guidance = '조명을 확인하고 얼굴 전체를 정면으로 보여 주세요.';
    else if (match) guidance = '비슷한 기록 · ' + match;
    text(byId('recording-hint'), guidance);
  }

  function showPose() {
    const index = point.validity.valid ? point.valueAsNumber : -1;
    const pose = currentFrame?.pose;
    for (let i = 0; i < 3; i++) {
      text(angles[i], pose ? pose.rotation[i].toFixed(1) + '°' : '—');
      text(coordinates[i], pose && index >= 0 ? pose[space.value][3 * index + i].toFixed(4) : '—');
    }
    if (index < 0) text(byId('axes'), '0부터 477 사이의 정수를 입력하세요.');
    else if (tracking && !pose) text(byId('axes'), '머리 위치를 찾고 있어요. 얼굴을 정면으로 보여 주세요.');
    else text(byId('axes'), space.value === 'xyz'
      ? '원본 영상 왼쪽 위가 원점이에요. X·Y는 가로·세로 비율, Z는 멀어질수록 커지는 상대 깊이예요.'
      : '두 눈 바깥 끝의 중점이 원점이고 양 끝 사이 거리가 1이에요. 정면 기준 오른쪽·위·카메라 쪽이 양수예요.');
  }

  function display() {
    if (!byId('learning').hidden) showCalibration();
    if (!byId('avatar').hidden) showPose();
    showPatterns();
  }

  function preview() {
    const marker = !byId('avatar').hidden && point.validity.valid ? point.valueAsNumber : -1;
    contour.preview(skin.checked, marker);
  }

  for (const button of tools.children) {
    button.addEventListener('click', () => {
      for (const tab of tools.children) {
        tab.setAttribute('aria-pressed', String(tab === button));
        byId(tab.getAttribute('aria-controls')).hidden = tab !== button;
      }
      if (!byId('analysis').hidden) expressions.render();
      if (!byId('avatar').hidden && !openedAvatar) {
        openedAvatar = true;
        skin.checked = true;
      }
      preview();
      display();
    });
  }

  byId('calibrate').addEventListener('click', () => {
    if (reference.capturing && !reference.automatic) calibration.cancel();
    else calibration.start();
    canRecord = false;
    patterns.lost();
    display();
  });
  byId('remember').addEventListener('change', event => {
    calibration.setRemember(event.target.checked);
    display();
  });
  byId('reset').addEventListener('click', () => {
    if (reference.automatic) calibration.cancel();
    else {
      calibration.reset();
      patterns.reset();
      expressions.clear();
      canRecord = false;
    }
    display();
  });
  for (const item of labels) label.add(new Option(item, item));
  byId('report').addEventListener('click', () => {
    dialog.showModal();
    showPatterns();
  });
  byId('close-mood').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    if (observations.capturing) patterns.cancel();
  });
  byId('record').addEventListener('click', () => {
    if (observations.capturing) patterns.cancel();
    else if (canRecord) patterns.start(label.value);
    showPatterns();
  });
  byId('forget').addEventListener('click', () => {
    patterns.reset();
    showPatterns();
  });
  skin.addEventListener('change', () => {
    text(byId('skin-error'), '');
    preview();
  });
  point.addEventListener('input', () => {
    preview();
    showPose();
  });
  space.addEventListener('change', showPose);

  function update(data) {
    tracking = true;
    const wasCapturing = reference.capturing;
    const pose = tracker.update(data);
    data.scores = calibration.update(data, data.aspect, pose, rehearsing);
    if (wasCapturing && !reference.capturing && reference.ready) {
      expressions.clear();
      patterns.reset();
    }
    if (pose) {
      currentFrame ??= {};
      currentFrame.pose = pose;
      currentFrame.aspect = data.aspect;
      currentFrame.time = data.time;
      currentFrame.scores = data.scores;
    } else currentFrame = null;

    canRecord = reference.ready && !reference.capturing && reference.usable;
    if (!canRecord && observations.capturing) patterns.cancel();
    patterns.update(data.scores, data.time, canRecord);
    contour.track(data, pose);
    expressions.update(data);
    if (data.time - lastRender >= 90 || wasCapturing !== reference.capturing) {
      display();
      lastRender = data.time;
    }
  }

  // Invalidate live consumers on the first miss. Keep the renderer's borrowed
  // buffers intact until sustained loss, including across a window resize.
  function pause(missed) {
    tracking = canRecord = false;
    currentFrame = null;
    if (!missed) return;
    calibration.pause();
    if (observations.capturing) patterns.lost();
    else patterns.cancel();
    if (dialog.open) showPatterns();
  }

  function lost() {
    tracking = canRecord = false;
    currentFrame = null;
    lastRender = -Infinity;
    tracker.reset();
    calibration.lost();
    expressions.clear();
    patterns.lost();
    display();
  }

  function stop() {
    dialog.close();
    calibration.stop();
    patterns.reset();
    lost();
  }

  function setRehearsing(value) {
    rehearsing = value;
    if (value) {
      calibration.pause();
      canRecord = false;
    }
    byId('report').disabled = value;
    display();
  }

  display();
  return { calibration: reference, update, pause, lost, stop, setRehearsing };
}
