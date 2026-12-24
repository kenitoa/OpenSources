// Distances use the outer eye span as one unit. Keep only scalar measurements
// in the neutral profile, never the point cloud. The index order is persistent.
const leftLid = 0, rightLid = 1, lipGap = 2;
const irisX = 3, irisY = 5;
const brow = 7, innerBrow = 9;
const corner = 10, mouthWidth = 12, mouthCenter = 13;
const chinX = 14, chinZ = 15, leftCheek = 16, rightCheek = 17;
const nostril = 18, pitch = 20, yaw = 21;
const lipLevel = 22;
export const cueCount = 23;
const leftPairs = [385, 380, 386, 374, 387, 373];
const rightPairs = [158, 153, 159, 145, 160, 144];

// Use the current frame for eyelids. Averaging three pairs in the eye's own
// coordinate system captures short closures without mistaking roll for a wink.
function aperture(face, aspect, inner, outer, pairs) {
  const dx = (face[2*outer] - face[2*inner]) * aspect;
  const dy = face[2*outer+1] - face[2*inner+1];
  const widthSquared = dx*dx + dy*dy;
  if (widthSquared < .0004) return NaN;
  let total = 0;
  for (let i = 0; i < pairs.length; i += 2) {
    const a = 2 * pairs[i];
    const b = 2 * pairs[i + 1];
    total += Math.abs(dx * (face[b+1] - face[a+1]) - dy * (face[b] - face[a]) * aspect);
  }
  return total / (3 * widthSquared);
}

export function measureCues(data, pose, cues) {
  if (!pose || data.luma < 6 || data.luma > 248) return false;
  const { local: p, rawRotation: rotation = pose.rotation } = pose;
  if (Math.abs(rotation[0]) > 32 || Math.abs(rotation[1]) > 38) return false;
  const { face, aspect } = data;
  cues[leftLid] = aperture(face, aspect, 362, 263, leftPairs);
  cues[rightLid] = aperture(face, aspect, 133, 33, rightPairs);
  cues[lipGap] = Math.max(0, p[13*3+1] - p[14*3+1]);
  cues[pitch] = rotation[0];
  cues[yaw] = rotation[1];

  // The head-local frame removes translation and rigid head rotation.
  for (let side = 0; side < 2; side++) {
    const outer = 3 * (side ? 33 : 263);
    const inner = 3 * (side ? 133 : 362);
    const iris = 3 * (side ? 468 : 473);
    const span = Math.abs(p[outer] - p[inner]);
    if (span < .14) return false;
    cues[irisX + side] = (p[iris] - (p[outer] + p[inner]) / 2) / span;
    cues[irisY + side] = (p[iris+1] - (p[outer+1] + p[inner+1]) / 2) / span;
  }
  cues[brow] = (p[334*3+1] + p[293*3+1]) / 2;
  cues[brow+1] = (p[105*3+1] + p[63*3+1]) / 2;
  cues[innerBrow] = (p[336*3+1] + p[107*3+1]) / 2;
  const middle = (p[13*3+1] + p[14*3+1]) / 2;
  cues[corner] = p[291*3+1] - middle;
  cues[corner+1] = p[61*3+1] - middle;
  cues[lipLevel] = middle - p[168*3+1];
  cues[mouthWidth] = p[291*3] - p[61*3];
  cues[mouthCenter] = (p[13*3] + p[14*3]) / 2 - p[2*3];
  cues[chinX] = (p[152*3] + p[175*3] + p[199*3]) / 3 - p[6*3];
  cues[chinZ] = (p[152*3+2] + p[175*3+2] + p[199*3+2]) / 3 - p[6*3+2];
  cues[leftCheek] = (p[361*3] + p[411*3] + p[425*3]) / 3 - p[352*3];
  cues[rightCheek] = p[123*3] - (p[132*3] + p[187*3] + p[205*3]) / 3;
  cues[nostril] = p[327*3+1] - p[2*3+1];
  cues[nostril+1] = p[98*3+1] - p[2*3+1];
  return cues.every(Number.isFinite);
}

function ramp(value, start, end) {
  return Math.max(0, Math.min(1, (value - start) / (end - start)));
}

export function neutralGuidance(cues) {
  if (Math.min(cues[leftLid], cues[rightLid]) < .085) return '눈을 편하게 떠 주세요.';
  if (cues[lipGap] > .065) return '입을 가볍게 다물고 힘을 빼 주세요.';
  return '';
}

function closure(ratio, opposite, score, calibrated) {
  // An asymmetric movement can trigger earlier than a bilateral blink.
  // Keep small, equal changes during a smile below the blink threshold.
  const shut = ramp(1 - ratio, calibrated ? .42 : .49, .71);
  const wink = ramp(opposite - ratio, .12, .44) * ramp(1 - ratio, .14, .55);
  const model = score + score * (1 - score) * ramp(1 - ratio, .12, .5);
  return Math.max(model, shut, wink);
}

function cornerLift(cues, neutral, noise, side, gap, frontal) {
  const i = corner + side;
  const curvature = cues[i] - (neutral?.[i] ?? 0);
  // The lip midpoint falls when the jaw opens. Recover actual corner
  // travel relative to the nose bridge. Older profiles only have lip gap.
  const travel = neutral?.[lipLevel]
    ? curvature + cues[lipLevel] - neutral[lipLevel]
    : curvature - .5 * Math.max(0, gap);
  // Translating the entire mouth upward isn't a smile. Require a change
  // in curvature or width too, independently for each side.
  const widening = neutral ? Math.max(0, cues[mouthWidth] - neutral[mouthWidth]) : 0;
  const rise = Math.min(travel, curvature + .25 * widening + .004);
  const jitter = neutral ? Math.min(.022, 1.8 * noise[i]) : 0;
  return frontal * ramp(rise - jitter, neutral ? .007 : .018, neutral ? .066 : .09);
}

function suppressHiddenGaze(scores, side) {
  const visibility = 1 - ramp(scores[9 + side], .35, .72);
  for (let i = 11 + side; i <= 18; i += 2) scores[i] *= visibility;
  scores[21 + side] *= visibility;
}

// Model evidence is primary for ambiguous actions. Only distinct physical
// measurements (e.g. closed eyelids, a moving jaw) can trigger on their own.
export function refineScores(scores, cues, neutral, noise) {
  const left = cues[leftLid], right = cues[rightLid];
  const leftRest = neutral?.[leftLid] || .27;
  const rightRest = neutral?.[rightLid] || .27;
  const leftRatio = left / leftRest, rightRatio = right / rightRest;
  scores[9] = closure(leftRatio, rightRatio, scores[9], !!neutral);
  scores[10] = closure(rightRatio, leftRatio, scores[10], !!neutral);
  // A smile can narrow both eyes. Resolve asymmetric closures from the
  // measured opening only when the opposite lid is clearly separated.
  if (scores[10] >= .70 && leftRatio > .45 && leftRatio > rightRatio * 1.65) scores[9] = Math.min(scores[9], .25);
  if (scores[9] >= .70 && rightRatio > .45 && rightRatio > leftRatio * 1.65) scores[10] = Math.min(scores[10], .25);
  const gap = cues[lipGap] - (neutral?.[lipGap] || 0);
  // Teeth can show without the jaw dropping. Require a larger gap only
  // while both corners rise and the model sees little jaw motion.
  const smile = ramp(Math.min(scores[44], scores[45]), .25, .65);
  const allowance = .075 * smile * (1 - ramp(scores[25], .06, .25));
  scores[25] = Math.max(scores[25], ramp(gap, .025 + allowance, .49));

  const turn = Math.abs(cues[yaw] - (neutral?.[yaw] ?? 0));
  const nod = Math.abs(cues[pitch] - (neutral?.[pitch] ?? 0));
  const poseWeight = 1 - ramp(Math.max(turn, nod), 10, 26);
  for (let side = 0; side < 2; side++) {
    const lift = cornerLift(cues, neutral, noise, side, gap, poseWeight);
    scores[44 + side] = Math.max(scores[44 + side], lift);
  }
  if (neutral) {
    const frontal = 1 - ramp(Math.max(turn, nod), 7, 19);
    const change = (index, min, max, direction = 1) => {
      const delta = (cues[index] - neutral[index]) * direction;
      return ramp(delta - 2.5 * noise[index], min, max);
    };
    const support = (index, signal) => {
      const evidence = ramp(scores[index], .025, .17);
      const adjusted = Math.min(scores[index] + .25, signal * evidence);
      scores[index] = Math.max(scores[index], adjusted);
    };

    // Require binocular agreement to avoid interpreting one bad iris as gaze.
    const horizontal = Math.min(change(irisX, .044, .17), change(irisX+1, .044, .17));
    const reverse = Math.min(change(irisX, .044, .17, -1), change(irisX+1, .044, .17, -1));
    for (let side = 0; side < 2; side++) {
      const lid = leftLid + side;
      const eyeHeight = cues[lid] / Math.max(.10, neutral[lid]);
      support(21 + side, ramp(eyeHeight, 1.12, 1.65));
      support(11 + side, change(irisY + side, .03, .14, -1) * frontal);
      support(17 + side, change(irisY + side, .03, .14) * frontal);
      support(13 + side, (side ? horizontal : reverse) * frontal);
      support(15 + side, (side ? reverse : horizontal) * frontal);
      support(1 + side, change(brow + side, .014, .095, -1) * frontal);
      support(4 + side, change(brow + side, .018, .115) * frontal);
      support(50 + side, change(nostril + side, .009, .046) * frontal);
      support(30 + side, change(corner + side, .018, .11, -1) * frontal);
    }
    support(3, change(innerBrow, .018, .12) * frontal);
    support(38, change(mouthWidth, .045, .19, -1) * frontal);
    support(33, change(mouthCenter, .02, .11) * frontal);
    support(39, change(mouthCenter, .02, .11, -1) * frontal);

    // Chin displacement must be independent of head pose. Do not interpret
    // speech or a smile as forward jaw motion or inflated cheeks.
    const steady = 1 - ramp(Math.max(turn, nod), 3, 10);
    const closedMouth = 1 - ramp(cues[lipGap], .025, .10);
    const relaxed = 1 - ramp(Math.max(scores[44], scores[45], scores[38]), .2, .5);
    scores[24] = Math.max(scores[24], change(chinX, .033, .135) * steady);
    scores[26] = Math.max(scores[26], change(chinX, .033, .135, -1) * steady);
    scores[23] = Math.max(scores[23], change(chinZ, .04, .138) * steady * closedMouth * relaxed);
    const puff = Math.min(change(leftCheek, .017, .075), change(rightCheek, .017, .075));
    scores[6] = Math.max(scores[6], puff * steady * closedMouth * relaxed);
  }
  suppressHiddenGaze(scores, 0);
  suppressHiddenGaze(scores, 1);
}
