import { createHash } from 'node:crypto';
import { constants, createReadStream, createWriteStream } from 'node:fs';
import { copyFile, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pipeline } from 'node:stream/promises';

const models = [
  {
    name: 'pose_landmarker_lite.task',
    source: 'pose_landmarker/pose_landmarker_lite/float16/1',
    sha256: '59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a',
  },
  {
    name: 'efficientdet_lite0.tflite',
    source: 'object_detector/efficientdet_lite0/int8/1',
    sha256: '0720bf247bd76e6594ea28fa9c6f7c5242be774818997dbbeffc4da460c723bb',
  },
];

async function checksum(path) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest('hex');
}

async function install({ name, source, sha256 }) {
  const destination = new URL('../web/models/' + name, import.meta.url);
  try {
    if (await checksum(destination) !== sha256) {
      throw new Error('같은 이름의 다른 모델이 있어요. 기존 파일을 다른 이름으로 옮긴 뒤 다시 시도하세요.');
    }
    return '설치된 파일 확인 완료';
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }

  const folder = await mkdtemp(join(tmpdir(), 'motion-camera-'));
  const path = join(folder, name);
  try {
    const url = 'https://storage.googleapis.com/mediapipe-models/' + source + '/' + name;
    const response = await fetch(url, { signal: AbortSignal.timeout(60000) });
    if (!response.ok) throw new Error('다운로드 실패 · HTTP ' + response.status);
    await pipeline(response.body, createWriteStream(path));
    if (await checksum(path) !== sha256) throw new Error('다운로드한 파일의 SHA-256 검증에 실패했어요.');
    await copyFile(path, destination, constants.COPYFILE_EXCL);
    return '설치 완료';
  } finally {
    await rm(folder, { recursive: true, force: true });
  }
}

for (const model of models) {
  try {
    console.log(model.name, await install(model));
  } catch (error) {
    console.error(model.name, error.message);
    process.exitCode = 1;
  }
}
