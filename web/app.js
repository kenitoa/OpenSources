import { openCamera } from './camera.js';
import { createContour } from './contour.js';
import { createAnalysis, getAvatarFrame } from './analysis.js';
import { createStudio } from './studio.js';

const byId = (id) => document.getElementById(id);
const workspace = byId('workspace');
const video = byId('camera');
const action = byId('action');
const expand = byId('expand');
const guide = byId('guide');
const light = byId('light');
const contour = createContour(byId('contour'), () => {
  byId('skin').checked = false;
  byId('skin-error').textContent = '캐릭터를 불러오지 못해 윤곽을 표시해요. 다시 선택해 주세요.';
});
const analysis = createAnalysis(contour);
const desktop = window.chrome?.webview;
let session;
let streaming = false;
let dark = false;
let autoLight = false;
const studio = createStudio(video, () => {
  if (session) stop('switch');
  start();
}, analysis.setRehearsing);

const errors = {
  NotAllowedError: ['카메라 권한이 필요해요', desktop
    ? '다시 시도해서 카메라 사용을 허용해 주세요. 요청이 뜨지 않으면 Windows 카메라 권한을 확인해 주세요.'
    : '주소창의 사이트 설정에서 카메라를 허용한 뒤 다시 시도해 주세요.'],
  NotFoundError: ['카메라를 찾을 수 없어요', '카메라 연결을 확인하고 다시 시도해 주세요.'],
  NotReadableError: ['카메라를 사용할 수 없어요', '카메라를 사용 중인 다른 앱을 종료하고 다시 시도해 주세요.'],
  ModelError: ['표정 분석을 시작하지 못했어요', '앱의 모델 파일과 실행 환경을 확인한 뒤 다시 시도해 주세요.'],
  Unsupported: ['카메라를 지원하는 환경이 필요해요', desktop
    ? 'Microsoft Edge WebView2 런타임을 업데이트한 뒤 앱을 다시 열어 주세요.'
    : '최신 Chrome 또는 Edge에서 HTTPS나 localhost로 열어 주세요.'],
};

function instructions(heading, hint) {
  if (byId('heading').textContent !== heading) byId('heading').textContent = heading;
  if (byId('hint').textContent !== hint) byId('hint').textContent = hint;
}

function label(text, icon) {
  action.querySelector('span').textContent = text;
  action.querySelector('use').setAttribute('href', 'icons.svg#' + icon);
}

function state(name, status) {
  if (byId('status').textContent !== status) byId('status').textContent = status;
  if (workspace.dataset.state !== name) workspace.dataset.state = name;
}

function illuminate() {
  // Keep automatic fill light on until stop to avoid oscillation as the face brightens.
  if (light.value === 'auto' && dark) autoLight = true;
  const lit = streaming && (light.value === 'on' || (light.value === 'auto' && autoLight));
  document.body.classList.toggle('lit', lit);
  contour.theme();
}

function idleInstructions() {
  const hints = {
    auto: '어두우면 화면이 밝아져 얼굴을 비춰요.',
    on: '카메라를 켜면 화면이 밝아져 얼굴을 비춰요.',
    off: '얼굴이 잘 보이도록 주변 조명을 켜 주세요.',
  };
  instructions('얼굴 움직임을 분석해 보세요', hints[light.value]);
}

function stop(reason) {
  session?.stop();
  studio.stop(reason);
  session = null;
  streaming = dark = autoLight = false;
  illuminate();
  analysis.stop();
  contour.guide();
  byId('stats').textContent = '';
  byId('device').textContent = '';
  action.classList.remove('secondary');
  const error = errors[reason];
  state(error ? 'error' : 'idle', '미리보기');
  label(error ? '다시 시도' : '카메라 켜기', 'video');
  if (error) instructions(...error);
  else if (reason === 'hidden') instructions('카메라가 꺼졌어요', '화면을 벗어나 카메라를 껐어요. 다시 켜서 이어가세요.');
  else idleInstructions();
}

function loading(track) {
  studio.loading(track);
  streaming = true;
  illuminate();
  state('waiting', '준비 중');
  instructions('표정 분석을 준비하고 있어요', '얼굴 전체가 카메라에 보이도록 앉아 주세요.');
  label('카메라 끄기', 'stop');
}

const notices = {
  face: ['얼굴 찾는 중', '눈과 입이 보이도록 카메라를 맞춰 주세요.'],
  multiple: ['여러 얼굴 감지', '한 사람만 화면에 들어와 주세요.'],
  signal: ['영상 입력 대기', '영상이 돌아오면 자동으로 이어집니다. 계속 멈춰 있다면 카메라 연결을 확인해 주세요.'],
  slow: ['분석 지연', '영상은 들어오고 있어요. 분석이 끝나는 대로 다시 시작해요.'],
};

function lost(reason) {
  if (workspace.dataset.state !== 'paused') {
    analysis.lost();
    contour.guide();
  }
  const [status, hint] = notices[reason];
  state('paused', status);
  byId('stats').textContent = '';
  instructions('분석을 잠시 멈췄어요', reason === 'face' && dark
    ? '주변 조명을 켜고 얼굴이 보이도록 카메라를 맞춰 주세요.' : hint);
}

function sample(data) {
  analysis.update(data);
  const guidance = studio.face(data, getAvatarFrame()?.pose);
  const { capturing, ready, reason } = analysis.calibration;
  if (studio.running) instructions('발표 연습 중', guidance || '카메라를 바라보며 편안하게 말해 보세요.');
  else if (capturing) instructions('무표정을 잠시 유지해 주세요', reason || '움직임이 안정되면 내 표정의 기준값을 학습해요.');
  else if (guidance) instructions('화면 구도를 맞춰 보세요', guidance);
  else if (!byId('practice').hidden) instructions('얼굴을 잘 따라가고 있어요', '리허설에서 입 움직임과 마이크 음량을 비교해 보세요.');
  else instructions('눈을 깜빡이거나 웃어 보세요', ready
    ? '표정 분석에서 동작을 확인하거나 아바타에 표정을 입혀 보세요.'
    : '자가 보정에서 내 표정의 기준값을 학습할 수 있어요.');
  if (workspace.dataset.state !== 'live') state('live', '실시간 분석');
}

function start() {
  if (!navigator.mediaDevices?.getUserMedia || !video.requestVideoFrameCallback || !window.createImageBitmap || !window.Worker) {
    stop('Unsupported');
    return;
  }
  state('waiting', '권한 대기 중');
  label('취소', 'close');
  action.classList.add('secondary');
  byId('device').textContent = '';
  instructions('카메라 사용을 허용해 주세요', desktop
    ? '카메라 사용 요청에서 ‘예’를 선택해 주세요.'
    : '브라우저의 카메라 권한 요청에서 허용을 선택해 주세요.');
  session = openCamera(video, {
    loading, lost, sample, ready: studio.ready, frame: studio.frame, result: studio.result,
    pause(missed) {
      analysis.pause(missed);
      studio.missing();
    },
    light(value) {
      dark = value;
      illuminate();
    },
    stats(fps, enhanced) {
      if (workspace.dataset.state !== 'live') return;
      byId('stats').textContent = (enhanced ? '저조도 보정 · ' : '') + '분석 ' + fps + ' fps';
    },
    error: (code) => stop(code === 'OverconstrainedError' ? 'NotFoundError' : errors[code] ? code : 'NotReadableError'),
  }, studio.options);
}

action.addEventListener('click', () => session ? stop() : start());
light.addEventListener('change', () => {
  autoLight = false;
  illuminate();
  if (workspace.dataset.state === 'idle') idleInstructions();
});
byId('help').addEventListener('click', () => guide.showModal());
document.addEventListener('visibilitychange', () => {
  if (document.hidden) stop('hidden');
});
window.addEventListener('pagehide', () => stop('hidden'));
desktop?.addEventListener('message', ({ data }) => {
  if (data === 'minimized') stop('hidden');
  if (typeof data === 'string' && data.startsWith('native:')) byId('device').textContent = data.slice(7);
});

expand.hidden = !document.fullscreenEnabled;
expand.addEventListener('click', async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await workspace.requestFullscreen();
  } catch {
    expand.hidden = !document.fullscreenElement;
  }
});
document.addEventListener('fullscreenchange', () => {
  const active = Boolean(document.fullscreenElement);
  expand.title = active ? '전체 화면 종료' : '전체 화면';
  expand.setAttribute('aria-label', expand.title);
  expand.querySelector('use').setAttribute('href', 'icons.svg#' + (active ? 'shrink' : 'expand'));
});
