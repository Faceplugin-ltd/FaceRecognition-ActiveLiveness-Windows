"""Tests for the server-issued liveness session.

These cover what moving the session to the server is *for*: a browser must not be able
to pass a check by claiming it passed, by replaying an old session, or by running a
different check from the one it was given.

No native SDK is needed: the store takes the liveness function as a dependency, so a
stub stands in for it.

    python -m pytest tests/ -q
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import liveness_session  # noqa: E402
from liveness_session import SessionError, SessionStore  # noqa: E402


def live_stub(_image: str) -> str:
    return json.dumps({"status": 0, "data": [{"liveness": "real", "liveness_score": 0.98}]})


def spoof_stub(_image: str) -> str:
    return json.dumps({"status": 0, "data": [{"liveness": "spoof", "liveness_score": 0.02}]})


def no_face_stub(_image: str) -> str:
    return json.dumps({"status": 0, "data": []})


CAPTURES = {"baseline": "data:image/jpeg;base64,AAAA", "final": "data:image/jpeg;base64,BBBB"}


def good_result(session, reaction_ms: int = 800) -> dict:
    """A report describing exactly the check the server issued, performed correctly."""
    steps = []
    for step_type, params in zip(session.plan, session.step_params):
        metrics = {"reactionMs": reaction_ms}
        if step_type == "circle":
            metrics["start"] = params["start"]
            metrics["direction"] = params["dir"]
        steps.append({"type": step_type, "status": "passed", "metrics": metrics})
    return {
        "passed": True,
        "reason": None,
        "plan": list(session.plan),
        "steps": steps,
        "startedAt": 0,
        "finishedAt": 5000,
    }


@pytest.fixture
def store():
    return SessionStore(liveness_fn=live_stub)


# ---------------------------------------------------------------- issuing


def test_issued_session_is_complete(store):
    s = store.create("circle")
    assert s.plan[0] == "circle"
    assert len(s.step_params) == len(s.plan)
    circle = s.step_params[0]
    assert circle["start"] in liveness_session.CIRCLE_STARTS
    assert circle["dir"] in liveness_session.CIRCLE_DIRECTIONS
    for p in s.step_params:
        assert liveness_session.DEFAULTS["promptDelayMinMs"] <= p["promptDelayMs"] <= liveness_session.DEFAULTS["promptDelayMaxMs"]


def test_classic_plan_covers_mandatory_challenges(store):
    s = store.create("classic")
    assert set(liveness_session.MANDATORY) <= set(s.plan)
    assert len(s.plan) == len(liveness_session.MANDATORY) + liveness_session.DEFAULTS["extraChallenges"]


def test_issue_payload_hides_nothing_it_should_and_leaks_nothing_it_should_not(store):
    payload = store.create("circle").issue_payload()
    assert {"session_id", "nonce", "plan", "stepParams", "seed", "maxSessionMs"} <= payload.keys()
    assert "verdict" not in payload


def test_bad_mode_is_rejected(store):
    with pytest.raises(SessionError):
        store.create("nonsense")


def test_sessions_are_unique(store):
    ids = {store.create("circle").id for _ in range(50)}
    assert len(ids) == 50


def test_circle_parameters_vary(store):
    seen = {(s.step_params[0]["start"], s.step_params[0]["dir"]) for s in (store.create("circle") for _ in range(60))}
    # 8 combinations; a server that always issued the same circle would be replayable.
    assert len(seen) > 1


# ---------------------------------------------------------------- the happy path


def test_correct_check_passes(store):
    s = store.create("circle")
    v = store.verify(s.id, s.nonce, good_result(s), CAPTURES)
    assert v["passed"] is True
    assert v["reasons"] == []
    assert [c["label"] for c in v["captures"]] == ["baseline", "final"]


# ---------------------------------------------------------------- forgery


def test_claiming_success_without_running_the_check_fails(store):
    """The whole point: 'passed: true' from the browser is not enough."""
    s = store.create("circle")
    v = store.verify(s.id, s.nonce, {"passed": True}, CAPTURES)
    assert v["passed"] is False
    assert "steps_mismatch" in v["reasons"] or "plan_mismatch" in v["reasons"]


def test_running_a_different_plan_fails(store):
    s = store.create("circle")
    result = good_result(s)
    result["plan"] = ["blink"]
    result["steps"] = [{"type": "blink", "status": "passed", "metrics": {"reactionMs": 700}}]
    v = store.verify(s.id, s.nonce, result, CAPTURES)
    assert v["passed"] is False
    assert "plan_mismatch" in v["reasons"] or "steps_mismatch" in v["reasons"]


def test_wrong_circle_start_fails(store):
    s = store.create("circle")
    result = good_result(s)
    other = next(x for x in liveness_session.CIRCLE_STARTS if x != s.step_params[0]["start"])
    result["steps"][0]["metrics"]["start"] = other
    v = store.verify(s.id, s.nonce, result, CAPTURES)
    assert v["passed"] is False
    assert "circle_start_mismatch" in v["reasons"]


def test_wrong_circle_direction_fails(store):
    s = store.create("circle")
    result = good_result(s)
    issued = s.step_params[0]["dir"]
    result["steps"][0]["metrics"]["direction"] = "cw" if issued == "ccw" else "ccw"
    v = store.verify(s.id, s.nonce, result, CAPTURES)
    assert v["passed"] is False
    assert "circle_direction_mismatch" in v["reasons"]


def test_client_reported_failure_is_respected(store):
    s = store.create("circle")
    result = good_result(s)
    result["passed"] = False
    result["reason"] = "no_blink"
    v = store.verify(s.id, s.nonce, result, CAPTURES)
    assert v["passed"] is False
    assert "no_blink" in v["reasons"]


# ---------------------------------------------------------------- replay / timing


def test_reaction_faster_than_human_fails(store):
    s = store.create("circle")
    v = store.verify(s.id, s.nonce, good_result(s, reaction_ms=10), CAPTURES)
    assert v["passed"] is False
    assert "reaction_too_fast" in v["reasons"]


def test_reaction_too_slow_fails(store):
    s = store.create("circle")
    v = store.verify(s.id, s.nonce, good_result(s, reaction_ms=99_000), CAPTURES)
    assert v["passed"] is False
    assert "reaction_too_slow" in v["reasons"]


def test_overlong_session_fails(store):
    s = store.create("circle")
    result = good_result(s)
    result["finishedAt"] = s.max_session_ms + 1
    v = store.verify(s.id, s.nonce, result, CAPTURES)
    assert v["passed"] is False
    assert "too_slow" in v["reasons"]


def test_session_is_single_use(store):
    s = store.create("circle")
    assert store.verify(s.id, s.nonce, good_result(s), CAPTURES)["passed"] is True
    with pytest.raises(SessionError) as ex:
        store.verify(s.id, s.nonce, good_result(s), CAPTURES)
    assert ex.value.status in (404, 409)


def test_wrong_nonce_is_rejected(store):
    s = store.create("circle")
    with pytest.raises(SessionError) as ex:
        store.verify(s.id, "not-the-nonce", good_result(s), CAPTURES)
    assert ex.value.status == 403


def test_unknown_session_is_rejected(store):
    with pytest.raises(SessionError) as ex:
        store.verify("0" * 32, "x", {}, {})
    assert ex.value.status == 404


def test_expired_session_is_rejected():
    store = SessionStore(liveness_fn=live_stub, ttl_s=0.01)
    s = store.create("circle")
    time.sleep(0.05)
    with pytest.raises(SessionError) as ex:
        store.verify(s.id, s.nonce, good_result(s), CAPTURES)
    assert ex.value.status == 410


def test_a_rejected_nonce_does_not_spend_the_session(store):
    """A wrong guess must not burn a session the real client is about to redeem."""
    s = store.create("circle")
    with pytest.raises(SessionError):
        store.verify(s.id, "wrong", good_result(s), CAPTURES)
    assert store.verify(s.id, s.nonce, good_result(s), CAPTURES)["passed"] is True


# ---------------------------------------------------------------- native verdict


def test_spoofed_frames_fail_even_when_the_check_was_run_correctly():
    store = SessionStore(liveness_fn=spoof_stub)
    s = store.create("circle")
    v = store.verify(s.id, s.nonce, good_result(s), CAPTURES)
    assert v["passed"] is False
    assert "spoof_detected" in v["reasons"]


def test_frames_without_a_face_fail():
    store = SessionStore(liveness_fn=no_face_stub)
    s = store.create("circle")
    v = store.verify(s.id, s.nonce, good_result(s), CAPTURES)
    assert v["passed"] is False
    assert "capture_no_face" in v["reasons"]


def test_missing_captures_fail(store):
    s = store.create("circle")
    v = store.verify(s.id, s.nonce, good_result(s), {})
    assert v["passed"] is False
    assert "no_captures" in v["reasons"]


def test_unavailable_liveness_does_not_pass_by_default():
    """With no liveness backend the check must fail closed, not open."""
    store = SessionStore(liveness_fn=None)
    s = store.create("circle")
    v = store.verify(s.id, s.nonce, good_result(s), CAPTURES)
    assert v["passed"] is False
    assert "liveness_unavailable" in v["reasons"]


def test_native_errors_are_contained():
    def boom(_image):
        raise RuntimeError("engine exploded")

    store = SessionStore(liveness_fn=boom)
    s = store.create("circle")
    v = store.verify(s.id, s.nonce, good_result(s), CAPTURES)
    assert v["passed"] is False
    assert "liveness_error" in v["reasons"]


def test_store_prunes_expired_sessions():
    store = SessionStore(liveness_fn=live_stub, ttl_s=0.01, max_sessions=4)
    for _ in range(20):
        store.create("circle")
    time.sleep(0.05)
    store.create("circle")
    assert len(store._sessions) <= 5
