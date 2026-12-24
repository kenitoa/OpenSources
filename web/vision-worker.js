function reportError(error) {
  self.postMessage({ type: 'error', message: error.message || String(error) });
}

// Read back one thumbnail. Meter the inside of the last face so a bright
// window or a dark wall doesn't control the exposure of the next frame.
const meter = new OffscreenCanvas(24, 18).getContext('2d', { willReadFrequently: true });
const region = { x: 0, y: 0, width: 0, height: 0, time: -Infinity };
const features = [33, 133, 159, 145, 362, 263, 386, 374, 1, 61, 291, 0, 17];
const outline = [10, 152, 234, 454];
let correction;
let previousGain = 1;

function visibleFace(points) {
  // Never infer expressions from off-screen eyes, nose or lips. The model can
  // still follow the face if just the outer contour crosses the image edge.
  for (const index of features) {
    const { x, y } = points[index];
    if (!(x >= 0 && x <= 1 && y >= 0 && y <= 1)) return false;
  }
  const marginX = Math.abs(points[454].x - points[234].x) * .12;
  const marginY = Math.abs(points[152].y - points[10].y) * .12;
  for (const index of outline) {
    const { x, y } = points[index];
    if (!(x >= -marginX && x <= 1 + marginX && y >= -marginY && y <= 1 + marginY)) return false;
  }
  return true;
}

function focusMeter(points, time) {
  const width = Math.abs(points[454].x - points[234].x) * .6;
  const height = Math.abs(points[152].y - points[10].y) * .6;
  const x = (points[234].x + points[454].x - width) / 2;
  const y = (points[10].y + points[152].y - height) / 2;
  if (width > .03 && height > .05 && x >= 0 && y >= 0 && x + width <= 1 && y + height <= 1) {
    region.x = x;
    region.y = y;
    region.width = width;
    region.height = height;
    region.time = time;
  } else region.time = -Infinity;
}

function prepareInput(bitmap, time) {
  const { width, height } = bitmap;
  const elapsed = time - region.time;
  const tracking = elapsed > 0 && elapsed < 350;
  if (tracking) {
    meter.drawImage(bitmap, region.x * width, region.y * height,
      region.width * width, region.height * height, 0, 0, 24, 18);
  } else {
    meter.drawImage(bitmap, width / 4, height / 8, width / 2, height * .75, 0, 0, 24, 18);
  }
  const pixels = meter.getImageData(0, 0, 24, 18).data;
  let sum = 0;
  let squared = 0;
  for (let i = 0; i < pixels.length; i += 4) {
    const y = 0.2126 * pixels[i] + 0.7152 * pixels[i + 1] + 0.0722 * pixels[i + 2];
    sum += y;
    squared += y * y;
  }
  const pixelCount = pixels.length / 4;
  const mean = sum / pixelCount;
  const luma = Math.round(mean);
  if (mean === 0 || !('filter' in meter)) return { image: bitmap, luma };

  // Aim for a mean of 88, keeping two standard deviations of highlights below 220.
  const deviation = Math.sqrt(Math.max(0, squared / pixelCount - mean * mean));
  const target = Math.max(1, Math.min(6, 88 / mean, 220 / (mean + 2 * deviation)));
  // Smooth small exposure changes, but drop gain immediately in bright light.
  const gain = tracking && Math.abs(previousGain - target) < .5
    ? target + (previousGain - target) * Math.exp(-elapsed / 140) : target;
  previousGain = gain;
  if (gain < 1.1) return { image: bitmap, luma };

  if (!correction || correction.canvas.width !== width || correction.canvas.height !== height) {
    correction = new OffscreenCanvas(width, height).getContext('2d', { alpha: false });
  }
  correction.filter = `brightness(${gain.toFixed(1)})`;
  correction.drawImage(bitmap, 0, 0);
  return { image: correction.canvas, luma };
}

function analyzeFrame(landmarker, { bitmap, time, buffer }) {
  const { image, luma } = prepareInput(bitmap, time);
  const { faceLandmarks, faceBlendshapes, facialTransformationMatrixes } = landmarker.detectForVideo(image, time);
  const count = faceLandmarks.length;
  const result = {
    type: 'result', time, count, luma, enhanced: image !== bitmap,
    aspect: bitmap.width / bitmap.height,
    face: null, depth: null, matrix: null, scores: null,
  };
  const landmarks = faceLandmarks[0];
  const categories = faceBlendshapes[0]?.categories;
  if (count !== 1 || landmarks?.length !== 478 || categories?.length !== 52 || !visibleFace(landmarks)) {
    // Brief motion blur shouldn't switch metering to the background. The
    // existing 350 ms limit still expires the region without a fresh match.
    if (count > 1) region.time = -Infinity;
    self.postMessage(result);
    return;
  }

  focusMeter(landmarks, time);
  const transform = facialTransformationMatrixes[0];
  // Reuse the previous transferable after the consumer has finished with it.
  const n = landmarks.length;
  const size = n * 3 + categories.length + 16;
  const values = new Float32Array(buffer?.byteLength === size * 4 ? buffer : size);
  const face = values.subarray(0, n * 2);
  const depth = values.subarray(n * 2, n * 3);
  const scores = values.subarray(n * 3, -16);
  for (let i = 0; i < landmarks.length; i++) {
    face[i * 2] = landmarks[i].x;
    face[i * 2 + 1] = landmarks[i].y;
    depth[i] = landmarks[i].z;
  }
  if (transform?.rows === 4 && transform.columns === 4 && transform.data.length === 16) {
    result.matrix = values.subarray(-16);
    result.matrix.set(transform.data);
  }
  scores.fill(NaN);
  for (const category of categories) scores[category.index] = category.score;
  if (!scores.every(Number.isFinite)) {
    self.postMessage(result);
    return;
  }
  result.face = face;
  result.depth = depth;
  result.scores = scores;
  self.postMessage(result, [values.buffer]);
}

async function initialize() {
  const { FaceLandmarker, FilesetResolver } = await import('/vendor/vision_bundle.mjs');
  const fileset = await FilesetResolver.forVisionTasks('/vendor/wasm', true);
  const [{ default: factory }, wasm] = await Promise.all([
    import(fileset.wasmLoaderPath),
    WebAssembly.compileStreaming(fetch(fileset.wasmBinaryPath)),
  ]);
  function instantiateWasm(imports, ready) {
    ready(new WebAssembly.Instance(wasm, imports), wasm);
  }
  self.ModuleFactory = factory;
  self.Module = { instantiateWasm };
  const landmarker = await FaceLandmarker.createFromOptions(fileset, {
    baseOptions: { modelAssetPath: '/models/face_landmarker.task' },
    runningMode: 'VIDEO',
    numFaces: 2,
    // Admit weak candidates (e.g. smaller faces), then require a stronger
    // confirmation from the detailed landmark model before reporting them.
    minFaceDetectionConfidence: .35,
    minFacePresenceConfidence: .55,
    outputFaceBlendshapes: true,
    outputFacialTransformationMatrixes: true,
  });

  self.onmessage = ({ data }) => {
    if (data.type !== 'frame') return;
    try {
      analyzeFrame(landmarker, data);
    } catch (error) {
      reportError(error);
    } finally {
      data.bitmap.close();
    }
  };
  self.postMessage({ type: 'ready' });
}

initialize().catch(reportError);
