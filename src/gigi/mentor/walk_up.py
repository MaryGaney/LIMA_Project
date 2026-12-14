"""
Walk-up check-ins: a student starts LIMA with the foot pedal, without the app or a phone.

While the robot is idle (alive mode), pressing the pedal and saying hello ("Hi LIMA")
starts a session. LIMA asks the student's name, then whether they are here for the
first time or for their monthly check-in, and runs that check-in
(``CheckinRunner`` with ``walk_up_flow()``; see ``checkin.match_route``).

Any speech while the pedal is held counts as the greeting: speech recognition often
mishears "LIMA", and pressing the pedal is already a clear signal. If nothing is
understood, LIMA explains how to start and goes back to idle.

Settings: ``mentor_config.json`` -> ``"walk_up"`` (``enabled``, ``boot_greeting``,
``hint``, ``question``, ``retry``, ``routes``).
"""

from __future__ import annotations

from typing import Any

from gigi.mentor.checkin import WALK_UP_ID, CheckinRunner, walk_up_flow
from gigi.mentor.content import load_config, load_flow
from gigi.mentor.reactions import make_reactor
from gigi.mentor.robot_io import GigiRobotIO
from gigi.mentor.store import MentorStore

DEFAULT_HINT = "Hi! To talk with me, hold down the foot pedal while you say hi, then let go."


def walk_up_settings(config: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The "walk_up" settings when walk-up check-ins are on, else None."""
    try:
        config = config if config is not None else load_config()
    except Exception as e:
        print(f"[LIMA] Could not read mentor_config.json: {e}")
        return None
    settings = config.get("walk_up") or {}
    return settings if settings.get("enabled") else None


def run_checkin(robot, flow_id: str, store: MentorStore | None = None, config: dict[str, Any] | None = None,
                pedal_hint: bool = True, io: Any = None) -> dict[str, Any]:
    """Run one check-in (or a walk-up, ``flow_id="walk_up"``) on an existing robot."""
    store = store or MentorStore()
    config = config or load_config()
    store.purge_expired(config.get("retention_days", 14))
    flow = walk_up_flow() if flow_id == WALK_UP_ID else load_flow(flow_id)
    session = None if flow_id == WALK_UP_ID else store.claim_pending_session(flow_id)
    io = io or GigiRobotIO(robot)
    runner = CheckinRunner(io, store, flow, config, session=session, reactor=make_reactor(config))
    if not pedal_hint:
        runner._pedal_hint_given = True  # the student just used the pedal, no need to explain it
    try:
        result = runner.run()
        print(f"[LIMA] Check-in '{runner.flow['id']}' finished "
              f"(session {result.get('id')}, flag {result.get('flag_level')}).")
        return result
    finally:
        restore = getattr(io, "restore", None)
        if callable(restore):
            restore()


def handle_pedal_press(robot, config: dict[str, Any] | None = None, store: MentorStore | None = None,
                       io: Any = None) -> dict[str, Any] | None:
    """Called by alive mode when the pedal goes down while the robot is idle.

    Listens while the pedal is held. If the student said anything, runs a walk-up
    check-in and returns the finished session; otherwise says how to start and
    returns None.
    """
    config = config if config is not None else load_config()
    settings = config.get("walk_up") or {}
    io = io or GigiRobotIO(robot)
    heard = (io.listen() or "").strip()
    if not heard:
        io.say(settings.get("hint", DEFAULT_HINT))
        restore = getattr(io, "restore", None)
        if callable(restore):
            restore()
        return None
    print("[LIMA] Walk-up: pedal pressed and speech heard; starting a check-in.")
    return run_checkin(robot, WALK_UP_ID, store=store, config=config, pedal_hint=False, io=io)
