"""Tests for the server-side video analysis.

The scenario checks are pure functions over a list of head poses, so they are tested
with synthetic pose sequences: no video file, no native SDK, and a genuine circle is
distinguishable from a wobble on the numbers alone.

    python -m pytest tests/ -q
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import video_analysis as va  # noqa: E402
from video_analysis import Observation, VideoAnalyzer  # noqa: E402


# ---------------------------------------------------------------- helpers


def pose_for_sector(sector: int, radius: float = 1.6) -> tuple[float, float]:
    """Yaw and pitch that put the head in the middle of ``sector``."""
    angle = math.radians(sector * 45.0)
    x, y = radius * math.cos(angle), radius * math.sin(angle)
    return (x * va.MIN_YAW_DEG / va.YAW_SIGN, y * va.MIN_PITCH_DEG / va.PITCH_SIGN)


def observations(poses, start_index: int = 0) -> list[Observation]:
    """Build a tracked sequence from (yaw, pitch) pairs, with a neutral lead-in."""
    out = []
    # neutral_pose() averages the first frames, so start facing forward.
    for i in range(va.NEUTRAL_FRAMES):
        out.append(Observation(index=i, t_ms=i * 70.0, track_id=1, yaw=0.0, pitch=0.0,
                               box={"x": 100, "y": 100, "width": 200, "height": 260}))
    for n, (yaw, pitch) in enumerate(poses, start=va.NEUTRAL_FRAMES):
        out.append(Observation(index=n, t_ms=n * 70.0, track_id=1, yaw=yaw, pitch=pitch,
                               box={"x": 100, "y": 100, "width": 200, "height": 260}))
    return out


def circle(start_sector: int, clockwise: bool, dwell: int = 3) -> list[tuple[float, float]]:
    """A full turn of the head around the ring, starting where told."""
    step = 1 if clockwise else -1
    poses = []
    for k in range(8):
        sector = (start_sector + k * step) % 8
        poses.extend([pose_for_sector(sector)] * dwell)
    return poses


SECTOR_OF_START = {"right": 0, "down": 2, "left": 4, "up": 6}


# ---------------------------------------------------------------- sector maths


def test_neutral_head_has_no_sector():
    assert va.sector_of(0.0, 0.0) is None
    assert va.sector_of(va.MIN_YAW_DEG * 0.3, 0.0) is None


def test_each_sector_round_trips():
    for sector in range(8):
        yaw, pitch = pose_for_sector(sector)
        assert va.sector_of(yaw, pitch) == sector


def test_sector_step_is_signed_and_wraps():
    assert va._step_between(0, 1) == 1
    assert va._step_between(7, 0) == 1
    assert va._step_between(0, 7) == -1
    assert va._step_between(0, 4) == 4


def test_sector_path_collapses_repeats():
    poses = [pose_for_sector(0)] * 5 + [pose_for_sector(1)] * 5
    path = va.sector_path(observations(poses))
    assert [s for _, s in path] == [0, 1]


# ---------------------------------------------------------------- the head circle


@pytest.mark.parametrize("start", ["up", "right", "down", "left"])
@pytest.mark.parametrize("direction", ["cw", "ccw"])
def test_a_real_circle_passes(start, direction):
    obs = observations(circle(SECTOR_OF_START[start], direction == "cw"))
    result = va.check_circle(obs, start, direction)
    assert result["passed"], result


def test_circle_the_wrong_way_fails():
    obs = observations(circle(SECTOR_OF_START["up"], clockwise=False))
    result = va.check_circle(obs, "up", "cw")
    assert not result["passed"]
    assert result["reason"] == "circle_direction_mismatch"
    assert result["actual_direction"] == "ccw"


def test_circle_from_the_wrong_start_fails():
    obs = observations(circle(SECTOR_OF_START["down"], clockwise=True))
    result = va.check_circle(obs, "up", "cw")
    assert not result["passed"]
    assert result["reason"] == "circle_start_mismatch"


def test_random_wobble_is_not_a_circle():
    # Back and forth between two neighbours: never goes round.
    poses = []
    for _ in range(6):
        poses.extend([pose_for_sector(6)] * 2 + [pose_for_sector(7)] * 2)
    result = va.check_circle(observations(poses), "up", "cw")
    assert not result["passed"]
    assert result["reason"] in ("circle_not_a_circle", "circle_incomplete")


def test_half_a_circle_is_incomplete():
    poses = []
    for k in range(4):
        poses.extend([pose_for_sector((6 + k) % 8)] * 3)
    result = va.check_circle(observations(poses), "up", "cw")
    assert not result["passed"]
    assert result["reason"] == "circle_incomplete"


def test_circle_reports_where_the_ring_was_completed():
    """The blink is searched from here, so it must be the circle's end, not the last
    time the head happened to point somewhere.

    In a real recording the head drifted into another sector at frame 385, well after
    the blink at ~373. Marking the circle's end there started the blink search past the
    blink and reported `no_blink` for a check the user had performed correctly.
    """
    poses = circle(SECTOR_OF_START["left"], clockwise=True)
    obs = observations(poses)
    # ... and then the head wanders somewhere else, long after the circle is done.
    tail = [pose_for_sector(2)] * 10
    obs += [Observation(index=len(obs) + i, t_ms=(len(obs) + i) * 33.0, track_id=1,
                        yaw=y, pitch=p,
                        box={"x": 100, "y": 100, "width": 200, "height": 260})
            for i, (y, p) in enumerate(tail)]

    result = va.check_circle(obs, "left", "cw")
    assert result["passed"], result
    assert "end_frame" in result
    assert result["end_frame"] < obs[-1].index - len(tail), (
        "the circle's end must precede the later drift, or the next step is skipped past"
    )


def test_a_still_head_has_no_circle():
    result = va.check_circle(observations([(0.0, 0.0)] * 30), "up", "cw")
    assert not result["passed"]
    assert result["reason"] == "no_circle"


# ---------------------------------------------------------------- turns and tilts


def test_turn_left_and_right():
    # Peaks are built in the browser's convention: screen-left is negative.
    strong_left = [((-va.TURN_MIN_DEG * 1.5) / va.YAW_SIGN, 0.0)] * 5
    strong_right = [((va.TURN_MIN_DEG * 1.5) / va.YAW_SIGN, 0.0)] * 5
    assert va.check_turn(observations(strong_left), "turnLeft")["passed"]
    assert va.check_turn(observations(strong_right), "turnRight")["passed"]


def test_turning_the_wrong_way_fails():
    strong_right = [((va.TURN_MIN_DEG * 1.5) / va.YAW_SIGN, 0.0)] * 5
    result = va.check_turn(observations(strong_right), "turnLeft")
    assert not result["passed"]
    assert result["reason"] == "wrong_direction"


def test_a_small_turn_is_not_enough():
    weak = [((va.TURN_MIN_DEG * 0.3) / va.YAW_SIGN, 0.0)] * 5
    assert not va.check_turn(observations(weak), "turnRight")["passed"]


def test_look_up_and_down():
    up = [(0.0, (-va.LOOK_MIN_DEG * 1.5) / va.PITCH_SIGN)] * 5
    down = [(0.0, (va.LOOK_MIN_DEG * 1.5) / va.PITCH_SIGN)] * 5
    assert va.check_look(observations(up), "lookUp")["passed"]
    assert va.check_look(observations(down), "lookDown")["passed"]
    assert not va.check_look(observations(up), "lookDown")["passed"]


# ---------------------------------------------------------------- blink


def eyes(confidence: float) -> dict:
    """A detect() face with both eyes at this openness, worded as the SDK words it."""
    label = "Open" if confidence >= 0.6 else "Closed"
    value = f"{label} · {round(confidence * 100)}%"
    return {"attributes": {"EyesLeft": {"value": value, "confidence": confidence},
                           "EyesRight": {"value": value, "confidence": confidence}}}


def test_eye_openness_is_the_reported_percentage():
    """The SDK's percentage *is* the openness; the word is a label over the same number.

    Values here are what the SDK actually returned for a recorded blink. Reading the
    confidence as certainty-in-the-label and inverting it for "Closed" scored a shut
    eye 0.89, and a real blink went unnoticed.
    """
    assert va.eye_openness(eyes(1.0)) == pytest.approx(1.0)       # "Open · 100%"
    assert va.eye_openness(eyes(0.11)) == pytest.approx(0.11)     # "Closed · 11%"
    assert va.eye_openness(eyes(0.06)) == pytest.approx(0.06)     # "Closed · 6%"
    assert va.eye_openness({}) is None


def test_a_shut_eye_scores_below_the_closed_threshold():
    assert va.eye_openness(eyes(0.11)) < va.BLINK_CLOSED_BELOW
    assert va.eye_openness(eyes(1.0)) >= va.BLINK_CLOSED_BELOW


def _detect_stub(open_for):
    """detect() that reports eyes open on the first ``open_for`` calls, then closed."""
    calls = {"n": 0}

    def detect(_image):
        calls["n"] += 1
        return json.dumps({"data": [eyes(1.0 if calls["n"] <= open_for else 0.11)]})

    return detect


def tiny_frames(n: int = 20):
    """Real (if meaningless) frames, so the JPEG encoding on the way in is exercised."""
    numpy = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    image = numpy.zeros((32, 32, 3), dtype=numpy.uint8)
    return [(i, i * 70.0, image) for i in range(n)]


def test_blink_uses_openness_recorded_while_tracking():
    """A blink already measured on the tail must not call face_attribute."""
    frames = tiny_frames()
    start = va.eye_tail_start(len(frames))
    observations = []
    for index, _t, _image in frames:
        observation = va.Observation(index=index, t_ms=index * 70.0, track_id=1, yaw=0.0, pitch=0.0)
        if index >= start:
            observation.eyes_open = 1.0 if index == start else 0.11
        observations.append(observation)

    def detect(_image):
        raise AssertionError("attribute detect ran for a tracked blink")

    result = va.check_blink(frames, detect, observations=observations)
    assert result["passed"] is True
    assert result["closed_at_frame"] == start + 1


def test_blink_is_found_when_the_eyes_close():
    result = va.check_blink(tiny_frames(), _detect_stub(open_for=1))
    assert result["passed"], result


def test_blink_detect_runs_only_on_the_tail():
    calls = {"n": 0}

    def detect(_image):
        calls["n"] += 1
        return json.dumps({"data": [eyes(1.0)]})

    frames = tiny_frames(20)
    va.check_blink(frames, detect)
    assert calls["n"] == len(frames) - va.eye_tail_start(len(frames))


def test_no_blink_when_the_eyes_stay_open():
    result = va.check_blink(tiny_frames(), _detect_stub(open_for=999))
    assert not result["passed"]
    assert result["reason"] == "no_blink"


def test_step_window_gives_each_classic_step_an_equal_share():
    assert va.step_window(100, 0, 4) == (0, 25)
    assert va.step_window(100, 1, 4) == (25, 50)
    assert va.step_window(100, 2, 4) == (50, 75)
    assert va.step_window(100, 3, 4) == (75, 100)
    assert va.step_window(101, 3, 4) == (75, 101)    # the last step takes the remainder


def _blink_at(frame_count: int, closed_at: int) -> list[Observation]:
    """Eyes open on every frame except ``closed_at``."""
    return [
        Observation(index=i, t_ms=i * 100.0, track_id=1, yaw=0.0, pitch=0.0,
                    eyes_open=0.11 if i == closed_at else 1.0)
        for i in range(frame_count)
    ]


class _NoTracker(VideoAnalyzer):
    """Eye openness comes from the observations; no native tracker to re-measure it."""

    def __init__(self):
        super().__init__(detect_fn=lambda _image: (_ for _ in ()).throw(
            AssertionError("attribute detect ran for a tracked blink")))


@pytest.mark.parametrize(
    "plan, closed_at, passed",
    [
        (["turnLeft", "blink", "turnRight", "lookUp"], 35, True),     # step 2: 25%-50%
        (["turnLeft", "blink", "turnRight", "lookUp"], 90, False),    # old tail, wrong step
        (["turnLeft", "turnRight", "blink", "lookUp"], 60, True),     # step 3: 50%-75%
        (["turnLeft", "turnRight", "blink", "lookUp"], 30, False),
        (["blink", "turnLeft", "turnRight", "lookDown"], 10, True),   # step 1: 0%-25%
    ],
)
def test_classic_blink_is_checked_in_its_own_step_window(plan, closed_at, passed):
    frames = [(i, i * 100.0, None) for i in range(100)]
    params = [{} for _ in plan]
    results = _NoTracker().check_scenario(frames, _blink_at(100, closed_at), plan, params)
    blink = results[plan.index("blink")]
    start = 25 * plan.index("blink")
    assert blink["window"] == [start, start + 25]
    assert blink["passed"] is passed, blink


def test_circle_mode_blink_still_uses_the_tail():
    frames = [(i, i * 100.0, None) for i in range(100)]
    results = _NoTracker().check_scenario(
        frames, _blink_at(100, 95), ["circle", "blink"], [{"start": "right", "dir": "cw"}, {}]
    )
    assert results[1]["window"] == [va.eye_tail_start(100), 100]
    assert results[1]["passed"] is True


# ---------------------------------------------------------------- continuity


def test_continuity_accepts_one_steady_face():
    assert VideoAnalyzer().check_continuity(observations([(0.0, 0.0)] * 20)) == []


def test_a_second_track_id_is_a_changed_face():
    obs = observations([(0.0, 0.0)] * 20)
    obs[-1].track_id = 2
    assert "face_changed" in VideoAnalyzer().check_continuity(obs)


def test_a_jump_in_position_is_a_discontinuity():
    obs = observations([(0.0, 0.0)] * 20)
    obs[-1].box = {"x": 900, "y": 100, "width": 200, "height": 260}
    assert "discontinuity" in VideoAnalyzer().check_continuity(obs)


def test_a_jump_in_size_is_a_discontinuity():
    obs = observations([(0.0, 0.0)] * 20)
    obs[-1].box = {"x": 100, "y": 100, "width": 600, "height": 780}
    assert "discontinuity" in VideoAnalyzer().check_continuity(obs)


def test_mostly_untracked_video_is_a_lost_face():
    obs = observations([(0.0, 0.0)] * 20)
    for o in obs[5:]:
        o.track_id, o.yaw = None, None
    assert "face_lost" in VideoAnalyzer().check_continuity(obs)


def test_no_face_at_all():
    obs = [Observation(index=i, t_ms=i * 70.0) for i in range(10)]
    assert VideoAnalyzer().check_continuity(obs) == ["no_face_in_video"]


def test_track_uses_the_worker_when_it_finds_a_face(monkeypatch):
    """Pose tracking must not call the attribute API once the worker has a face."""

    class Tracker:
        def tracker_session(self):
            from contextlib import contextmanager

            @contextmanager
            def session():
                yield

            return session()

        def vw_add_frame(self, _image):
            return "{}"

        def vw_poll_events(self):
            if getattr(self, "_sent", False):
                return json.dumps({"data": []})
            self._sent = True
            faces = [
                {
                    "event": "tracking",
                    "frame_id": i,
                    "faces": [
                        {
                            "track_id": 7,
                            "facePose": {"yaw": 3.0, "pitch": -1.0, "roll": 0.0},
                            "faceRegion": {"x": 1, "y": 2, "width": 3, "height": 4},
                        }
                    ],
                }
                for i in range(4)
            ]
            return json.dumps({"data": faces})

    def detect(_image):
        raise AssertionError("attribute detect ran during tracking")

    monkeypatch.setattr(va, "to_jpeg_b64", lambda *a, **k: "x")
    frames = [(i, i * 70.0, object()) for i in range(4)]
    obs = VideoAnalyzer(detect_fn=detect, tracker=Tracker()).track(frames)
    assert len(obs) == 4
    assert all(o.has_face and o.track_id == 7 and o.yaw == 3.0 for o in obs)


def test_track_uses_attributes_when_videoworker_is_unavailable(monkeypatch):
    """With no tracker, pose still comes from detect_fn."""

    def detect(_image):
        return json.dumps(
            {
                "data": [
                    {
                        "facePose": {"yaw": 12.0, "pitch": -4.0, "roll": 1.0},
                        "faceRegion": {"x": 10, "y": 20, "width": 100, "height": 120},
                    }
                ]
            }
        )

    monkeypatch.setattr(va, "to_jpeg_b64", lambda *a, **k: "x")
    frames = [(i, i * 70.0, object()) for i in range(5)]
    obs = VideoAnalyzer(detect_fn=detect, tracker=None).track(frames)
    assert len(obs) == 5
    assert all(o.has_face and o.track_id == 1 and o.yaw == 12.0 for o in obs)


# ---------------------------------------------------------------- failing closed


def test_passive_liveness_unavailable_is_not_a_pass():
    assert VideoAnalyzer().passive_liveness(None) == {"ok": False, "error": "liveness_unavailable"}


def test_spoof_on_frame_zero_stops_everything(tmp_path, monkeypatch):
    """A photo must be rejected on frame 0, before tracking is even attempted."""
    spoof = lambda _img: json.dumps({"data": [{"liveness": "spoof", "liveness_score": 0.01}]})
    analyzer = VideoAnalyzer(liveness_fn=spoof, detect_fn=None, tracker=None)
    monkeypatch.setattr(va, "read_frames", lambda *a, **k: [(0, 0.0, object())])
    monkeypatch.setattr(va, "to_jpeg_b64", lambda *a, **k: "x")
    out = analyzer.analyse(tmp_path / "x.webm", ["circle"], [{"start": "up", "dir": "cw"}])
    assert out["passed"] is False
    assert out["reason"] == "spoof_detected"


def test_unreadable_video_fails(tmp_path):
    out = VideoAnalyzer().analyse(tmp_path / "missing.webm", ["circle"], [{}])
    assert out["passed"] is False
    assert out["reason"]
