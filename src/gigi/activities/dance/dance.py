"""Let Gigi dance, invite a companion, and react when a face is detected.

Run the activity on a configured Gigi robot with::

    python -m gigi.activities.dance.dance

Gigi performs an opening dance, asks someone to dance, and waits for a recently
detected face before performing a second dance. Press Ctrl+C to stop waiting.
Physical movement requires calibrated motors.
"""

import threading
import time
from typing import Any

from gigi.activities.base import BaseActivity


OPENING_DANCE: list[dict[str, Any]] = [
    {"time": 0.2, "motors": {"right_shoulder": 0.45, "left_shoulder": -0.45}},
    {
        "time": 0.9,
        "motors": {
            "torso": -0.3,
            "right_shoulder": 0.55,
            "left_shoulder": -0.2,
            "right_elbow": -0.35,
            "left_elbow": 0.2,
        },
    },
    {
        "time": 1.7,
        "motors": {
            "torso": 0.3,
            "right_shoulder": 0.2,
            "left_shoulder": -0.55,
            "right_elbow": 0.2,
            "left_elbow": -0.35,
        },
    },
    {
        "time": 2.5,
        "motors": {
            "torso": -0.2,
            "right_shoulder": 0.45,
            "left_shoulder": -0.45,
            "right_elbow": 0.3,
            "left_elbow": -0.3,
        },
    },
    {
        "time": 3.4,
        "motors": {
            "torso": 0.2,
            "right_shoulder": 0.2,
            "left_shoulder": -0.2,
            "right_elbow": -0.3,
            "left_elbow": 0.3,
        },
    },
    {
        "time": 4.2,
        "motors": {
            "torso": 0.0,
            "right_shoulder": 0.0,
            "left_shoulder": 0.0,
            "right_elbow": 0.0,
            "left_elbow": 0.0,
        },
    },
]

FOLLOW_UP_DANCE: list[dict[str, Any]] = [
    {
        "time": 0.2,
        "motors": {
            "right_shoulder": 0.35,
            "left_shoulder": -0.35,
            "right_elbow": -0.3,
            "left_elbow": 0.3,
        },
    },
    {
        "time": 1.0,
        "motors": {
            "torso": 0.35,
            "right_shoulder": 0.5,
            "left_shoulder": -0.15,
            "right_elbow": 0.2,
            "left_elbow": -0.3,
        },
    },
    {
        "time": 1.8,
        "motors": {
            "torso": -0.35,
            "right_shoulder": 0.15,
            "left_shoulder": -0.5,
            "right_elbow": -0.3,
            "left_elbow": 0.2,
        },
    },
    {
        "time": 2.6,
        "motors": {
            "torso": 0.25,
            "right_shoulder": 0.45,
            "left_shoulder": -0.45,
            "right_elbow": 0.25,
            "left_elbow": -0.25,
        },
    },
    {
        "time": 3.5,
        "motors": {
            "torso": 0.0,
            "right_shoulder": 0.0,
            "left_shoulder": 0.0,
            "right_elbow": 0.0,
            "left_elbow": 0.0,
        },
    },
]


class DanceActivity(BaseActivity):
    """Run a two-part dance sequence that reacts to a nearby face.

    Args:
        robot: Optional configured robot instance. If omitted, one is created
            when the activity starts.
        face_wait_interval: Seconds between face-cache checks.
        face_max_age: Maximum age in seconds for a cached face to count as
            currently detected.
    """

    def __init__(
        self,
        robot: Any = None,
        face_wait_interval: float = 0.25,
        face_max_age: float = 2.0,
    ) -> None:
        super().__init__(name="Dance Party", robot=robot)
        if face_wait_interval <= 0:
            raise ValueError("face_wait_interval must be greater than zero")
        if face_max_age <= 0:
            raise ValueError("face_max_age must be greater than zero")
        self.face_wait_interval = face_wait_interval
        self.face_max_age = face_max_age
        self._stop_event = threading.Event()

    def start(self) -> None:
        """Dance, invite a companion, and dance again after face detection.

        The face wait continues until a fresh face is found or ``stop()`` is
        called. A configured speech, movement, and vision face-cache service
        are required; movement is not attempted when the motors are
        uncalibrated.
        """
        super().start()
        if self.robot is None:
            from gigi.core.robot import GigiRobot
            from gigi.hardware.calibration import is_motor_calibrated

            calibrated = is_motor_calibrated()
            self.robot = GigiRobot(
                wakeup=calibrated,
                activity="Dance Party",
            )

        self._validate_capabilities()
        self._dance(OPENING_DANCE)
        self.robot.run_character(
            viseme_data={
                "file": None,
                "text": "Would you like to dance with me? Come join me and I'll show you more moves!",
            },
            face_data={"sequence": "smile"},
        )

        while not self._stop_event.is_set():
            if self._has_recent_face():
                self.robot.run_character(
                    viseme_data={
                        "file": None,
                        "text": "Yay, I see you! Let's dance together!",
                    },
                    movement_data=FOLLOW_UP_DANCE,
                    face_data={"sequence": "smile"},
                )
                return
            self._stop_event.wait(self.face_wait_interval)

    def stop(self) -> None:
        """Stop the face wait and shut down the robot's face display."""
        self._stop_event.set()
        if self.robot is not None:
            face = getattr(self.robot, "face", None)
            stop_face = getattr(face, "stop_face", None)
            if callable(stop_face):
                stop_face()
        super().stop()

    def _validate_capabilities(self) -> None:
        movement = getattr(self.robot, "movement", None)
        if movement is None:
            raise RuntimeError("Dance Party requires an available movement service")
        if getattr(movement, "is_calibrated", True) is False:
            raise RuntimeError("Dance Party requires calibrated motors")
        if getattr(self.robot, "speech", None) is None:
            raise RuntimeError("Dance Party requires an available speech service")

        vision = getattr(self.robot, "vision", None)
        face_cache = getattr(vision, "face_cache", None)
        if not callable(getattr(face_cache, "get_all_faces", None)):
            raise RuntimeError("Dance Party requires a vision face cache")

    def _dance(self, sequence: list[dict[str, Any]]) -> None:
        self.robot.run_character(
            movement_data=sequence,
            face_data={"sequence": "smile"},
        )

    def _has_recent_face(self) -> bool:
        faces = self.robot.vision.face_cache.get_all_faces()
        now = time.time()
        return any(
            isinstance(face.get("last_seen"), (int, float))
            and 0 <= now - face["last_seen"] <= self.face_max_age
            for face in faces.values()
        )


def main() -> None:
    """Run the dance activity until a face is detected or Ctrl+C is pressed."""
    activity = DanceActivity()
    try:
        activity.run()
    except KeyboardInterrupt:
        print("\n[Dance Party] Stopped.")


if __name__ == "__main__":
    main()
