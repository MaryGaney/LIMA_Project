import sys
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = str(PROJECT_ROOT / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


class FakeFaceCache:
    def __init__(self):
        self.faces = {}

    def get_all_faces(self):
        return self.faces


class FakeRobot:
    def __init__(self):
        self.speech = object()
        self.movement = type("Movement", (), {"is_calibrated": True})()
        self.vision = type(
            "Vision", (), {"face_cache": FakeFaceCache()}
        )()
        self.calls = []
        self.face = None

    def run_character(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("viseme_data", {}).get("text", "").startswith(
            "Would you like"
        ):
            self.vision.face_cache.faces = {
                1: {"last_seen": time.time()}
            }


class TestDanceActivity(unittest.TestCase):
    def test_dances_twice_after_fresh_face_is_detected(self):
        from gigi.activities.dance.dance import (
            DanceActivity,
            FOLLOW_UP_DANCE,
            OPENING_DANCE,
        )

        robot = FakeRobot()
        activity = DanceActivity(robot=robot, face_wait_interval=0.01)

        activity.start()

        self.assertEqual(len(robot.calls), 3)
        self.assertEqual(robot.calls[0]["movement_data"], OPENING_DANCE)
        self.assertEqual(
            robot.calls[1]["viseme_data"]["text"],
            "Would you like to dance with me? Come join me and I'll show you more moves!",
        )
        self.assertEqual(robot.calls[2]["movement_data"], FOLLOW_UP_DANCE)

    def test_stale_face_does_not_trigger_follow_up_dance(self):
        from gigi.activities.dance.dance import DanceActivity

        robot = FakeRobot()
        activity = DanceActivity(robot=robot)
        robot.vision.face_cache.faces = {
            1: {"last_seen": time.time() - activity.face_max_age - 1}
        }

        self.assertFalse(activity._has_recent_face())

    def test_requires_calibrated_motors(self):
        from gigi.activities.dance.dance import DanceActivity

        robot = FakeRobot()
        robot.movement.is_calibrated = False

        with self.assertRaisesRegex(RuntimeError, "calibrated motors"):
            DanceActivity(robot=robot).start()


if __name__ == "__main__":
    unittest.main()
