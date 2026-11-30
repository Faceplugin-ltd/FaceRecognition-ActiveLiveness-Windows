// Liveness session engine. Pure logic: feed it one observation per frame and it
// tells you what to show and which models it needs for the next frame.
//
// Observation shape (produced by detector.js):
// {
//   t: number (ms), frameW, frameH,
//   faceCount: number,
//   landmarks: flat array of 136 numbers | null   (first face, raw frame pixels)
//   yaw, pitch, roll: number | null                (pose model, degrees)
//   eyesClosed: [bool, bool] | null                (eye model)
//   embedding: number[] | null                     (feature model, when requested)
//   embeddingSupported: boolean
// }

import { mergeConfig } from "./config.js";
import { faceMetrics, median, pearson, cosineSimilarity } from "./geometry.js";
import { createChallenge, CHALLENGE_LABELS } from "./challenges.js";

const MANDATORY = ["turnLeft", "turnRight", "blink"];

export const FAILURE_MESSAGES = {
  timeout: "You ran out of time on a step.",
  no_reaction: "We didn't see you follow the instruction.",
  reaction_too_fast: "The movement started before the instruction appeared.",
  reaction_too_slow: "The movement came too late after the instruction.",
  wrong_direction: "You moved in the wrong direction.",
  face_lost: "Your face left the frame.",
  multiple_faces: "More than one face was in the frame.",
  discontinuity: "The video jumped unexpectedly.",
  flat_surface: "The face did not look three-dimensional.",
  pose_inconsistent: "Head movement did not look natural.",
  identity_mismatch: "The face changed during the check.",
  unexpected_movement: "We saw a different movement than the one requested.",
  too_slow: "The check took too long. Try to move a little faster.",
  identity_unverified: "We couldn't get a clear final look at your face.",
  eyes_closed_too_long: "Your eyes stayed closed for too long.",
  blink_too_short: "The blink was not detected properly.",
  no_blink: "We didn't see a blink. Try blinking slowly.",
};

function shuffle(arr, rng) {
  const a = [...arr];
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(rng() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

export function buildPlan(cfg, rng) {
  if (cfg.mode === "circle") {
    const pool = cfg.quickPool && cfg.quickPool.length ? cfg.quickPool : ["blink"];
    return ["circle", pool[Math.floor(rng() * pool.length) % pool.length]];
  }
  const extras = shuffle(cfg.extraPool, rng).slice(0, cfg.extraChallenges);
  return shuffle([...MANDATORY, ...extras], rng);
}

export class LivenessSession {
  // `plan` and `stepParams` normally come from the server, which owns every random
  // choice in the check (see liveness_session.py). Omitting them falls back to
  // generating them locally, which is what the simulator and the tests do.
  constructor({ config = {}, rng = Math.random, plan = null, stepParams = null } = {}) {
    this.cfg = mergeConfig(config);
    this.rng = rng;
    this.plan = plan || buildPlan(this.cfg, rng);
    this.stepParams = Array.isArray(stepParams) ? stepParams : [];
    this.phase = "calibrating"; // calibrating | running | between | retry | finalizing | passed | failed
    this.index = 0;
    this.current = null;
    this.phaseUntil = 0;
    this.stepStartedAt = 0;
    this.failures = [];
    this.steps = this.plan.map((type) => ({ type, status: "pending", attempts: 0, metrics: null }));
    this.turnSamples = [];
    this.poseSigns = {};
    this.calib = [];
    this.calibSince = null;
    this.baseline = null;
    this.events = [];
    this.hint = null;
    this.lostSince = null;
    this.multiSince = null;
    this.lastFace = null;
    this.jumpStrikes = 0;
    this.identity = {
      enabled: this.cfg.identity.enabled,
      available: true,
      baseline: null,
      scores: [],
      pending: true,
    };
    this.startedAt = null;
    this.finishedAt = null;
    this.reason = null;
    this.parallax = null;
    this.finalizingSince = null;
    this.timeline = [];
    this.lastT = 0;
  }

  // which models the detector must run on the next frame
  needs() {
    const n = { pose: false, eyes: false, embedding: false };
    if (this.phase === "calibrating") {
      n.pose = true;
      n.eyes = true;
    } else if (this.phase === "running" && this.current) {
      Object.assign(n, this.current.needs());
    }
    n.embedding =
      this.identity.enabled && this.identity.available && this.identity.pending && this.baseline !== null;
    return n;
  }

  drainEvents() {
    const e = this.events;
    this.events = [];
    return e;
  }

  emit(ev) {
    this.events.push(ev);
    if (ev.type === "capture") this.log(this.lastT, "capture", { label: ev.label });
  }

  // timeline of what happened when (same clock as the observations), saved
  // with the video so a backend can find the right frames
  log(t, event, data = {}) {
    this.timeline.push({ t: Math.round(t), event, ...data });
  }

  get done() {
    return this.phase === "passed" || this.phase === "failed";
  }

  update(obs) {
    if (this.done) return this.view();
    this.lastT = obs.t;
    if (this.startedAt === null) {
      this.startedAt = obs.t;
      this.log(obs.t, "session-start", { plan: this.plan });
    }
    this.hint = null;
    const cap = typeof this.cfg.maxSessionMs === "object" ? this.cfg.maxSessionMs[this.cfg.mode] : this.cfg.maxSessionMs;
    if (cap && obs.t - this.startedAt > cap) {
      this.failSession("too_slow", obs.t);
      return this.view();
    }

    if (obs.embeddingSupported === false) this.identity.available = false;

    const m = this.guard(obs);
    if (this.done) return this.view();

    switch (this.phase) {
      case "calibrating":
        if (m) this.calibrate(obs, m);
        break;
      case "between":
      case "retry":
        if (obs.t >= this.phaseUntil) this.startStep(obs.t);
        break;
      case "running":
        this.runStep(obs, m);
        break;
      case "finalizing":
        this.finalize(obs, m);
        break;
    }
    if (m && !this.done) this.checkIdentity(obs, m);
    return this.view();
  }

  // ---------------------------------------------------------------- guards
  guard(obs) {
    const g = this.cfg.guard;
    const t = obs.t;
    const active = this.phase === "running";

    if (!obs.faceCount || !obs.landmarks) {
      this.history = [];
      this.multiSince = null;
      if (this.lostSince === null) this.lostSince = t;
      this.hint = "We can't see your face";
      if (active && t - this.lostSince > g.maxLostMs) this.failAttempt("face_lost", t);
      if (this.phase === "calibrating") this.resetCalibration();
      return null;
    }
    this.lostSince = null;

    if (obs.faceCount > 1) {
      if (this.multiSince === null) this.multiSince = t;
      this.hint = "Only one person should be in the frame";
      if ((active || this.phase === "finalizing") && t - this.multiSince > g.maxMultiFaceMs) {
        this.failAttempt("multiple_faces", t);
      }
      if (this.phase === "calibrating") this.resetCalibration();
      return null;
    }
    this.multiSince = null;

    const m = this.smooth(faceMetrics(obs.landmarks, obs.frameW));

    // continuity: a spliced / swapped video shows up as a sudden jump
    if (this.lastFace && t - this.lastFace.t <= g.jumpMaxDtMs) {
      const dx = m.center[0] - this.lastFace.center[0];
      const dy = m.center[1] - this.lastFace.center[1];
      const jump = Math.hypot(dx, dy) / Math.max(m.jawWidth, this.lastFace.width);
      const scale = Math.max(m.jawWidth / this.lastFace.width, this.lastFace.width / m.jawWidth);
      if (jump > g.maxJumpFaceWidths || scale > g.maxScaleJump) {
        this.jumpStrikes += 1;
        if (this.jumpStrikes >= g.maxJumpStrikes && this.phase !== "calibrating") {
          this.failSession("discontinuity", t);
          return null;
        }
      }
    }
    this.lastFace = { t, center: m.center, width: m.jawWidth };

    // framing
    const maxW =
      this.current && this.current.type === "distance" && this.phase === "running"
        ? g.maxFaceWidthDistance
        : g.maxFaceWidth;
    const cx = m.center[0] / obs.frameW - 0.5;
    const cy = m.center[1] / obs.frameH - 0.5;
    let framing = null;
    if (m.widthNorm < g.minFaceWidth) framing = "Move a little closer";
    else if (m.widthNorm > maxW) framing = "Move back a little";
    else if (Math.hypot(cx, cy * (obs.frameH / obs.frameW)) > g.maxCenterOffset)
      framing = "Center your face in the circle";
    if (framing) {
      this.hint = framing;
      if (this.phase === "calibrating") this.resetCalibration();
      // the distance challenge legitimately moves the face; let it see these frames
      if (!(this.current && this.current.type === "distance" && this.phase === "running" && m.widthNorm >= g.minFaceWidth))
        return null;
    }
    return m;
  }

  // median filter over the last few frames for the slow geometric signals
  smooth(m) {
    const n = this.cfg.smoothingFrames;
    this.history = this.history || [];
    this.history.push(m);
    if (this.history.length > n) this.history.shift();
    if (this.history.length < 2) return m;
    const out = { ...m };
    for (const k of ["yawProxy", "pitchProxy", "perspRatio", "widthNorm", "mar"]) {
      out[k] = median(this.history.map((h) => h[k]));
    }
    return out;
  }

  // ---------------------------------------------------------------- calibration
  resetCalibration() {
    this.calib = [];
    this.calibSince = null;
  }

  calibrate(obs, m) {
    const c = this.cfg.calibration;
    const frontal =
      Math.abs(m.yawProxy) < c.maxYawProxy &&
      (obs.yaw == null || Math.abs(obs.yaw) < c.maxYawDeg) &&
      (obs.pitch == null || Math.abs(obs.pitch) < c.maxPitchDeg);
    // only reject when the model sees BOTH eyes closed (it is noisy on single eyes)
    const eyesOpen = !obs.eyesClosed || !(obs.eyesClosed[0] && obs.eyesClosed[1]);
    if (!frontal || !eyesOpen) {
      // skip short glitches; restart only if the problem lasts
      if (this.calibBadSince == null) this.calibBadSince = obs.t;
      if (obs.t - this.calibBadSince >= c.graceMs) {
        this.hint = !frontal
          ? Math.abs(m.yawProxy) >= c.maxYawProxy || (obs.yaw != null && Math.abs(obs.yaw) >= c.maxYawDeg)
            ? "Turn your face toward the camera"
            : "Keep your head level"
          : "Keep your eyes open";
        this.resetCalibration();
      }
      return;
    }
    this.calibBadSince = null;
    // the baseline must come from a still head, not one that is moving
    if (this.calib.length) {
      const ys = this.calib.map((c2) => c2.m.yawProxy).concat(m.yawProxy);
      const ps = this.calib.map((c2) => c2.m.pitchProxy).concat(m.pitchProxy);
      if (Math.max(...ys) - Math.min(...ys) > c.maxDrift || Math.max(...ps) - Math.min(...ps) > c.maxDrift) {
        this.hint = "Hold still";
        this.resetCalibration();
      }
    }
    if (this.calibSince === null) this.calibSince = obs.t;
    this.calib.push({ m, lm: obs.landmarks, yaw: obs.yaw, pitch: obs.pitch, eyeOpen: obs.eyeOpenProb || null });
    if (this.calib.length >= c.minFrames && obs.t - this.calibSince >= c.minDurationMs) {
      const pick = (f) => median(this.calib.map(f));
      const yaws = this.calib.map((s) => s.yaw).filter((v) => v != null);
      const pitches = this.calib.map((s) => s.pitch).filter((v) => v != null);
      this.baseline = {
        yawProxy: pick((s) => s.m.yawProxy),
        pitchProxy: pick((s) => s.m.pitchProxy),
        ear: pick((s) => s.m.ear),
        mar: pick((s) => s.m.mar),
        perspRatio: pick((s) => s.m.perspRatio),
        widthNorm: pick((s) => s.m.widthNorm),
        yaw: yaws.length ? median(yaws) : null,
        pitch: pitches.length ? median(pitches) : null,
        // per-eye "open" probability at rest; a blink is measured as a drop from this
        eyeOpen: (() => {
          const e = this.calib.map((c2) => c2.eyeOpen).filter(Boolean);
          return e.length ? [median(e.map((v) => v[0])), median(e.map((v) => v[1]))] : null;
        })(),
        // averaged frontal landmarks: reference for the planarity (flat surface) test
        lm: this.calib[0].lm.map((_, i) => this.calib.reduce((a, c) => a + c.lm[i], 0) / this.calib.length),
      };
      this.log(obs.t, "calibrated");
      this.emit({ type: "capture", label: "baseline" });
      this.identity.pending = true;
      this.startStep(obs.t);
    }
  }

  // ---------------------------------------------------------------- steps
  startStep(t) {
    const type = this.plan[this.index];
    this.current = createChallenge(type, this.cfg, this.rng, this.stepParams[this.index] || {});
    this.attemptId = (this.attemptId || 0) + 1;
    this.steps[this.index].status = "active";
    this.steps[this.index].attempts += 1;
    this.stepStartedAt = t;
    this.phase = "running";
    const extra = this.current.type === "circle" ? { start: this.current.start, direction: this.current.dir } : {};
    this.log(t, "step-start", { step: type, attempt: this.steps[this.index].attempts, ...extra });
  }

  runStep(obs, m) {
    const c = this.current;
    if (obs.t - this.stepStartedAt > this.cfg.challengeTimeoutMs) {
      this.failAttempt(c.type === "blink" && c.phase === "prompted" ? "no_blink" : "timeout", obs.t);
      return;
    }
    if (!m) return; // paused by a guard (hint already set)
    const ctx = { baseline: this.baseline, cfg: this.cfg, emit: (e) => this.emit(e) };
    const res = c.update(obs, m, ctx);
    if (c.hint) this.hint = c.hint;
    if (c.phase === "prompted" && !c.promptLogged) {
      c.promptLogged = true;
      this.log(c.promptAt, "prompt", { step: c.type });
    }
    if (res.status === "failed") {
      this.failAttempt(res.reason, obs.t, res.detail);
    } else if (res.status === "passed") {
      const step = this.steps[this.index];
      step.status = "passed";
      step.metrics = { ...c.metrics, durationMs: Math.round(obs.t - this.stepStartedAt) };
      this.log(obs.t, "step-passed", { step: c.type });
      if (c.samples) this.turnSamples.push(...c.samples);
      if (c.poseSign !== undefined && c.poseSign !== null) this.poseSigns[c.type] = c.poseSign;
      this.identity.pending = true;
      this.index += 1;
      this.current = null;
      if (this.index >= this.plan.length) {
        this.phase = "finalizing";
        this.finalizingSince = obs.t;
      } else {
        this.phase = "between";
        this.phaseUntil = obs.t + this.cfg.betweenStepsMs;
      }
    }
  }

  failAttempt(reason, t, detail) {
    const type = this.current ? this.current.type : this.plan[this.index];
    this.log(t, "attempt-failed", { step: type, reason });
    this.failures.push({
      type,
      reason,
      detail: detail || undefined,
      t,
      metrics: this.current ? { ...this.current.metrics } : undefined,
    });
    if (this.failures.length > this.cfg.maxFailedAttempts) {
      this.failSession(reason, t);
      return;
    }
    if (this.phase === "finalizing") {
      this.failSession(reason, t);
      return;
    }
    if (this.index < this.steps.length) this.steps[this.index].status = "retry";
    this.current = null;
    this.phase = "retry";
    this.phaseUntil = t + this.cfg.retryPauseMs;
    this.lastRetryReason = reason;
  }

  failSession(reason, t) {
    this.log(t, "session-failed", { reason });
    this.phase = "failed";
    this.reason = reason;
    this.finishedAt = t;
    this.current = null;
    if (this.index < this.steps.length && this.steps[this.index].status !== "passed") {
      this.steps[this.index].status = "failed";
    }
    this.emit({ type: "done", passed: false, reason });
  }

  // ---------------------------------------------------------------- identity
  checkIdentity(obs, m) {
    const id = this.identity;
    if (!id.enabled || !id.available || !id.pending || !this.baseline) return;
    if (!obs.embedding) return;
    if (Math.abs(m.yawProxy - this.baseline.yawProxy) > this.cfg.identity.frontalProxy) return;
    if (!id.baseline) {
      id.baseline = Array.from(obs.embedding);
    } else {
      const s = cosineSimilarity(id.baseline, obs.embedding);
      if (Number.isFinite(s)) {
        id.scores.push(+s.toFixed(4));
        if (s < this.cfg.identity.minSimilarity) {
          id.pending = false;
          this.failSession("identity_mismatch", obs.t);
          return;
        }
      }
    }
    id.pending = false;
  }

  // ---------------------------------------------------------------- final checks
  finalize(obs, m) {
    const id = this.identity;
    const waitingForIdentity = id.enabled && id.available && id.pending;
    if (!m || waitingForIdentity) {
      // need one clear, frontal final look (and its identity check) before passing
      if (obs.t - this.finalizingSince > 4000) {
        this.failSession(m ? "identity_unverified" : "face_lost", obs.t);
      } else {
        this.hint = this.hint || "Face the camera and hold still";
      }
      return;
    }

    // pose model vs landmark parallax must agree, and with the same sign for both turns
    const p = this.cfg.parallax;
    const s = this.turnSamples;
    if (s.length >= p.minSamples) {
      const corr = pearson(
        s.map((x) => x.yaw),
        s.map((x) => x.proxy)
      );
      const signs = Object.values(this.poseSigns);
      const consistent = signs.length < 2 || signs.every((v) => v === signs[0]);
      this.parallax = { correlation: +corr.toFixed(3), samples: s.length, consistent };
      if (Math.abs(corr) < p.minCorrelation || !consistent) {
        this.failSession("pose_inconsistent", obs.t);
        return;
      }
    } else {
      this.parallax = { correlation: null, samples: s.length, consistent: null };
    }

    this.phase = "passed";
    this.finishedAt = obs.t;
    this.log(obs.t, "session-passed");
    this.emit({ type: "capture", label: "final" });
    this.emit({ type: "done", passed: true });
  }

  // ---------------------------------------------------------------- output
  instruction() {
    switch (this.phase) {
      case "calibrating":
        return "Look at the camera and hold still";
      case "between":
        return "Great!";
      case "retry":
        return "Let's try that again";
      case "finalizing":
        return "Almost done - hold still";
      case "running":
        return this.current ? this.current.instruction() : "";
      case "passed":
        return "Liveness confirmed";
      default:
        return FAILURE_MESSAGES[this.reason] || "Liveness check failed";
    }
  }

  view() {
    const total = this.plan.length;
    const stepProgress = this.current ? this.current.progress : 0;
    return {
      phase: this.phase,
      instruction: this.instruction(),
      hint: this.hint,
      retryReason: this.phase === "retry" ? FAILURE_MESSAGES[this.lastRetryReason] : null,
      stepIndex: Math.min(this.index, total - 1),
      steps: this.steps.map((s) => ({ type: s.type, label: CHALLENGE_LABELS[s.type], status: s.status })),
      stepProgress: this.phase === "between" ? 1 : stepProgress,
      overallProgress: (this.index + (this.phase === "running" ? stepProgress : 0)) / total,
      current: this.current
        ? {
            id: this.attemptId,
            type: this.current.type,
            phase: this.current.phase,
            stage: this.current.stage || null,
            circle:
              this.current.type === "circle"
                ? {
                    start: this.current.start,
                    startIdx: this.current.startIdx,
                    dir: this.current.dir,
                    stage: this.current.stage,
                    lit: this.current.lit.slice(),
                    head: { ...this.current.head },
                  }
                : null,
          }
        : null,
    };
  }

  result() {
    return {
      passed: this.phase === "passed",
      reason: this.reason,
      startedAt: this.startedAt,
      finishedAt: this.finishedAt,
      plan: this.plan,
      steps: this.steps,
      failures: this.failures,
      baseline: this.baseline,
      parallax: this.parallax,
      identity: {
        checked: this.identity.enabled && this.identity.available,
        scores: this.identity.scores,
      },
      jumpStrikes: this.jumpStrikes,
      timeline: this.timeline,
    };
  }
}
