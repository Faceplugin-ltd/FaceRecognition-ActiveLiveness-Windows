// Tunable thresholds for the active liveness session.
// All landmark-based values are dimensionless ratios (normalised by face size),
// so they do not depend on camera resolution.

export const DEFAULT_CONFIG = {
  // ---- session mode ----
  // "circle":  head circle (random start + direction) + one quick action. ~5 s.
  // "classic": turn left, turn right, blink + one extra, step by step.
  mode: "circle",
  quickPool: ["blink"], // circle mode: quick action after the circle
  // the whole check (and the video) must finish within this, per mode
  maxSessionMs: { circle: 20000, classic: 30000 },

  // ---- classic mode plan ----
  // Always included: turnLeft, turnRight, blink.
  // This many extra challenges are drawn at random from `extraPool`.
  extraChallenges: 1,
  // "distance" (move closer) is available but not used by default: its perspective
  // check needs tuning on real cameras. Add it here to enable it.
  extraPool: ["lookUp", "lookDown"],
  challengeTimeoutMs: 9000,
  maxFailedAttempts: 2, // failed attempts allowed before the whole session fails
  retryPauseMs: 1000,
  betweenStepsMs: 250,

  // ---- prompt timing (anti-replay) ----
  promptDelayMinMs: 300, // random wait before an instruction is shown
  promptDelayMaxMs: 900,
  // reaction = time from the instruction appearing until the movement is half done
  // how far the head may drift from the starting position while waiting for a prompt
  neutral: { yawProxy: 0.08, pitchProxy: 0.08 },
  readyGraceMs: 400, // a problem must last this long before the wait restarts
  minReactionMs: 200, // faster than this is not a human reaction to the prompt
  maxReactionMs: 3000,

  // ---- calibration ----
  calibration: {
    minFrames: 4,
    minDurationMs: 500,
    graceMs: 500, // bad frames shorter than this are skipped, not a restart
    // only "roughly facing the camera" is needed here: every later check is
    // relative to this baseline. Off-centre laptop cameras and the pose model's
    // own bias (~-17° pitch on some frontal faces) make strict limits misfire.
    maxYawDeg: 30,
    maxPitchDeg: 35,
    maxYawProxy: 0.3, // |nose offset| in face widths (~20 degrees)
    maxDrift: 0.06, // head must stay this still (nose offset range) while the baseline is taken
  },

  // ---- per-frame guards ----
  guard: {
    minFaceWidth: 0.16, // face width / frame width
    maxFaceWidth: 0.62,
    maxFaceWidthDistance: 0.85, // allowed while doing the distance challenge
    maxCenterOffset: 0.22, // face centre distance from frame centre (frame widths)
    maxLostMs: 1500,
    maxMultiFaceMs: 800,
    jumpMaxDtMs: 250, // only consecutive frames closer than this are checked
    maxJumpFaceWidths: 0.6, // centre jump in one frame
    maxScaleJump: 1.4, // size ratio change in one frame
    maxJumpStrikes: 2,
  },

  // ---- challenges ----
  turn: {
    minProxyDelta: 0.12, // nose shift relative to the jaw line, in face widths
    minYawDeg: 15, // pose model magnitude (used when pose model is available)
    // nose deviation from a flat-surface (homography) fit, in eye widths.
    // Photos/screens measured <= 0.05 however they were tilted; a real head turned ~25 deg gives > 0.08
    minPlanarResidual: 0.08,
    wrongDirectionDelta: 0.09,
    centerDelta: 0.07, // "back to centre" after a turn
  },
  look: {
    minProxyDelta: 0.06, // vertical nose position change, in eye widths
    minPitchDeg: 10,
    minPlanarResidual: 0.07,
    wrongDirectionDelta: 0.06,
    centerDelta: 0.06, // "back to centre" after a tilt
  },
  blink: {
    // closedness score: 0 = eyes as open as at calibration, 1 = shut (see BlinkChallenge)
    earDropFull: 0.45, // eye shape narrowed by this fraction of baseline = score 1
    minUsableEyeProb: 0.4, // eyes the model reads below this at baseline are ignored
    closedScore: 0.5, // score at or above this = eyes closed
    openScore: 0.3, // score below this = eyes open again
    maxClosedMs: 1500,
  },
  mouth: {
    openDelta: 0.25, // MAR above baseline + delta = open
    closedDelta: 0.1,
    minOpenMs: 150,
  },
  distance: {
    maxStartWidth: 0.45,
    minScale: 1.35, // near face width / far face width
    minSamples: 6, // frames averaged at each distance
    // inner-feature / jaw ratio must grow by this factor when coming closer.
    // null = measure and report only (default until tuned on real cameras)
    minPerspectiveGain: null,
    returnScale: 1.2,
    frontalProxy: 0.08,
  },

  // movements that don't belong to the current challenge fail the attempt
  unexpected: {
    yawProxy: 0.12,
    pitchProxy: 0.1,
    pitchProxyDuringTurn: 0.14,
    marDelta: 0.3,
  },

  // landmark signals are median-filtered over this many frames to reject jitter
  smoothingFrames: 3,

  circle: {
    // head offset that counts as "pointing" in a direction (1.0 = this far)
    yawScale: 0.14, // nose shift across the face, in face widths
    pitchScale: 0.07, // nose shift up/down, in eye widths
    minRadius: 1.0,
    maxCircleMs: 8500, // time to go once round
    // flat-surface test: this many of the 8 directions must show real 3D depth
    minPlanarResidual: 0.07,
    minParallaxSectors: 3,
  },

  // ---- cross checks ----
  parallax: {
    minCorrelation: 0.6, // |corr(pose yaw, landmark nose offset)| across turns
    minSamples: 8,
  },
  // Same-person check in the browser. OFF: face matching is done on the server
  // from the recorded video. It needs a face-embedding model supplying
  // obs.embedding, and none is bundled, so it stays off.
  identity: {
    enabled: false,
    minSimilarity: 0.5, // cosine similarity between embeddings; calibrate for your model
    frontalProxy: 0.1,
  },
};

export function mergeConfig(overrides = {}) {
  const out = structuredCloneSafe(DEFAULT_CONFIG);
  for (const [k, v] of Object.entries(overrides)) {
    if (v && typeof v === "object" && !Array.isArray(v) && typeof out[k] === "object") {
      out[k] = { ...out[k], ...v };
    } else {
      out[k] = v;
    }
  }
  return out;
}

function structuredCloneSafe(o) {
  return JSON.parse(JSON.stringify(o));
}
