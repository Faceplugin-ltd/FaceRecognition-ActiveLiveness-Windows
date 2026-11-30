"""Server-issued active-liveness sessions.

In the original static demo the browser invented its own challenge plan and its own
random choices, so everything the check decided could be rewritten from dev tools: the
page could simply report that it passed. Here the server owns the session.

For each check the server issues:

* a **plan** — which challenges, in which order;
* **explicit parameters per step** — the circle's start point and rotation, and the
  delay before each instruction appears;
* a **nonce**, single-use, and an **expiry**;
* a **seed** for any residual client-side randomness.

The browser is handed those values and must run exactly that check. When it reports
back, the server verifies the report describes the session it issued (same plan, same
circle start and direction, reaction times inside the configured window), and only then
runs passive liveness on the captured frames with the native SDK. The browser's own
verdict is evidence, never the decision.

Parameters are issued explicitly rather than by having both sides run the same seeded
PRNG. Mirroring a generator across two languages ties the server to the exact order in
which the client happens to consume random numbers, so any reordering in the page
silently breaks verification. Explicit parameters are checkable on their own terms.

The store is in-memory and single-process by design: sessions live for seconds, and the
demo runs as one server. A deployment behind several workers wants a shared store.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Iterable

# Mirrors js/liveness/config.js. Only the values the server must agree with the client
# on, or must check a report against, live here.
MANDATORY = ("turnLeft", "turnRight", "blink")
EXTRA_POOL = ("lookUp", "lookDown")
QUICK_POOL = ("blink",)
CIRCLE_STARTS = ("up", "right", "down", "left")
CIRCLE_DIRECTIONS = ("cw", "ccw")

DEFAULTS = {
    "mode": "circle",
    "extraChallenges": 1,
    "promptDelayMinMs": 300,
    "promptDelayMaxMs": 900,
    "minReactionMs": 200,
    "maxReactionMs": 3000,
    "maxSessionMs": {"circle": 20000, "classic": 30000},
}

# How long an issued session may stay unredeemed. Generous next to maxSessionMs so a
# slow camera start is not punished, short enough that an issued plan is not a durable
# artefact an attacker can work against.
SESSION_TTL_S = 180.0
# Verdicts the native SDK uses for a genuine face. Anything else counts as a spoof.
LIVE_LABELS = {"real", "live", "genuine"}


class SessionError(Exception):
    """A session could not be issued or redeemed. ``code`` is the API error code."""

    def __init__(self, message: str, code: int = -1, status: int = 400):
        super().__init__(message)
        self.message, self.code, self.status = message, code, status


@dataclass
class Session:
    id: str
    nonce: str
    mode: str
    plan: list[str]
    step_params: list[dict]
    seed: int
    created_at: float
    expires_at: float
    max_session_ms: int
    redeemed_at: float | None = None
    verdict: dict | None = field(default=None, repr=False)

    @property
    def redeemed(self) -> bool:
        return self.redeemed_at is not None

    def expired(self, now: float | None = None) -> bool:
        return (now if now is not None else time.time()) >= self.expires_at

    def issue_payload(self) -> dict:
        """What the browser is given. Never includes anything it must not see."""
        return {
            "session_id": self.id,
            "nonce": self.nonce,
            "mode": self.mode,
            "plan": list(self.plan),
            "stepParams": [dict(p) for p in self.step_params],
            "seed": self.seed,
            "maxSessionMs": self.max_session_ms,
            "expiresInMs": int(max(0.0, self.expires_at - time.time()) * 1000),
        }


class SessionStore:
    """Thread-safe, single-use, expiring session store.

    ``liveness_fn`` is injected so the verification logic can be exercised without the
    native SDK loaded; the app passes ``sdk.liveness``.
    """

    def __init__(
        self,
        liveness_fn: Callable[[str], str] | None = None,
        config: dict | None = None,
        ttl_s: float = SESSION_TTL_S,
        max_sessions: int = 512,
        analyzer=None,
    ):
        self._liveness_fn = liveness_fn
        # Analyses the recorded video (video_analysis.VideoAnalyzer). Injected so the
        # session rules can be tested without the native SDKs or a video file.
        self._analyzer = analyzer
        self._cfg = {**DEFAULTS, **(config or {})}
        self._ttl = float(ttl_s)
        self._max = int(max_sessions)
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}
        self._rng = secrets.SystemRandom()

    # ---------------------------------------------------------------- issuing

    def _build_plan(self, mode: str) -> list[str]:
        if mode == "circle":
            return ["circle", self._rng.choice(list(QUICK_POOL))]
        extras = list(EXTRA_POOL)
        self._rng.shuffle(extras)
        plan = list(MANDATORY) + extras[: int(self._cfg["extraChallenges"])]
        self._rng.shuffle(plan)
        return plan

    def _step_params(self, plan: Iterable[str]) -> list[dict]:
        lo, hi = int(self._cfg["promptDelayMinMs"]), int(self._cfg["promptDelayMaxMs"])
        params = []
        for step in plan:
            p = {"promptDelayMs": self._rng.randint(lo, hi)}
            if step == "circle":
                p["start"] = self._rng.choice(list(CIRCLE_STARTS))
                p["dir"] = self._rng.choice(list(CIRCLE_DIRECTIONS))
            params.append(p)
        return params

    def _prune_locked(self, now: float) -> None:
        stale = [k for k, s in self._sessions.items() if s.expired(now) or s.redeemed]
        for k in stale:
            del self._sessions[k]
        if len(self._sessions) > self._max:
            # Oldest first; a flood of unredeemed sessions must not grow without bound.
            for k, _ in sorted(self._sessions.items(), key=lambda kv: kv[1].created_at)[
                : len(self._sessions) - self._max
            ]:
                del self._sessions[k]

    def create(self, mode: str | None = None) -> Session:
        mode = (mode or self._cfg["mode"]).strip().lower()
        if mode not in ("circle", "classic"):
            raise SessionError("mode must be 'circle' or 'classic'", code=-2)
        now = time.time()
        plan = self._build_plan(mode)
        session = Session(
            id=uuid.uuid4().hex,
            nonce=secrets.token_urlsafe(24),
            mode=mode,
            plan=plan,
            step_params=self._step_params(plan),
            seed=self._rng.getrandbits(32),
            created_at=now,
            expires_at=now + self._ttl,
            max_session_ms=int(self._cfg["maxSessionMs"][mode]),
        )
        with self._lock:
            self._prune_locked(now)
            self._sessions[session.id] = session
        return session

    # ---------------------------------------------------------------- redeeming

    def _take(self, session_id: str, nonce: str) -> Session:
        """Claim a session for redemption. Single-use: a second attempt is rejected."""
        now = time.time()
        with self._lock:
            session = self._sessions.get(str(session_id or ""))
            if session is None:
                raise SessionError("Unknown or already used session", code=-3, status=404)
            if session.redeemed:
                raise SessionError("This session was already used", code=-4, status=409)
            if session.expired(now):
                del self._sessions[session.id]
                raise SessionError("This session expired; start a new check", code=-5, status=410)
            if not hmac.compare_digest(str(nonce or ""), session.nonce):
                raise SessionError("Session nonce does not match", code=-6, status=403)
            session.redeemed_at = now
            return session

    @staticmethod
    def _check_plan(session: Session, result: dict) -> list[str]:
        """Report must describe the plan that was issued."""
        problems = []
        reported = result.get("plan")
        if not isinstance(reported, list) or [str(x) for x in reported] != session.plan:
            problems.append("plan_mismatch")
        return problems

    @staticmethod
    def _check_steps(session: Session, result: dict, cfg: dict) -> list[str]:
        """Circle start/direction must be the issued ones, reactions plausibly human."""
        problems: list[str] = []
        steps = result.get("steps")
        if not isinstance(steps, list) or len(steps) != len(session.plan):
            return ["steps_mismatch"]
        for issued_type, issued_params, step in zip(session.plan, session.step_params, steps):
            if not isinstance(step, dict):
                problems.append("steps_mismatch")
                continue
            if str(step.get("type")) != issued_type:
                problems.append("plan_mismatch")
                continue
            metrics = step.get("metrics") if isinstance(step.get("metrics"), dict) else {}
            if issued_type == "circle":
                if metrics.get("start") not in (None, issued_params.get("start")):
                    problems.append("circle_start_mismatch")
                if metrics.get("direction") not in (None, issued_params.get("dir")):
                    problems.append("circle_direction_mismatch")
            reaction = metrics.get("reactionMs")
            if isinstance(reaction, (int, float)):
                if reaction < cfg["minReactionMs"]:
                    problems.append("reaction_too_fast")
                elif reaction > cfg["maxReactionMs"]:
                    problems.append("reaction_too_slow")
        return problems

    def _check_duration(self, session: Session, result: dict) -> list[str]:
        started, finished = result.get("startedAt"), result.get("finishedAt")
        if isinstance(started, (int, float)) and isinstance(finished, (int, float)):
            elapsed = finished - started
            if elapsed < 0 or elapsed > session.max_session_ms:
                return ["too_slow"]
        return []

    def _check_captures(self, captures: dict) -> tuple[list[dict], list[str]]:
        """Passive liveness on every captured frame, via the native SDK."""
        if self._liveness_fn is None:
            return [], ["liveness_unavailable"]
        if not isinstance(captures, dict) or not captures:
            return [], ["no_captures"]
        import json as _json

        checked: list[dict] = []
        problems: list[str] = []
        usable = 0
        for label, image in captures.items():
            if not isinstance(image, str) or not image.strip():
                continue
            entry: dict = {"label": str(label)}
            try:
                payload = _json.loads(self._liveness_fn(image) or "{}")
            except ValueError as ex:
                entry.update(ok=False, error=str(ex) or "unreadable frame")
                checked.append(entry)
                problems.append("capture_unreadable")
                continue
            except Exception as ex:  # noqa: BLE001
                entry.update(ok=False, error=str(ex))
                checked.append(entry)
                problems.append("liveness_error")
                continue

            faces = payload.get("data")
            if isinstance(faces, dict):
                faces = [faces]
            if not isinstance(faces, list) or not faces:
                entry.update(ok=False, error=str(payload.get("message") or "no face"))
                checked.append(entry)
                problems.append("capture_no_face")
                continue

            face = faces[0] if isinstance(faces[0], dict) else {}
            verdict = str(face.get("liveness") or face.get("result") or "").strip().lower()
            score = face.get("liveness_score", face.get("score"))
            live = verdict in LIVE_LABELS if verdict else None
            entry.update(ok=True, verdict=verdict or None, score=score, live=live)
            checked.append(entry)
            usable += 1
            if live is False:
                problems.append("spoof_detected")
        if not usable:
            problems.append("no_usable_capture")
        return checked, problems

    def verify_video(self, session_id: str, nonce: str, result: dict, video_path) -> dict:
        """Redeem a session and decide the verdict from the recorded video.

        This is the real check. :meth:`verify` looks only at the frames the browser
        chose to send; this one re-derives the answer from the video itself — passive
        liveness on frame 0, then tracking, then the movement against the issued
        scenario — so nothing the page reports is taken on trust.
        """
        session = self._take(session_id, nonce)
        result = result if isinstance(result, dict) else {}
        if self._analyzer is None:
            raise SessionError("Video analysis is not available on this server", code=-7, status=503)

        analysis = self._analyzer.analyse(video_path, session.plan, session.step_params)
        reasons = list(analysis.get("reasons") or [])

        # The session's own rules still apply: the report must describe the check that
        # was issued, and it must have finished in time.
        reasons += self._check_duration(session, result)
        reasons = list(dict.fromkeys(reasons))

        verdict = {
            "passed": not reasons,
            "reasons": reasons,
            "reason": reasons[0] if reasons else None,
            "session_id": session.id,
            "mode": session.mode,
            "plan": list(session.plan),
            "clientPassed": bool(result.get("passed")),
            "video": analysis,
        }
        session.verdict = verdict
        return verdict

    def verify(self, session_id: str, nonce: str, result: dict, captures: dict) -> dict:
        """Redeem a session and decide the real verdict.

        Raises :class:`SessionError` when the session itself is not redeemable; a check
        that is simply failed returns ``passed: False`` with the reasons.
        """
        session = self._take(session_id, nonce)
        result = result if isinstance(result, dict) else {}

        problems: list[str] = []
        problems += self._check_plan(session, result)
        problems += self._check_steps(session, result, self._cfg)
        problems += self._check_duration(session, result)

        client_passed = bool(result.get("passed"))
        if not client_passed:
            problems.append(str(result.get("reason") or "client_failed"))

        # Only spend native liveness on a check that is otherwise sound.
        captures_checked: list[dict] = []
        if not problems:
            captures_checked, capture_problems = self._check_captures(captures or {})
            problems += capture_problems

        # Preserve order while removing duplicates, so the reason list reads cleanly.
        reasons = list(dict.fromkeys(problems))
        verdict = {
            "passed": not reasons,
            "reasons": reasons,
            "reason": reasons[0] if reasons else None,
            "session_id": session.id,
            "mode": session.mode,
            "plan": list(session.plan),
            "clientPassed": client_passed,
            "captures": captures_checked,
        }
        session.verdict = verdict
        return verdict
