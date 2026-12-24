const pointCount = 478;
const surfaceCount = 468;
const rightEye = 33 * 3;
const leftEye = 263 * 3;
const degrees = 180 / Math.PI;
// MediaPipe FaceGeometryFromLandmarksGraph uses a 63° vertical virtual camera.
const frustumHeight = 2 * Math.tan(63 / degrees / 2);

function unproject(face, depth, aspect, camera) {
  // The model fits the face surface without the ten iris points. Its uniform
  // metric scale cancels when we divide by the outer eye distance below.
  let depthSum = 0;
  for (let i = 0; i < surfaceCount; i++) depthSum += depth[i];
  const center = depthSum / surfaceCount;
  const width = frustumHeight * aspect;
  for (let i = 0; i < pointCount; i++) {
    const distance = 1 + (depth[i] - center) * width;
    if (!Number.isFinite(distance) || distance <= 0) return false;
    camera[3 * i] = (face[2 * i] - .5) * width * distance;
    camera[3 * i + 1] = (.5 - face[2 * i + 1]) * frustumHeight * distance;
    camera[3 * i + 2] = -distance;
  }
  return true;
}

function angles(matrix, rotation) {
  // Column-major Rz(roll) Ry(yaw) Rx(pitch). At a vertical singularity
  // combine the two coupled rotations into pitch and choose zero roll.
  const horizontal = Math.hypot(matrix[0], matrix[1]);
  const singular = horizontal < 1e-6;
  const pitch = singular ? Math.atan2(-matrix[9], matrix[5]) : Math.atan2(matrix[6], matrix[10]);
  rotation[0] = pitch * degrees;
  rotation[1] = Math.atan2(-matrix[2], horizontal) * degrees;
  rotation[2] = singular ? 0 : Math.atan2(matrix[1], matrix[0]) * degrees;
}

// The three axes of a similarity transform must form a right-handed basis.
// A finite first axis alone doesn't guarantee usable local coordinates.
function validBasis(m, scale) {
  if (scale < 1e-6) return false;
  const determinant = m[8] * (m[1] * m[6] - m[2] * m[5]) +
    m[9] * (m[2] * m[4] - m[0] * m[6]) + m[10] * (m[0] * m[5] - m[1] * m[4]);
  return Math.abs(determinant / (scale ** 3) - 1) < .01 &&
    Math.abs(Math.hypot(m[4], m[5], m[6]) / scale - 1) < .005 &&
    Math.abs(Math.hypot(m[8], m[9], m[10]) / scale - 1) < .005;
}

function smoothAngles(previous, current, retention) {
  for (let i = 0; i < 3; i++) {
    const delta = ((current[i] - previous[i] + 540) % 360) - 180;
    const filtered = current[i] - delta * retention / (1 + (delta / 3) ** 2);
    previous[i] = ((filtered + 540) % 360) - 180;
  }
}

function smooth(points, offset, x, y, z, retention, units, aspect = 1) {
  const dx = x - points[offset];
  const dy = y - points[offset + 1];
  const dz = z - points[offset + 2];
  // Reduce smoothing for fast motion such as a blink. Use one gain per
  // point so that an oblique movement retains its direction.
  const distanceSquared = dx * dx + (dy / aspect) ** 2 + dz * dz;
  const gain = 1 - retention / (1 + distanceSquared / (.03 * units) ** 2);
  points[offset] += dx * gain;
  points[offset + 1] += dy * gain;
  points[offset + 2] += dz * gain;
}

/**
 * Reused buffers, valid until the next update/reset. XYZ triples are in
 * MediaPipe order, before mirroring. xyz uses normalized image X right, Y
 * down and relative Z away (width units). local uses X right, Y up, Z
 * toward camera at neutral, centered between eye corners in eye-span units.
 * matrix and rawRotation are unfiltered for pose checks. rotation gives
 * stabilized pitch, yaw and roll in degrees. Depth is a monocular estimate.
 */
export function createPoseTracker() {
  const camera = new Float32Array(pointCount * 3);
  const xyz = new Float32Array(pointCount * 3);
  const local = new Float32Array(pointCount * 3);
  const matrix = new Float32Array(16);
  const rotation = new Float32Array(3);
  const rawRotation = new Float32Array(3);
  const pose = { xyz, local, matrix, rotation, rawRotation };
  let previousTime = -Infinity;
  let previousAspect = 0;

  function reset() {
    previousTime = -Infinity;
    camera.fill(0);
    xyz.fill(0);
    local.fill(0);
    matrix.fill(0);
    rotation.fill(0);
    rawRotation.fill(0);
    return null;
  }

  function update(data, aspect = data?.aspect) {
    if (!data || !Number.isFinite(data.time) || !Number.isFinite(aspect) || aspect <= 0) return reset();
    const { face, depth, matrix: transform, time } = data;
    if (face?.length !== pointCount * 2 || depth?.length !== pointCount || transform?.length !== 16 ||
        !transform.every(Number.isFinite) || !face.every(Number.isFinite) ||
        !unproject(face, depth, aspect, camera)) return reset();

    const span = Math.hypot(
      camera[leftEye] - camera[rightEye],
      camera[leftEye + 1] - camera[rightEye + 1],
      camera[leftEye + 2] - camera[rightEye + 2],
    );
    const scale = Math.hypot(transform[0], transform[1], transform[2]);
    if (!Number.isFinite(span) || span < 1e-6 || !validBasis(transform, scale)) return reset();
    matrix.set(transform);
    angles(matrix, rawRotation);

    const cx = (camera[leftEye] + camera[rightEye]) / 2;
    const cy = (camera[leftEye + 1] + camera[rightEye + 1]) / 2;
    const cz = (camera[leftEye + 2] + camera[rightEye + 2]) / 2;
    const screenSpan = span / (frustumHeight * aspect);
    const localScale = 1 / (span * scale);
    const elapsed = time - previousTime;
    const reuse = elapsed > 0 && elapsed < 350 && aspect === previousAspect;
    const retention = reuse ? Math.exp(-elapsed / 150) : 0;
    smoothAngles(rotation, rawRotation, retention);
    previousTime = time;
    previousAspect = aspect;

    for (let i = 0; i < pointCount; i++) {
      const offset = i * 3;
      smooth(xyz, offset, face[2 * i], face[2 * i + 1], depth[i], retention, screenSpan, aspect);
      // Invert the rigid rotation via its transpose after removing translation
      // and uniform scale. Filter expression vectors separately from head motion.
      const x = (camera[offset] - cx) * localScale;
      const y = (camera[offset + 1] - cy) * localScale;
      const z = (camera[offset + 2] - cz) * localScale;
      const lx = x * matrix[0] + y * matrix[1] + z * matrix[2];
      const ly = x * matrix[4] + y * matrix[5] + z * matrix[6];
      const lz = x * matrix[8] + y * matrix[9] + z * matrix[10];
      smooth(local, offset, lx, ly, lz, retention, 1);
    }
    return pose;
  }

  return { update, reset };
}
