import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { readFile, stat } from 'node:fs/promises';

const root = new URL('../', import.meta.url);
const required = [
  'web/index.html', 'web/style.css', 'web/mark.svg', 'web/icons.svg', 'web/avatar.webp',
  'web/vendor/vision_bundle.mjs', 'web/vendor/wasm/vision_wasm_module_internal.js',
  'web/vendor/wasm/vision_wasm_module_internal.wasm',
];
const windows = [
  'desktop/Motion Camera.exe', 'desktop/WebView2Loader.dll',
  'desktop/Microsoft.Web.WebView2.Core.dll', 'desktop/Microsoft.Web.WebView2.WinForms.dll',
];
const modules = new Set();
async function scan(url) {
  if (modules.has(url.href)) return;
  modules.add(url.href);
  const source = await readFile(url, 'utf8');
  for (const [, path] of source.matchAll(/(?:from\s+|import\s*)['"](\.\/[^'"]+\.js)['"]/g)) {
    await scan(new URL(path, url));
  }
}

async function check(name, inspect) {
  try {
    await inspect();
    console.log('정상 · ' + name);
  } catch (error) {
    console.error('확인 필요 · ' + name + ' · ' + error.message);
    process.exitCode = 1;
  }
}

async function files(paths) {
  for (const path of paths) {
    const file = await stat(new URL(path, root));
    if (!file.isFile() || !file.size) throw new Error(path);
  }
}

console.log('Motion Camera · ' + process.platform + ' · Node ' + process.version);
await check('기본 화면과 분석 런타임', () => files(required));
await check('화면·Worker·오디오 모듈', async () => {
  for (const name of ['app', 'vision-worker', 'audio-worklet', 'audio-filter', 'movement-worker']) {
    await scan(new URL('web/' + name + '.js', root));
  }
});
await check('얼굴 추적 모델', async () => {
  const hash = createHash('sha256');
  for await (const block of createReadStream(new URL('web/models/face_landmarker.task', root))) hash.update(block);
  if (hash.digest('hex') !== '64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff') {
    throw new Error('web/models/NOTICE.txt에 명시된 버전과 일치하지 않습니다.');
  }
});
if (process.platform === 'win32') await check('Windows 앱과 WebView2 로더', () => files(windows));
for (const name of ['pose_landmarker_lite.task', 'efficientdet_lite0.tflite']) {
  try {
    await files(['web/models/' + name]);
    console.log('선택 모델 있음 · ' + name);
  } catch {
    console.log('선택 모델 미설치 · ' + name + ' · npm run models 또는 화면 모드에서 파일 선택');
  }
}
console.log('장치 권한과 실제 입력은 앱에서 장치 설정 → 진단 → 30초 동시 점검으로 확인하세요.');
