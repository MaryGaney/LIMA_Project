"""
LIMA one-on-one check-in activity.

    python mentor_checkin.py <checkin_id>      e.g. monthly_checkin (see Assets/mentor/checkins/)
    python mentor_checkin.py walk_up           LIMA asks the student's name and which check-in
                                               they came for (first time or monthly), then runs it

Started by the daemon (`run mentor_checkin_<id>`), the LIMA web app, or the Virtual
Robot Console. If a student started the session from the web app, the robot picks
up that session (name, typing vs talking, mute); otherwise it asks for the
student's name by voice. Conversational replies come from the on-robot language
model when it is running (mentor/reactions.py); without it the scripted lines are used.
Walk-up students can also start a check-in with the foot pedal while the robot is
idle (alive mode, see mentor/walk_up.py).
"""

import sys

from gigi.core.robot import GigiRobot
from gigi.mentor.checkin import WALK_UP_ID
from gigi.mentor.content import list_flows
from gigi.mentor.walk_up import run_checkin

ACTIVITY_NAME = "lima_mentor_session"


def main(argv):
    flows = [f["id"] for f in list_flows()]
    flow_id = argv[0] if argv else "monthly_checkin"
    if flow_id.startswith("mentor_checkin_"):
        flow_id = flow_id[len("mentor_checkin_"):]
    if flow_id not in flows and flow_id != WALK_UP_ID:
        print(f"Unknown check-in '{flow_id}'. Available: {', '.join(flows + [WALK_UP_ID])}")
        return 2

    robot = GigiRobot(wakeup=True, activity=ACTIVITY_NAME)
    try:
        run_checkin(robot, flow_id)
    finally:
        if robot.movement:
            robot.movement.release()
        robot.stop_character()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
