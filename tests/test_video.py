"""Run the current video analyzer directly, without HTTP or a server session.

From the application directory:
    python tests/test_video.py recording.webm --start up --direction cw
    python tests/test_video.py recording.mp4 --plan turnLeft,turnRight,blink,lookUp

Default challenge: circle (start up, clockwise), then blink. Set the arguments
to the challenges performed in the recording; this script does not infer a plan.
Requires the application's two native runtimes, dependencies, and license.txt
(or --license / LICENSE). Exit codes: 0 passed, 1 rejected, 2 setup/runtime error.
Session nonce, expiry, and client-reported duration checks are intentionally absent.
The existing passive-liveness, tracking, continuity, and challenge checks run unchanged.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
CHALLENGES = {"circle", "blink", "turnLeft", "turnRight", "lookUp", "lookDown"}


def challenge_plan(value: str) -> list[str]:
    plan = [part.strip() for part in value.split(",")]
    if not plan or any(step not in CHALLENGES for step in plan):
        raise argparse.ArgumentTypeError(
            "use comma-separated challenges: " + ", ".join(sorted(CHALLENGES))
        )
    return plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video", type=Path, help="recorded video file, e.g. WebM or MP4")
    parser.add_argument("--license", type=Path, default=Path(os.environ.get("LICENSE") or ROOT / "license.txt"))
    parser.add_argument("--plan", type=challenge_plan, default=challenge_plan("circle,blink"))
    parser.add_argument("--start", choices=("up", "right", "down", "left"), default="up", help="expected circle starting direction")
    parser.add_argument("--direction", choices=("cw", "ccw"), default="cw", help="expected circle rotation")
    parser.add_argument("--output", type=Path, help="also save the JSON analysis to this file")
    args = parser.parse_args(argv)

    # sdk.py changes the working directory when imported. Resolve caller paths first.
    video = args.video.expanduser().resolve()
    license_path = args.license.expanduser().resolve()
    output = args.output.expanduser().resolve() if args.output else None
    for label, path in (("Video", video), ("License", license_path)):
        if not path.is_file():
            parser.error(f"{label} file not found: {path}")
    if output in (video, license_path):
        parser.error("--output must not overwrite the video or license")

    params = [{"start": args.start, "dir": args.direction} if step == "circle" else {} for step in args.plan]
    print(f"Video: {video}\nPlan: {','.join(args.plan)}\nParameters: {json.dumps(params)}", file=sys.stderr)
    try:
        sys.path.insert(0, str(ROOT))
        import sdk
        from video_analysis import VideoAnalyzer

        activated = sdk.activate(str(license_path))
        if any(activated.get(name) != 0 for name in ("recognition", "liveness")):
            raise RuntimeError(f"SDK activation failed: {activated}")
        status = sdk.get_license_status()
        if not status.get("recognition") or not status.get("liveness"):
            raise RuntimeError("Both recognition and liveness permissions are required")
        initialized = sdk.init_sdk()
        if any(initialized.get(name) != 0 for name in ("recognition", "liveness")):
            raise RuntimeError(f"SDK initialization failed: {initialized}")
        if not sdk.HAS_TRACKER:
            raise RuntimeError("Recognition runtime does not export the required tracking functions")

        analyzer = VideoAnalyzer(liveness_fn=sdk.liveness, detect_fn=sdk.detect, tracker=sdk)
        result = analyzer.analyse(video, args.plan, params)
        text = json.dumps(result, indent=2, ensure_ascii=False)
        print(text)
        if output:
            output.write_text(text + "\n", encoding="utf-8")
        print("PASS" if result.get("passed") else "FAIL", file=sys.stderr)
        return 0 if result.get("passed") else 1
    except Exception as ex:
        print(f"ERROR: {ex}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
