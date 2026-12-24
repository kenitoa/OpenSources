// Only one experimental task is loaded at a time, after an explicit file choice.
import { FilesetResolver, PoseLandmarker, ObjectDetector } from './vendor/vision_bundle.mjs';

function reportError() {
  self.postMessage({ type: 'error' });
}

async function initialize({ mode, file, backend }) {
  const pose = mode === 'pose';
  if (!file) {
    const path = pose ? '/models/pose_landmarker_lite.task' : '/models/efficientdet_lite0.tflite';
    const response = await fetch(path).catch(() => null);
    if (!response?.ok) {
      self.postMessage({ type: 'missing' });
      return;
    }
    file = response;
  }
  const fileset = await FilesetResolver.forVisionTasks('/vendor/wasm', true);
  const [{ default: factory }, wasm, bytes] = await Promise.all([
    import(fileset.wasmLoaderPath),
    WebAssembly.compileStreaming(fetch(fileset.wasmBinaryPath)),
    file.arrayBuffer(),
  ]);
  self.ModuleFactory = factory;
  self.Module = {
    instantiateWasm(imports, ready) {
      ready(new WebAssembly.Instance(wasm, imports), wasm);
    },
  };
  const detector = await (pose ? PoseLandmarker : ObjectDetector).createFromOptions(fileset, {
    baseOptions: { modelAssetBuffer: new Uint8Array(bytes), delegate: backend },
    runningMode: 'VIDEO',
    ...(pose ? { numPoses: 1 } : { maxResults: 4, scoreThreshold: .5 }),
  });
  self.onmessage = ({ data: { bitmap, time } }) => {
    try {
      const result = detector.detectForVideo(bitmap, time);
      if (pose) {
        self.postMessage({ type: 'result', time, joints: result.landmarks[0] || [] });
      } else {
        const objects = [];
        for (const { boundingBox, categories } of result.detections) {
          if (!boundingBox || !categories.length) continue;
          const { originX, originY, width, height } = boundingBox;
          const { categoryName, score } = categories[0];
          objects.push({
            left: 1 - (originX + width) / bitmap.width, right: 1 - originX / bitmap.width,
            top: originY / bitmap.height, bottom: (originY + height) / bitmap.height,
            label: (categoryName || '물체').slice(0, 28) + ' ' + Math.round(score * 100) + '%',
          });
        }
        self.postMessage({ type: 'result', time, objects });
      }
    } catch {
      reportError();
    } finally {
      bitmap.close();
    }
  };
  self.postMessage({ type: 'ready' });
}

self.onmessage = ({ data }) => initialize(data).catch(reportError);
