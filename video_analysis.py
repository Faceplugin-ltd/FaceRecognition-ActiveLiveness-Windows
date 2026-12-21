"""Server-side analysis of a recorded active-liveness video.

The browser runs the check and records it. Nothing it reports is trusted: this module
re-derives the answer from the video itself, with the native SDKs, in the order the
checks are cheapest and most decisive.

    1. Passive liveness on frame 0. A photo, a screen or a replay is rejected here,
       before any of the more expensive work.
    2. Track the face across every frame. One face, one track, from start to finish.
    3. Check the movement in the video is the scenario the server issued: the head
       circle's start point and direction, the turns, the blink.

Each step uses the SDK calls the product already ships:

    passive liveness   sdk.liveness(frame)                 -> real / spoof
    tracking           sdk video worker                    -> per-frame pose and box
    blink              eye openness inside the blink step's window

Tracking uses the video worker. That pass is detection, landmarks and head pose.
Attributes, including the eyes, stay off for the whole clip. A blink is decided
from its own window only: the last 15% of frames after a head circle, or, in classic
mode, the blink step's equal share of the video (step 2 of 4 -> 25%-50%). The eye
model reads it when the tracker can run it, otherwise face_attribute on that window.

Everything is injected (``liveness_fn``, ``detect_fn``, ``tracker``) so the logic can be
tested without the native libraries loaded.

A note on pose conventions
--------------------------
Head direction comes from the SDK's ``facePose`` (yaw, pitch in degrees) relative to the
subject's own neutral pose, measured from the first still frames. Sectors follow the
browser's convention so both halves agree:

    right = 0, down = 2, left = 4, up = 6, counted clockwise on screen

``YAW_SIGN`` and ``PITCH_SIGN`` map the SDK's signs onto that convention. This SDK's
head-pose yaw is negative for a turn to the subject's right, which is screen-right on
the mirrored preview, so yaw is negated. Pitch is positive looking up, so it is
negated too. One wrong sign mirrors the circle: the shape is right and clockwise is
reported as anticlockwise.
"""

from __future__ import annotations

import base64
import math
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------- tuning

# Video
MAX_FRAMES = 900                 # a 30 s check at 30 fps; refuse anything longer
MIN_FRAMES = 12
JPEG_QUALITY = 85
MIN_FPS, MAX_FPS, DEFAULT_FPS = 1.0, 120.0, 30.0
# Frames are analysed at no more than this rate. The demo records at 10 fps, but a
# caller sending 30 fps must not cost the server three times the work for a head
# movement that is just as visible at 10. Each frame costs a tracker pass, so this is
# what keeps a 13 s check inside its time budget whatever arrives.
ANALYSIS_FPS = 10.0

# Pose -> sector
# Sectors follow the mirrored preview, where the subject's right is screen-right.
# This SDK's head-pose yaw comes out negative for that turn (its own five-point
# landmarks say the opposite), so yaw is negated. Pitch is positive looking up
# while screen y grows downward, so pitch is negated. One wrong sign mirrors the
# circle: 8/8 sectors visited, clockwise reported as anticlockwise.
YAW_SIGN = -1.0
PITCH_SIGN = -1.0
NEUTRAL_FRAMES = 6               # frames averaged for the subject's neutral pose
MIN_YAW_DEG = 12.0               # how far the head must point to count as "pointing"
MIN_PITCH_DEG = 8.0

# Head circle
CIRCLE_MIN_SECTORS = 6           # of 8; a real circle rarely hits every sector cleanly
CIRCLE_START_TOLERANCE = 1       # sectors either side of the issued start point
CIRCLE_MIN_CONSISTENCY = 0.75    # fraction of sector changes going the issued way

# Turns and tilts (classic mode)
TURN_MIN_DEG = 15.0
LOOK_MIN_DEG = 10.0

# Blink. In circle mode the head circle is the long part and the blink is at the end,
# so eye openness is measured on the last fraction of frames and nowhere earlier. In
# classic mode the blink can be any step, so it gets that step's share of the video.
EYE_TAIL_FRACTION = 0.15
BLINK_MAX_DETECTS = 24           # cap the attribute calls spent looking for a blink
# A blink at 10 fps lasts ~9 frames (the recorded one held 863 ms); sampling at least
# this often cannot step over one.
BLINK_MAX_STRIDE = 3
TRACKER_DRAIN_S = 1.5            # longest wait for the tracker's queue to empty
BLINK_CLOSED_BELOW = 0.5         # "Open · 35%" -> 0.35; below this counts as closed

# Continuity
MAX_LOST_FRACTION = 0.35         # fraction of frames allowed with no face
MAX_BOX_JUMP = 0.6               # centre jump between frames, in face widths
MAX_SCALE_JUMP = 1.6             # size ratio between frames

LIVE_LABELS = {"real", "live", "genuine"}


class VideoError(Exception):
    """The video could not be read or is unusable."""


@dataclass
class Observation:
    """What the tracker saw in one frame."""

    index: int
    t_ms: float
    track_id: int | None = None
    yaw: float | None = None
    pitch: float | None = None
    roll: float | None = None
    box: dict | None = None
    eyes_open: float | None = None

    @property
    def has_face(self) -> bool:
        return self.track_id is not None and self.yaw is not None


@dataclass
class Analysis:
    """The verdict, and enough detail to see why."""

    passed: bool = False
    reasons: list[str] = field(default_factory=list)
    frames: int = 0
    tracked: int = 0
    passive: dict | None = None
    steps: list[dict] = field(default_factory=list)
    timings: dict = field(default_factory=dict)      # milliseconds per phase

    def fail(self, reason: str) -> "Analysis":
        if reason not in self.reasons:
            self.reasons.append(reason)
        self.passed = False
        return self

    def as_dict(self) -> dict:
        return {
            "passed": self.passed,
            "reason": self.reasons[0] if self.reasons else None,
            "reasons": list(self.reasons),
            "frames": self.frames,
            "tracked": self.tracked,
            "passive": self.passive,
            "steps": self.steps,
            "timings": self.timings,
        }


# ---------------------------------------------------------------- video


def read_frames(path: str | Path, max_frames: int = MAX_FRAMES) -> list[tuple[int, float, object]]:
    """Decode the video into (index, milliseconds, BGR image).

    Browser recordings carry no duration or seek index, so frames are read in order and
    timed from the reported frame rate rather than by seeking.
    """
    import cv2

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise VideoError("the video could not be opened")
    try:
        # Browser recordings carry no duration or seek index, and OpenCV's reported
        # frame rate for them is often meaningless (this SDK's own demo recordings come
        # back as 1000 fps). Prefer each frame's presentation timestamp, which the
        # container does carry, and fall back to a plausible rate only if those are
        # missing or go backwards.
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not (fps and fps == fps and MIN_FPS <= fps <= MAX_FPS):
            fps = DEFAULT_FPS
        step_ms = 1000.0 / fps

        # Keep at most ANALYSIS_FPS frames a second. Decoding is cheap next to the
        # tracker pass each kept frame costs, so frames are read in order and dropped
        # here rather than seeked past.
        keep_every = max(1, int(round(fps / ANALYSIS_FPS))) if fps > ANALYSIS_FPS else 1
        frames, stamps, read = [], [], 0
        while len(frames) < max_frames:
            ok, image = capture.read()
            if not ok:
                break
            if read % keep_every == 0:
                stamps.append(capture.get(cv2.CAP_PROP_POS_MSEC))
                frames.append([len(frames), 0.0, image])
            read += 1
    finally:
        capture.release()

    usable = (
        len(stamps) == len(frames)
        and all(isinstance(s, float) and s == s for s in stamps)
        and stamps[-1] > 0
        and all(b >= a for a, b in zip(stamps, stamps[1:]))
    )
    # The fallback spacing is the source interval times however many were dropped.
    kept_step_ms = step_ms * keep_every
    for i, frame in enumerate(frames):
        frame[1] = stamps[i] if usable else i * kept_step_ms
    frames = [tuple(f) for f in frames]
    if len(frames) < MIN_FRAMES:
        raise VideoError(f"the video has too few frames ({len(frames)})")
    return frames


def to_jpeg_b64(image, quality: int = JPEG_QUALITY) -> str:
    """One decoded frame as base64 JPEG, which is what the SDK calls take."""
    import cv2

    ok, buf = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise VideoError("a frame could not be encoded")
    return base64.b64encode(buf.tobytes()).decode("ascii")


# ---------------------------------------------------------------- pose helpers


def sector_of(yaw_delta: float, pitch_delta: float) -> int | None:
    """Which of the 8 directions the head points, or None if it is near neutral.

    Mirrors the browser: right = 0, down = 2, left = 4, up = 6, clockwise on screen.
    """
    x = YAW_SIGN * yaw_delta / MIN_YAW_DEG
    y = PITCH_SIGN * pitch_delta / MIN_PITCH_DEG
    if math.hypot(x, y) < 1.0:
        return None
    angle = math.degrees(math.atan2(y, x)) % 360.0
    return int(round(angle / 45.0)) % 8


def neutral_pose(observations: list[Observation]) -> tuple[float, float]:
    """The subject's own neutral pose, from the first frames in which they are tracked."""
    usable = [o for o in observations if o.has_face][:NEUTRAL_FRAMES]
    if not usable:
        return 0.0, 0.0
    return (
        sum(o.yaw for o in usable) / len(usable),
        sum(o.pitch for o in usable) / len(usable),
    )


def sector_path(observations: list[Observation]) -> list[tuple[int, int]]:
    """The sectors the head visited, in order, as (frame index, sector).

    Repeats are collapsed, so a head resting in one direction appears once.
    """
    base_yaw, base_pitch = neutral_pose(observations)
    path: list[tuple[int, int]] = []
    for o in observations:
        if not o.has_face:
            continue
        s = sector_of(o.yaw - base_yaw, o.pitch - base_pitch)
        if s is None:
            continue
        if not path or path[-1][1] != s:
            path.append((o.index, s))
    return path


def _step_between(a: int, b: int) -> int:
    """Signed sector distance, +1..+4 clockwise / -1..-3 anticlockwise."""
    d = (b - a) % 8
    return d - 8 if d > 4 else d


# ---------------------------------------------------------------- scenario checks


def check_circle(observations: list[Observation], start: str, direction: str) -> dict:
    """Did the head go round, from the issued start point, the issued way?"""
    sector_of_start = {"right": 0, "down": 2, "left": 4, "up": 6}
    want_start = sector_of_start.get(start)
    path = sector_path(observations)
    result = {
        "type": "circle",
        "expected": {"start": start, "direction": direction},
        "sectors_visited": sorted({s for _, s in path}),
        "path": [s for _, s in path],
        "passed": False,
    }
    if len(path) < 3:
        result["reason"] = "no_circle"
        return result

    # Started where it was told to.
    first = path[0][1]
    if want_start is not None and abs(_step_between(want_start, first)) > CIRCLE_START_TOLERANCE:
        result["reason"] = "circle_start_mismatch"
        result["actual_start"] = first
        return result

    # Went round, mostly one way.
    steps = [_step_between(a, b) for (_, a), (_, b) in zip(path, path[1:])]
    forward = [s for s in steps if s > 0]
    backward = [s for s in steps if s < 0]
    clockwise = len(forward) >= len(backward)
    consistency = max(len(forward), len(backward)) / max(1, len(steps))
    result["actual_direction"] = "cw" if clockwise else "ccw"
    result["consistency"] = round(consistency, 3)
    if consistency < CIRCLE_MIN_CONSISTENCY:
        result["reason"] = "circle_not_a_circle"
        return result
    if direction in ("cw", "ccw") and result["actual_direction"] != direction:
        result["reason"] = "circle_direction_mismatch"
        return result

    # Covered enough of the ring.
    if len(result["sectors_visited"]) < CIRCLE_MIN_SECTORS:
        result["reason"] = "circle_incomplete"
        return result

    # The frame at which the ring was completed. Whatever follows a challenge is
    # searched from here, not from the last time the head happened to point somewhere:
    # a head drifting after the circle would otherwise push that mark past the blink.
    seen: set[int] = set()
    for frame_index, sector in path:
        seen.add(sector)
        if len(seen) >= CIRCLE_MIN_SECTORS:
            result["end_frame"] = frame_index
            break

    result["passed"] = True
    return result


def check_turn(observations: list[Observation], which: str) -> dict:
    """turnLeft / turnRight: the head yawed far enough, the right way."""
    base_yaw, _ = neutral_pose(observations)
    deltas = [YAW_SIGN * (o.yaw - base_yaw) for o in observations if o.has_face]
    result = {"type": which, "passed": False}
    if not deltas:
        result["reason"] = "face_lost"
        return result
    # Screen-left is negative x in the browser's convention.
    peak = min(deltas) if which == "turnLeft" else max(deltas)
    result["peak_deg"] = round(peak, 1)
    if abs(peak) < TURN_MIN_DEG or (peak > 0) != (which == "turnRight"):
        result["reason"] = "wrong_direction"
        return result
    result["passed"] = True
    return result


def check_look(observations: list[Observation], which: str) -> dict:
    """lookUp / lookDown: the head pitched far enough, the right way."""
    _, base_pitch = neutral_pose(observations)
    deltas = [PITCH_SIGN * (o.pitch - base_pitch) for o in observations if o.has_face]
    result = {"type": which, "passed": False}
    if not deltas:
        result["reason"] = "face_lost"
        return result
    # Down is positive y, matching the sector convention.
    peak = max(deltas) if which == "lookDown" else min(deltas)
    result["peak_deg"] = round(peak, 1)
    if abs(peak) < LOOK_MIN_DEG or (peak > 0) != (which == "lookDown"):
        result["reason"] = "wrong_direction"
        return result
    result["passed"] = True
    return result


def eye_openness(face: dict) -> float | None:
    """Eye openness 0..1 from a detect() face, averaging both eyes.

    The SDK reports each eye as a label and a confidence, e.g.
    ``{"value": "Open · 100%", "confidence": 1.0}`` or
    ``{"value": "Closed · 11%", "confidence": 0.11}``.

    The confidence *is* the openness, and the word in front of it is a label the SDK
    derives from the same number — an eye at 11% is reported as "Closed · 11%", not as
    "11% sure it is closed". Reading the confidence as certainty-in-the-label and
    inverting it for "Closed" turns a shut eye (0.11) into 0.89, which is how a real
    blink went unnoticed.
    """
    attrs = (face or {}).get("attributes") or {}
    scores = []
    for key in ("EyesLeft", "EyesRight"):
        item = attrs.get(key)
        if not isinstance(item, dict):
            continue
        confidence = item.get("confidence")
        if isinstance(confidence, (int, float)):
            scores.append(max(0.0, min(1.0, float(confidence))))
    return sum(scores) / len(scores) if scores else None


def eye_tail_start(frame_count: int) -> int:
    """Index of the first frame in the blink window, the last 15% of the video."""
    if frame_count <= 0:
        return 0
    tail = max(1, int(round(frame_count * EYE_TAIL_FRACTION)))
    return frame_count - tail


def step_window(frame_count: int, step_index: int, step_count: int) -> tuple[int, int]:
    """Frames [start, end) of one step when the steps share the video equally.

    Step 2 of 4 is 25%-50% of the frames, step 3 of 4 is 50%-75%.
    """
    if frame_count <= 0 or step_count <= 0:
        return 0, max(0, frame_count)
    k = max(0, min(int(step_index), step_count - 1))
    start = (frame_count * k) // step_count
    end = frame_count if k == step_count - 1 else (frame_count * (k + 1)) // step_count
    return start, max(end, min(frame_count, start + 1))


def check_blink(
    frames, detect_fn, start_index: int = 0, observations=None, end_index: int | None = None
) -> dict:
    """Did the eyes close and open again inside the blink window?

    Without ``end_index`` the window is the last 15% of the video, starting no earlier
    than the issued cursor (circle mode). With it, the window is exactly
    [start_index, end_index) (classic mode). Eye openness recorded for those frames is
    used when the tracker supplied it. Otherwise face_attribute is sampled on the same
    window only.
    """
    import json

    if end_index is None:
        start_index = max(int(start_index or 0), eye_tail_start(len(frames)))
        end_index = len(frames)
    else:
        start_index = max(0, int(start_index or 0))
        end_index = min(len(frames), int(end_index))
    result = {
        "type": "blink",
        "passed": False,
        "window": [start_index, end_index],
        "samples": [],
    }
    tracked = [
        o for o in (observations or [])
        if start_index <= o.index < end_index and isinstance(o.eyes_open, (int, float))
    ]
    if tracked:
        seen_open = False
        for observation in tracked:
            openness = max(0.0, min(1.0, float(observation.eyes_open)))
            result["samples"].append({"frame": observation.index, "open": round(openness, 2)})
            if openness >= BLINK_CLOSED_BELOW:
                seen_open = True
            elif seen_open:
                result["passed"] = True
                result["closed_at_frame"] = observation.index
                return result
        result["reason"] = "no_blink"
        return result

    candidates = [f for f in frames if start_index <= f[0] < end_index]
    if not candidates:
        result["reason"] = "no_blink"
        return result
    stride = max(1, min(BLINK_MAX_STRIDE, len(candidates) // BLINK_MAX_DETECTS))
    seen_open = False
    for index, _t_ms, image in candidates[::stride]:
        try:
            payload = json.loads(detect_fn(to_jpeg_b64(image)) or "{}")
        except Exception:  # noqa: BLE001
            continue
        faces = payload.get("data") or []
        if not faces:
            continue
        openness = eye_openness(faces[0])
        if openness is None:
            continue
        result["samples"].append({"frame": index, "open": round(openness, 2)})
        if openness >= BLINK_CLOSED_BELOW:
            seen_open = True
        elif seen_open:
            # Open, then closed: that is the blink.
            result["passed"] = True
            result["closed_at_frame"] = index
            return result
    result["reason"] = "no_blink"
    return result


# ---------------------------------------------------------------- the analyser


class VideoAnalyzer:
    """Checks a recorded video against the session the server issued.

    ``liveness_fn(base64_jpeg) -> json``   passive liveness
    ``detect_fn(base64_jpeg)   -> json``   face attributes, used for the blink
    ``tracker``                            object with the sdk vw_* calls
    """

    def __init__(self, liveness_fn=None, detect_fn=None, tracker=None):
        self._liveness = liveness_fn
        self._detect = detect_fn
        self._tracker = tracker

    # -- step 1: is this a real person at all? --------------------------------

    def passive_liveness(self, image) -> dict:
        """Passive liveness on one frame. The cheapest way to reject a photo."""
        import json

        if self._liveness is None:
            return {"ok": False, "error": "liveness_unavailable"}
        try:
            payload = json.loads(self._liveness(to_jpeg_b64(image)) or "{}")
        except Exception as ex:  # noqa: BLE001
            return {"ok": False, "error": str(ex)}
        data = payload.get("data")
        if isinstance(data, list):
            data = data[0] if data else None
        if not isinstance(data, dict):
            return {"ok": False, "error": str(payload.get("message") or "no face")}
        verdict = str(data.get("liveness") or data.get("result") or "").strip().lower()
        score = data.get("liveness_score", data.get("score"))
        return {
            "ok": True,
            "live": verdict in LIVE_LABELS if verdict else None,
            "verdict": verdict or None,
            "score": score,
        }

    # -- step 2: follow the face ----------------------------------------------

    def track_with_attributes(self, frames) -> list[Observation]:
        """Follow the face with one attribute/detect call per frame.

        Used when the VideoWorker cannot start (current ``far.fpk`` has no
        ``fp_video_worker.xml``) and as a fallback when it starts but returns no
        tracks. A single synthetic ``track_id`` of 1 is used whenever a face is
        present; continuity still catches a cut by box jump / scale jump.
        """
        import json

        if self._detect is None:
            raise VideoError("tracker_unavailable")
        observations: list[Observation] = []
        for index, t_ms, image in frames:
            observation = Observation(index=index, t_ms=t_ms)
            try:
                payload = json.loads(self._detect(to_jpeg_b64(image)) or "{}")
            except Exception:  # noqa: BLE001
                observations.append(observation)
                continue
            faces = payload.get("data") or []
            if not faces or not isinstance(faces[0], dict):
                observations.append(observation)
                continue
            face = faces[0]
            pose = face.get("facePose") or {}
            yaw, pitch = pose.get("yaw"), pose.get("pitch")
            if yaw is None or pitch is None:
                observations.append(observation)
                continue
            observation.track_id = 1
            observation.yaw = yaw
            observation.pitch = pitch
            observation.roll = pose.get("roll")
            observation.box = face.get("faceRegion")
            observations.append(observation)
        return observations

    def track_with_videoworker(self, frames, eyes: bool = False) -> list[Observation]:
        """Push every frame through the VideoWorker and collect the pose it reports.

        The worker is asynchronous: results arrive several frames behind whatever is
        being pushed. Each tracking event carries the ``frame_id`` it belongs to,
        counted in submission order. After the last frame the queue is drained,
        otherwise the tail of every video would look like a lost face.
        """
        import json
        import time

        if self._tracker is None:
            raise VideoError("tracker_unavailable")
        observations = [Observation(index=i, t_ms=t) for i, t, _ in frames]
        by_frame_id = {o.index: o for o in observations}

        def absorb(payload: str) -> int:
            taken = 0
            for event in json.loads(payload or "{}").get("data") or []:
                if event.get("event") != "tracking":
                    continue
                taken += 1
                faces = event.get("faces") or []
                observation = by_frame_id.get(event.get("frame_id"))
                if observation is None or not faces:
                    continue
                face = faces[0]
                pose = face.get("facePose") or {}
                observation.track_id = face.get("track_id")
                observation.yaw = pose.get("yaw")
                observation.pitch = pose.get("pitch")
                observation.roll = pose.get("roll")
                observation.box = face.get("faceRegion")
                openness = face.get("eyesOpen")
                if isinstance(openness, (int, float)):
                    observation.eyes_open = float(openness)
            return taken

        import inspect

        session = self._tracker.tracker_session
        kwargs = {"eyes": True} if eyes and "eyes" in inspect.signature(session).parameters else {}
        with session(**kwargs):
            for _index, _t_ms, image in frames:
                self._tracker.vw_add_frame(to_jpeg_b64(image))
                absorb(self._tracker.vw_poll_events())
            deadline = time.monotonic() + TRACKER_DRAIN_S
            while time.monotonic() < deadline:
                if all(o.track_id is not None for o in observations):
                    break
                if not absorb(self._tracker.vw_poll_events()):
                    time.sleep(0.02)
        return observations

    def track(self, frames, eyes: bool = False) -> list[Observation]:
        """Follow the face with the video worker. Attributes are the fallback."""
        if self._detect is None and self._tracker is None:
            raise VideoError("tracker_unavailable")

        if self._tracker is not None:
            try:
                worker = self.track_with_videoworker(frames, eyes=eyes)
            except Exception as ex:  # noqa: BLE001
                if self._detect is None:
                    raise VideoError(f"tracking_failed: {ex}") from ex
            else:
                if any(o.has_face for o in worker) or self._detect is None:
                    return worker

        return self.track_with_attributes(frames)

    def _measure_eyes(self, frames, observations, start: int, end: int) -> None:
        """Eye openness for frames [start, end). Other frames are left alone."""
        if self._tracker is None or not frames or not observations or end <= start:
            return
        # The worker numbers frames from 0 in submission order, so the window is reindexed.
        window = [(n, frames[i][1], frames[i][2]) for n, i in enumerate(range(start, end))]
        try:
            measured = self.track_with_videoworker(window, eyes=True)
        except Exception:  # noqa: BLE001
            return
        for local, observation in zip(measured, observations[start:end]):
            if isinstance(local.eyes_open, (int, float)):
                observation.eyes_open = local.eyes_open

    # -- step 3: one face, no splices ------------------------------------------

    def check_continuity(self, observations: list[Observation]) -> list[str]:
        tracked = [o for o in observations if o.has_face]
        problems: list[str] = []
        if not tracked:
            return ["no_face_in_video"]
        if len(tracked) / len(observations) < (1.0 - MAX_LOST_FRACTION):
            problems.append("face_lost")
        if len({o.track_id for o in tracked}) > 1:
            problems.append("face_changed")
        previous = None
        for o in tracked:
            box = o.box or {}
            try:
                w = float(box["width"])
                cx, cy = float(box["x"]) + w / 2, float(box["y"]) + float(box["height"]) / 2
            except (KeyError, TypeError, ValueError):
                previous = None
                continue
            if previous and w > 0:
                pw, pcx, pcy = previous
                if math.hypot(cx - pcx, cy - pcy) > MAX_BOX_JUMP * max(w, pw):
                    problems.append("discontinuity")
                    break
                ratio = w / pw if pw else 1.0
                if ratio > MAX_SCALE_JUMP or ratio < 1.0 / MAX_SCALE_JUMP:
                    problems.append("discontinuity")
                    break
            previous = (w, cx, cy)
        return problems

    # -- step 4: is it the scenario we asked for? ------------------------------

    def check_scenario(self, frames, observations, plan, step_params) -> list[dict]:
        """Run each challenge in the issued plan against the video, in order."""
        results = []
        cursor = 0
        classic = "circle" not in plan
        for step_index, (step_type, params) in enumerate(zip(plan, step_params)):
            if step_type == "circle":
                outcome = check_circle(
                    observations, params.get("start"), params.get("dir")
                )
                cursor = outcome.get("end_frame", cursor)
            elif step_type in ("turnLeft", "turnRight"):
                outcome = check_turn(observations, step_type)
            elif step_type in ("lookUp", "lookDown"):
                outcome = check_look(observations, step_type)
            elif step_type == "blink" and classic:
                start, end = step_window(len(frames), step_index, len(plan))
                self._measure_eyes(frames, observations, start, end)
                outcome = check_blink(
                    frames, self._detect, start_index=start, observations=observations, end_index=end
                )
            elif step_type == "blink":
                start = max(cursor, eye_tail_start(len(frames)))
                self._measure_eyes(frames, observations, start, len(frames))
                outcome = check_blink(frames, self._detect, start_index=cursor, observations=observations)
            else:
                outcome = {"type": step_type, "passed": True, "note": "not checked"}
            results.append(outcome)
        return results

    # -- the whole thing -------------------------------------------------------

    def analyse(self, video_path: str | Path, plan: list[str], step_params: list[dict]) -> dict:
        """Decide whether this video really is the check that was asked for."""
        import time

        analysis = Analysis()
        clock = time.perf_counter
        started = clock()
        mark = started

        def lap(name: str) -> None:
            nonlocal mark
            now = clock()
            analysis.timings[name] = round((now - mark) * 1000)
            mark = now

        try:
            frames = read_frames(video_path)
        except VideoError as ex:
            return analysis.fail(str(ex)).as_dict()
        analysis.frames = len(frames)
        lap("decode")

        # 1. Passive liveness on frame 0, before anything expensive.
        analysis.passive = self.passive_liveness(frames[0][2])
        lap("passive")
        if not analysis.passive.get("ok"):
            return analysis.fail(analysis.passive.get("error") or "liveness_failed").as_dict()
        if analysis.passive.get("live") is False:
            return analysis.fail("spoof_detected").as_dict()

        # 2. Follow the face across the video. Pose only: no attributes, no eyes.
        try:
            observations = self.track(frames, eyes=False)
        except VideoError as ex:
            return analysis.fail(str(ex)).as_dict()
        except Exception as ex:  # noqa: BLE001
            return analysis.fail(f"tracking_failed: {ex}").as_dict()
        analysis.tracked = sum(1 for o in observations if o.has_face)
        lap("track")

        # 3. One face, start to finish.
        for problem in self.check_continuity(observations):
            analysis.fail(problem)
        if analysis.reasons:
            analysis.timings["total"] = round((clock() - started) * 1000)
            return analysis.as_dict()

        # 4. The movement must be the scenario the server issued.
        analysis.steps = self.check_scenario(frames, observations, plan, step_params)
        lap("scenario")
        for outcome in analysis.steps:
            if not outcome.get("passed"):
                analysis.fail(outcome.get("reason") or f"{outcome.get('type')}_failed")

        analysis.passed = not analysis.reasons
        analysis.timings["total"] = round((clock() - started) * 1000)
        return analysis.as_dict()
