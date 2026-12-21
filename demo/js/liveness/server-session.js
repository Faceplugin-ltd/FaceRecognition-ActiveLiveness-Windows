// Talks to the server that owns the liveness session.
//
// The browser no longer decides what the check will be. It asks the server, runs
// exactly the challenge plan it is given, and sends the result back for the real
// verdict. Nothing decided in this file is trusted by the server; it is evidence.
//
// See liveness_session.py for the other half.

const API = (document.body.dataset.apiBase || "").replace(/\/+$/, "") || "/api/v1";

/** Deterministic PRNG (mulberry32), seeded by the server.
 *
 * Every parameter that matters is issued explicitly by the server, so this only
 * drives choices the server left open. Seeding it keeps a session reproducible when
 * replaying a saved recording against the same seed.
 */
export function seededRng(seed) {
  let a = (Number(seed) >>> 0) || 1;
  return function rng() {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

async function readJson(res) {
  let body = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  return body;
}

function envelopeError(body, fallback) {
  if (body && typeof body === "object") {
    if (typeof body.message === "string" && body.message) return body.message;
  }
  return fallback;
}

/** Ask the server to issue a session. Resolves to the issued plan and parameters. */
export async function requestSession(mode) {
  const res = await fetch(`${API}/liveness/session`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(mode ? { mode } : {}),
  });
  const body = await readJson(res);
  if (!res.ok || !body || body.success === false) {
    throw new Error(envelopeError(body, `Could not start a session (HTTP ${res.status})`));
  }
  const data = body.data ?? body;
  if (!data || !Array.isArray(data.plan) || !data.session_id) {
    throw new Error("The server returned a session we could not read.");
  }
  return data;
}

/** Submit the completed check. The server's answer is the verdict shown to the user.
 *
 * `recordingId` is the video that was just uploaded. With it, the server decides from
 * the video itself — passive liveness on the first frame, then tracking, then the
 * movement against the scenario it issued. When the server does not store recordings,
 * pass the recorded `video` instead: it goes with this request, the server runs the same
 * analysis and deletes it. The captures are sent as a fallback for a server with no
 * video to work from.
 */
export async function verifySession(session, result, captures, recordingId, video) {
  const url = `${API}/liveness/session/${encodeURIComponent(session.session_id)}/verify`;
  let init;
  if (!recordingId && video && video.blob && video.blob.size) {
    const form = new FormData();
    form.append("nonce", session.nonce);
    form.append("result", JSON.stringify(result));
    form.append("captures", JSON.stringify(captures || {}));
    form.append("video", video.blob, `liveness.${video.ext || "webm"}`);
    init = { method: "POST", body: form };
  } else {
    init = {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        nonce: session.nonce,
        result,
        captures: captures || {},
        recordingId: recordingId || null,
      }),
    };
  }
  const res = await fetch(url, init);
  const body = await readJson(res);
  if (!body || typeof body !== "object") {
    throw new Error(`The server did not answer (HTTP ${res.status}).`);
  }
  // A failed check is a normal 200 with passed:false. A rejected *session* (expired,
  // reused, bad nonce) is an error status and must be surfaced as such, because the
  // user has to start again rather than retry a step.
  if (!res.ok && body.success === false) {
    const err = new Error(envelopeError(body, `Session rejected (HTTP ${res.status})`));
    err.sessionRejected = true;
    throw err;
  }
  const data = body.data ?? body;
  if (!data || typeof data.passed !== "boolean") {
    throw new Error("The server returned a verdict we could not read.");
  }
  return data;
}

/** Human-readable text for the reasons the server can return. */
export const SERVER_REASONS = {
  plan_mismatch: "The check did not follow the steps the server asked for.",
  steps_mismatch: "The check did not follow the steps the server asked for.",
  circle_start_mismatch: "The head circle started in the wrong place.",
  circle_direction_mismatch: "The head circle went the wrong way.",
  reaction_too_fast: "The movement started before the instruction appeared.",
  reaction_too_slow: "The movement came too late after the instruction.",
  too_slow: "The check took too long.",
  client_failed: "The check did not pass.",
  spoof_detected: "The face did not look like a real person in front of the camera.",
  capture_no_face: "We could not find a face in the captured frames.",
  capture_unreadable: "A captured frame could not be read.",
  no_captures: "No frames were captured to check.",
  no_usable_capture: "None of the captured frames could be checked.",
  liveness_unavailable: "Liveness checking is not available on this server.",
  liveness_error: "The liveness check failed on the server.",
  // from the video analysis
  no_face_in_video: "We could not find a face in the recording.",
  face_changed: "The face in the recording changed during the check.",
  discontinuity: "The recording jumped unexpectedly.",
  no_circle: "We did not see the head circle in the recording.",
  circle_not_a_circle: "The head movement did not look like a circle.",
  circle_incomplete: "The head circle did not go all the way round.",
  wrong_direction: "The movement went the wrong way.",
  tracker_unavailable: "Face tracking is not available on this server.",
};
